"""Zelda 0047-0050 + readiness grant, as the RDS administrator. Runs INSIDE a one-off container of the release image
(see admin_db.sh). Modes:

  preflight  admin login; reads the migration records, the schema and the pending plan. Changes nothing.
  apply      re-runs every preflight check, asks the operator to confirm that staff insight edits are paused, then in
             ONE transaction: applies whatever of zelda_api 0047-0050 is still pending, checks the result, and grants
             the app role DML on the readiness table. Any failure or interruption rolls all of it back, so this kit
             never leaves 0048 applied without 0050's database default. It also resumes from that state if an earlier
             manual or per-migration run left it there (the "interrupted after 0048" state).
  verify     as the APP role (no admin password): records, the stated_source default, ownership and privileges, and a
             real heartbeat write through the worker's own code (record_heartbeat + mark_stopped), rolled back.

The admin password is read with getpass from the terminal. It is never in argv, the env file, a log or a file: it lives
only in this container process's environment (PGPASSWORD), and the container is --rm with logging off.
"""
import getpass
import os
import sys
import urllib.parse as up

ADMIN = 'postgres'                       # RDS master username
APP = 'interlink_prod_app'
DBNAME = 'interlink_foundry_db'
APPLABEL = 'zelda_api'
NAMES = ['0047_document_extraction_coverage', '0048_insight_stated_source', '0049_ic_memo_worker_readiness',
         '0050_insight_stated_source_db_default']
INSIGHT, DOCSRC, READINESS = 'zelda_api_intelligenceinsight', 'zelda_api_documentsource', 'zelda_api_icmemoworkerreadiness'
DML = ['SELECT', 'INSERT', 'UPDATE', 'DELETE']
NOT_GRANTED = ['TRUNCATE', 'REFERENCES', 'TRIGGER']
LOCK_TIMEOUT = '10s'                     # the ALTERs queue insight readers behind them; give up rather than wait long
CONFIRM = 'PAUSED'


class Stop(Exception):
    pass


def classify(plan, recorded, facts):
    """What apply may do, from facts only. Pure, so it is tested without a database.

    plan      the project's pending (app, name) list
    recorded  which of NAMES are in django_migrations
    facts     dict: uncovered_column (bool), stated_source (bool), readiness_table (bool), stated_default (str|None)
    Returns (action, todo, hazard): action 'migrate' (todo = names still to apply) or 'grant-only'; hazard is True
    when 0048 is applied without 0050 (old-code insight inserts fail until apply finishes). Raises Stop otherwise.
    Each migration commits with its django_migrations row in PostgreSQL, so a recorded migration must show its
    schema change and an unrecorded one must not.
    """
    done = [n for n in NAMES if n in recorded]
    if done != NAMES[:len(done)]:
        raise Stop(f'zelda_api migrations recorded out of order: {done}')
    todo = NAMES[len(done):]
    if plan != [(APPLABEL, n) for n in todo]:
        raise Stop(f'pending plan {plan} is not exactly the unrecorded part of zelda_api 0047-0050 ({todo or "none"})')
    has_default = facts['stated_default'] is not None and facts['stated_default'].startswith("''")
    checks = [(NAMES[0], facts['uncovered_column'], 'documentsource.extraction_uncovered_sentences'),
              (NAMES[1], facts['stated_source'], 'intelligenceinsight.stated_source'),
              (NAMES[2], facts['readiness_table'], READINESS),
              (NAMES[3], has_default, "stated_source DEFAULT ''")]
    for name, present, what in checks:
        if (name in done) != bool(present):
            state = 'recorded but' if name in done else 'not recorded but'
            raise Stop(f'{APPLABEL}.{name} is {state} {what} is {"absent" if name in done else "present"}: inspect by hand')
    if facts['stated_source'] and not has_default and facts['stated_default'] is not None:
        raise Stop(f'stated_source has an unexpected default {facts["stated_default"]!r}: inspect by hand')
    hazard = NAMES[1] in done and NAMES[3] not in done
    return ('migrate', todo, hazard) if todo else ('grant-only', [], False)


def stop(msg):
    print(f'STOP: {msg}  (nothing further was changed)', flush=True)
    sys.exit(1)


def main(mode):
    url = up.urlsplit(os.environ['DATABASE_URL'])
    if url.username != APP or url.path != f'/{DBNAME}':
        stop(f'container DATABASE_URL is not the production app connection ({url.username} {url.path})')
    print(f'target: {url.hostname}:{url.port or 5432}{url.path}  sslmode={os.environ.get("PGSSLMODE")}', flush=True)
    if os.environ.get('PGSSLMODE') != 'verify-full':
        stop('PGSSLMODE is not verify-full')

    if mode != 'verify':
        # Same host, port, database and TLS settings; only the user changes, with no password in the URL, so Django
        # passes none and libpq takes it from PGPASSWORD.
        netloc = f'{up.quote(ADMIN)}@{url.hostname}:{url.port or 5432}'
        os.environ['DATABASE_URL'] = up.urlunsplit((url.scheme, netloc, url.path, url.query, ''))
        pw = getpass.getpass(f'Password for RDS user {ADMIN} (input hidden): ')
        if not pw:
            stop('empty password')
        os.environ['PGPASSWORD'] = pw
        del pw

    sys.path.insert(0, os.getcwd())
    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
    import django
    django.setup()
    from django.core.management import call_command
    from django.db import connection, transaction
    from django.db.migrations.executor import MigrationExecutor

    def q(sql, params=None):
        with connection.cursor() as k:
            k.execute(sql, params)
            return k.fetchall()

    def one(sql, params=None):
        rows = q(sql, params)
        return rows[0][0] if rows else None

    connection.ensure_connection()
    db, user = one('select current_database()'), one('select current_user')
    print(f'database={db} current_user={user} server={one("show server_version")}', flush=True)
    if db != DBNAME:
        stop(f'connected to the wrong database (expected {DBNAME})')
    names_on_disk = set(MigrationExecutor(connection).loader.disk_migrations)
    missing = [n for n in NAMES if (APPLABEL, n) not in names_on_disk]
    if missing:
        stop(f'this image does not contain {missing}: use the release image built from the merged fix')

    def pending():
        ex = MigrationExecutor(connection)
        return [(m.app_label, m.name) for m, _ in ex.migration_plan(ex.loader.graph.leaf_nodes())]

    def recorded():
        return [r[0] for r in q('select name from django_migrations where app=%s and name in %s order by name',
                                [APPLABEL, tuple(NAMES)])]

    def column(table, col):
        return q("""select is_nullable, column_default from information_schema.columns
                    where table_schema='public' and table_name=%s and column_name=%s""", [table, col])

    def facts():
        ss = column(INSIGHT, 'stated_source')
        return dict(uncovered_column=bool(column(DOCSRC, 'extraction_uncovered_sentences')), stated_source=bool(ss),
                    readiness_table=one('select to_regclass(%s)', [f'public.{READINESS}']) is not None,
                    stated_default=ss[0][1] if ss else None, stated_nullable=ss[0][0] if ss else None)

    def state(quiet=False):
        plan, rec, f = pending(), recorded(), facts()
        if not quiet:
            print(f'pending plan: {plan or "none"}')
            print(f'zelda_api 0047-0050 recorded: {rec or "none"}')
            ss = (f"nullable={f['stated_nullable']} default={f['stated_default']!r}" if f['stated_source']
                  else 'absent')
            print(f"stated_source: {ss}; readiness table: {'present' if f['readiness_table'] else 'absent'}",
                  flush=True)
        try:
            return classify(plan, rec, f)
        except Stop as exc:
            stop(str(exc))

    def insight_mark():
        return one(f'select count(*) from public.{INSIGHT}'), one(f'select coalesce(max(id), 0) from public.{INSIGHT}')

    def report(as_app):
        ok = True
        rec = recorded()
        print(f'== recorded: {rec}')
        ok &= rec == NAMES
        plan = pending()
        print(f'== pending plan: {plan or "none"}')
        ok &= plan == []
        f = facts()
        print(f'== {INSIGHT}.stated_source nullable={f["stated_nullable"]} default={f["stated_default"]!r}  '
              "(expect NO / ''::character varying)")
        ok &= f['stated_nullable'] == 'NO' and str(f['stated_default'] or '').startswith("''")
        owner = one("select tableowner from pg_tables where schemaname='public' and tablename=%s", [READINESS])
        print(f'== public.{READINESS} owner={owner or "MISSING"}')
        ok &= owner == ADMIN
        if owner:
            have = [p for p in DML if one('select has_table_privilege(%s, %s, %s)', [APP, f'public.{READINESS}', p])]
            extra = [p for p in NOT_GRANTED if one('select has_table_privilege(%s, %s, %s)', [APP, f'public.{READINESS}', p])]
            print(f'== {APP} on {READINESS}: has={",".join(have) or "none"} unexpected={",".join(extra) or "none"}')
            ok &= have == DML and not extra
        create = one("select has_schema_privilege(%s, 'public', 'CREATE')", [APP])
        usage = one("select has_schema_privilege(%s, 'public', 'USAGE')", [APP])
        print(f'== schema public for {APP}: USAGE={usage} CREATE={create}  (expect True / False)')
        ok &= bool(usage) and not create
        if as_app:
            ok &= heartbeat_write()
        print(f'RESULT {"PASS" if ok else "FAIL"}', flush=True)
        return ok

    def heartbeat_write():
        """The worker's own heartbeat writer, as the app role, inside a transaction that is rolled back."""
        from zelda_api.ic_memo_readiness import mark_stopped, record_heartbeat

        class Rollback(Exception):
            pass
        host = 'admin-kit-verify@nowhere'
        try:
            with transaction.atomic():
                row = record_heartbeat(host, False, [], False, started=True)
                again = record_heartbeat(host, False, [], False)
                mark_stopped(host)
                print(f'== heartbeat as {one("select current_user")}: insert id={row.pk}, update id={again.pk}, '
                      'mark_stopped ok; rolled back')
                raise Rollback
        except Rollback:
            pass
        except Exception as exc:  # noqa: BLE001
            print(f'== heartbeat write FAILED: {type(exc).__name__}: {str(exc).splitlines()[0][:200]}')
            return False
        left = one(f'select count(*) from public.{READINESS} where hostname=%s', [host])
        print(f'== heartbeat rows left behind: {left}')
        return left == 0

    if mode == 'verify':
        if user != APP:
            stop(f'verify must run as {APP}')
        return 0 if report(as_app=True) else 1

    if user != ADMIN:
        stop(f'current_user is not {ADMIN}')
    if not one("select has_schema_privilege(current_user, 'public', 'CREATE')"):
        stop(f'{ADMIN} cannot CREATE in schema public on this database')
    action, todo, hazard = state()
    if hazard:
        print('INTERRUPTED STATE: 0048 is applied without 0050. Old-code insight inserts FAIL until apply finishes. '
              'Keep the worker drained and staff insight edits paused.', flush=True)

    if mode == 'preflight':
        print('PREFLIGHT PASS: ' + (f'apply will run {", ".join(todo)} and the grant in one transaction'
                                    if action == 'migrate' else 'all four recorded; apply will only grant and verify'))
        return 0

    # apply
    print('Before continuing: the worker must stay drained (admin_db.sh checked it) and no one may add or edit '
          'Intelligence insights in the Django admin until this kit prints RESUME.', flush=True)
    if input(f'Type {CONFIRM} to confirm staff insight edits are paused: ').strip() != CONFIRM:
        stop('not confirmed')
    before = insight_mark()
    print(f'insights before: count={before[0]} max_id={before[1]}', flush=True)
    try:
        with transaction.atomic():
            with connection.cursor() as k:
                k.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
                # if this client dies mid-run, the server notices within a second and rolls everything back
                k.execute("SET LOCAL client_connection_check_interval = '1s'")
            for name in todo:
                print(f'applying {APPLABEL}.{name} (uncommitted until the end)', flush=True)
                call_command('migrate', APPLABEL, name, interactive=False, verbosity=1)
            after_action, _, after_hazard = state(quiet=True)
            if (after_action, after_hazard) != ('grant-only', False):
                raise Stop('migrations did not end with 0047-0050 recorded and the default in place')
            owner = one("select tableowner from pg_tables where schemaname='public' and tablename=%s", [READINESS])
            kind = one("""select a.attidentity from pg_attribute a join pg_class c on c.oid = a.attrelid
                          join pg_namespace n on n.oid = c.relnamespace
                          where n.nspname = 'public' and c.relname = %s and a.attname = 'id'""", [READINESS])
            print(f'{READINESS}: owner={owner} id identity={kind!r}', flush=True)
            if owner != ADMIN:
                raise Stop(f'{READINESS} is owned by {owner}, not {ADMIN}')
            if kind != 'd':
                raise Stop(f'{READINESS}.id is not GENERATED BY DEFAULT AS IDENTITY: review sequence privileges')
            with connection.cursor() as k:
                k.execute(f'GRANT {", ".join(DML)} ON TABLE public.{READINESS} TO {APP}')
            print(f'granted {", ".join(DML)} on {READINESS} to {APP}; committing', flush=True)
    except Stop as exc:
        stop(f'{exc}; the transaction was rolled back')
    except Exception as exc:  # noqa: BLE001
        stop(f'{type(exc).__name__}: {str(exc).splitlines()[0][:300]}; the transaction was rolled back')
    after = insight_mark()
    print(f'insights after: count={after[0]} max_id={after[1]}', flush=True)
    ok = report(as_app=False)
    if not ok:
        return 1
    print('COMMITTED: 0047-0050 and the grant. Next: admin_db.sh verify (as the app role), then RESUME.', flush=True)
    return 0


if __name__ == '__main__':
    mode = sys.argv[1] if len(sys.argv) > 1 else ''
    if mode not in ('preflight', 'apply', 'verify'):
        stop('usage: admin_migrate.py preflight|apply|verify')
    sys.exit(main(mode))
