"""billing 0010 + growth 0002 (launch payment ledger and First 100 cohort tables) and their app-role grants, as the RDS
administrator. Runs INSIDE a one-off container of the release image (see admin_db.sh). Modes:

  preflight  admin login; reads the migration records, the schema and the pending plan. Changes nothing.
  apply      re-runs every preflight check, asks the operator to type APPLY, then in ONE transaction: applies whichever
             of the two migrations is still pending, checks the six new tables, and grants the app role
             SELECT/INSERT/UPDATE/DELETE on each. Any failure or interruption rolls all of it back. A rerun resumes
             from whatever an earlier manual run recorded.
  verify     as the APP role (no admin password): records, ownership, exact privileges, CREATE on public still false,
             and a real insert/update/delete through the release's own models on every new table, rolled back.

Both migrations only CREATE tables, constraints and indexes; nothing existing is altered, so the running e0b4389 web
and worker are unaffected and need no drain. Creating the foreign keys briefly takes SHARE ROW EXCLUSIVE on auth_user
(blocks writes to auth_user, not reads, until commit); lock_timeout bounds the wait.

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
MIGRATIONS = [('billing', '0010_launch_payment_ledger'),
              ('growth', '0002_launchcohort_launchmember_launchevent_and_more')]
TABLES = {
    MIGRATIONS[0]: ['billing_stripecheckoutrecord', 'billing_stripeinvoicepayment'],
    MIGRATIONS[1]: ['growth_launchcohort', 'growth_launchcohort_excluded_users', 'growth_launchmember',
                    'growth_launchevent'],
}
ALL_TABLES = [t for m in MIGRATIONS for t in TABLES[m]]
DML = ['SELECT', 'INSERT', 'UPDATE', 'DELETE']
NOT_GRANTED = ['TRUNCATE', 'REFERENCES', 'TRIGGER']
LOCK_TIMEOUT = '10s'
CONFIRM = 'APPLY'


class Stop(Exception):
    pass


def classify(plan, recorded, present):
    """What apply may do, from facts only. Pure, so it is tested without a database.

    plan      the project's pending (app, name) list, in executor order
    recorded  set of (app, name) from MIGRATIONS found in django_migrations
    present   set of table names from ALL_TABLES that exist in schema public
    Returns (action, todo): 'migrate' with the migrations still to apply (in MIGRATIONS order), or 'grant-only'.
    Raises Stop on anything else. Each migration commits with its django_migrations row, so a recorded migration must
    show all of its tables and an unrecorded one must show none.
    """
    todo = [m for m in MIGRATIONS if m not in recorded]
    if sorted(plan) != sorted(todo) or len(plan) != len(todo):
        raise Stop(f'pending plan {plan or "none"} is not exactly the unrecorded part of '
                   f'{[".".join(m) for m in MIGRATIONS]} ({[".".join(m) for m in todo] or "none"})')
    for m in MIGRATIONS:
        have = [t for t in TABLES[m] if t in present]
        if m in recorded and have != TABLES[m]:
            raise Stop(f'{".".join(m)} is recorded but tables {sorted(set(TABLES[m]) - set(have))} are absent: '
                       'inspect by hand')
        if m not in recorded and have:
            raise Stop(f'{".".join(m)} is not recorded but tables {have} exist: inspect by hand')
    return ('migrate', todo) if todo else ('grant-only', [])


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
    on_disk = set(MigrationExecutor(connection).loader.disk_migrations)
    missing = [".".join(m) for m in MIGRATIONS if m not in on_disk]
    if missing:
        stop(f'this image does not contain {missing}: use the release image built from e0b1489 or later')

    def pending():
        ex = MigrationExecutor(connection)
        return [(m.app_label, m.name) for m, _ in ex.migration_plan(ex.loader.graph.leaf_nodes())]

    def recorded():
        return {(a, n) for a, n in q('select app, name from django_migrations') if (a, n) in MIGRATIONS}

    def present():
        return {r[0] for r in q("select tablename from pg_tables where schemaname='public' and tablename = any(%s)",
                                [ALL_TABLES])}

    def state(quiet=False):
        plan, rec, pres = pending(), recorded(), present()
        if not quiet:
            print(f'pending plan: {[".".join(m) for m in plan] or "none"}')
            print(f'recorded: {sorted(".".join(m) for m in rec) or "none"}')
            print(f'new tables present: {sorted(pres) or "none"}', flush=True)
        try:
            return classify(plan, rec, pres)
        except Stop as exc:
            stop(str(exc))

    def table_facts(table):
        owner = one("select tableowner from pg_tables where schemaname='public' and tablename=%s", [table])
        identity = one("""select a.attidentity from pg_attribute a join pg_class c on c.oid = a.attrelid
                          join pg_namespace n on n.oid = c.relnamespace
                          where n.nspname = 'public' and c.relname = %s and a.attname = 'id'""", [table])
        return owner, identity

    def privileges(table):
        have = [p for p in DML if one('select has_table_privilege(%s, %s, %s)', [APP, f'public.{table}', p])]
        extra = [p for p in NOT_GRANTED if one('select has_table_privilege(%s, %s, %s)', [APP, f'public.{table}', p])]
        return have, extra

    def report(as_app):
        ok = True
        rec = recorded()
        print(f'== recorded: {sorted(".".join(m) for m in rec)}')
        ok &= rec == set(MIGRATIONS)
        plan = pending()
        print(f'== pending plan: {[".".join(m) for m in plan] or "none"}')
        ok &= plan == []
        for table in ALL_TABLES:
            owner, identity = table_facts(table)
            have, extra = privileges(table) if owner else ([], [])
            print(f'== public.{table}: owner={owner or "MISSING"} id_identity={identity!r} '
                  f'{APP} has={",".join(have) or "none"} unexpected={",".join(extra) or "none"}')
            ok &= owner == ADMIN and identity == 'd' and have == DML and not extra
        create = one("select has_schema_privilege(%s, 'public', 'CREATE')", [APP])
        usage = one("select has_schema_privilege(%s, 'public', 'USAGE')", [APP])
        print(f'== schema public for {APP}: USAGE={usage} CREATE={create}  (expect True / False)')
        ok &= bool(usage) and not create
        if as_app:
            ok &= app_write()
        print(f'RESULT {"PASS" if ok else "FAIL"}', flush=True)
        return ok

    def app_write():
        """Insert, update and delete one row in every new table through the release's own models, as the app role,
        inside a transaction that is rolled back. No signal, task or on_commit hook survives the rollback."""
        from django.contrib.auth import get_user_model
        from django.utils import timezone

        from billing.models import StripeCheckoutRecord, StripeInvoicePayment
        from growth.cohort_models import LaunchCohort, LaunchEvent, LaunchMember

        class Rollback(Exception):
            pass
        marker = 'admin-kit-verify'
        now = timezone.now()
        try:
            with transaction.atomic():
                checkout = StripeCheckoutRecord.objects.create(stripe_session_id=f'cs_{marker}', livemode=False)
                invoice = StripeInvoicePayment.objects.create(stripe_invoice_id=f'in_{marker}', livemode=False,
                                                              amount_paid=0, paid_at=now)
                cohort = LaunchCohort.objects.create(name=marker, starts_at=now, enabled=False)
                someone = get_user_model().objects.order_by('pk').first()
                if someone is not None:
                    cohort.excluded_users.add(someone)
                member = LaunchMember.objects.create(cohort=cohort, user=None, position=100, joined_at=now)
                event = LaunchEvent.objects.create(member=member, kind=marker, key=marker, occurred_at=now,
                                                   source='server')
                for obj, field, value in ((checkout, 'purpose', marker), (invoice, 'billing_reason', marker),
                                          (cohort, 'name', marker + '-u'), (event, 'key', marker + '-u')):
                    setattr(obj, field, value)
                    obj.save(update_fields=[field])
                if someone is not None:
                    cohort.excluded_users.remove(someone)
                event.delete()
                member.delete()
                cohort.delete()
                invoice.delete()
                checkout.delete()
                print(f'== write as {one("select current_user")}: insert/update/delete on all '
                      f'{len(ALL_TABLES) if someone is not None else len(ALL_TABLES) - 1} tables ok; rolled back')
                raise Rollback
        except Rollback:
            pass
        except Exception as exc:  # noqa: BLE001
            print(f'== write FAILED: {type(exc).__name__}: {str(exc).splitlines()[0][:200]}')
            return False
        left = (StripeCheckoutRecord.objects.filter(stripe_session_id=f'cs_{marker}').count()
                + StripeInvoicePayment.objects.filter(stripe_invoice_id=f'in_{marker}').count()
                + LaunchCohort.objects.filter(name__startswith=marker).count())
        print(f'== rows left behind: {left}')
        return left == 0

    if mode == 'verify':
        if user != APP:
            stop(f'verify must run as {APP}')
        return 0 if report(as_app=True) else 1

    if user != ADMIN:
        stop(f'current_user is not {ADMIN}')
    if not one("select has_schema_privilege(current_user, 'public', 'CREATE')"):
        stop(f'{ADMIN} cannot CREATE in schema public on this database')
    action, todo = state()

    if mode == 'preflight':
        print('PREFLIGHT PASS: ' + (f'apply will run {", ".join(".".join(m) for m in todo)} and grant DML on '
                                    f'{len(ALL_TABLES)} tables in one transaction' if action == 'migrate'
                                    else 'both recorded; apply will only (re)grant and report'))
        return 0

    # apply
    if input(f'Type {CONFIRM} to create the tables and grants now: ').strip() != CONFIRM:
        stop('not confirmed')
    try:
        with transaction.atomic():
            with connection.cursor() as k:
                k.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
                # if this client dies mid-run, the server notices within a second and rolls everything back
                k.execute("SET LOCAL client_connection_check_interval = '1s'")
            for app, name in todo:
                print(f'applying {app}.{name} (uncommitted until the end)', flush=True)
                call_command('migrate', app, name, interactive=False, verbosity=1)
            after_action, _ = state(quiet=True)
            if after_action != 'grant-only':
                raise Stop('migrations did not end with both recorded and all six tables present')
            for table in ALL_TABLES:
                owner, identity = table_facts(table)
                print(f'{table}: owner={owner} id identity={identity!r}', flush=True)
                if owner != ADMIN:
                    raise Stop(f'{table} is owned by {owner}, not {ADMIN}')
                if identity != 'd':
                    raise Stop(f'{table}.id is not GENERATED BY DEFAULT AS IDENTITY: review sequence privileges')
                with connection.cursor() as k:
                    k.execute(f'GRANT {", ".join(DML)} ON TABLE public.{table} TO {APP}')
            print(f'granted {", ".join(DML)} on {len(ALL_TABLES)} tables to {APP}; committing', flush=True)
    except Stop as exc:
        stop(f'{exc}; the transaction was rolled back')
    except Exception as exc:  # noqa: BLE001
        stop(f'{type(exc).__name__}: {str(exc).splitlines()[0][:300]}; the transaction was rolled back')
    if not report(as_app=False):
        return 1
    print('COMMITTED: billing 0010, growth 0002 and the grants. Next: admin_db.sh verify (as the app role).', flush=True)
    return 0


if __name__ == '__main__':
    mode = sys.argv[1] if len(sys.argv) > 1 else ''
    if mode not in ('preflight', 'apply', 'verify'):
        stop('usage: admin_migrate.py preflight|apply|verify')
    sys.exit(main(mode))
