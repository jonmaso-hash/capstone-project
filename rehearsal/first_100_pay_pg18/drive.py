"""REHEARSAL ONLY. Payment metrics candidate 22d13cc on a disposable PostgreSQL 18, two upgrade paths:

  A  production e0b4389  -> 22d13cc: growth 0002 + billing 0010 pending
  B  main a655210        -> 22d13cc: billing 0010 only

The candidate probe runs with a real Redis (a disposable container it stops, restarts and replaces with a hung
socket) and a real Celery worker, so invoice verification happens in the background as in production.

Each database is built by the OWNER (postgres) at the starting release. The app role then gets what production's role
has: CONNECT, USAGE on public (no CREATE), DML on every existing table, no default privileges. The owner applies the
migrations and grants the app role DML on exactly the new tables, in one transaction. The candidate and the old release
then run as the app role. Every credential is a dummy for a throwaway database on the runner.
"""
import json
import os
import pathlib
import subprocess
import sys

import psycopg2

OUT = pathlib.Path(os.environ.get('REHEARSAL_OUT', 'rehearsal-out')).resolve()
OUT.mkdir(parents=True, exist_ok=True)
HERE = pathlib.Path(__file__).resolve().parent
PW = os.environ['PGPASSWORD']
ADMIN = dict(host='localhost', port=5432, user='postgres', password=PW, dbname='postgres')
APP, APP_PW = 'interlink_app_rehearsal', 'app-rehearsal-dummy'
LEDGER = 'billing.0010_launch_payment_ledger'
GROWTH = 'growth.0002_launchcohort_launchmember_launchevent_and_more'
LEDGER_TABLES = {'billing_stripecheckoutrecord', 'billing_stripeinvoicepayment'}
GROWTH_TABLES = {'growth_launchcohort', 'growth_launchmember', 'growth_launchevent', 'growth_launchcohort_excluded_users'}
steps = []
REDIS = 'reh-redis'
# The candidate probe queues to a real broker; everything else keeps CI's in-process Celery.
CANDIDATE_ENV = {'CELERY_TASK_ALWAYS_EAGER': 'False', 'CELERY_BROKER_URL': 'redis://127.0.0.1:6379/0',
                 'CELERY_RESULT_BACKEND': 'redis://127.0.0.1:6379/1'}


def docker(*args):
    return subprocess.run(['docker', *args], capture_output=True, text=True, timeout=300, stdin=subprocess.DEVNULL)


def record(name, ok, detail=''):
    steps.append({'step': name, 'ok': bool(ok), 'detail': str(detail)[:900]})
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:300]}", flush=True)


def url(db, owner=True):
    return f'postgres://postgres:{PW}@localhost:5432/{db}' if owner else f'postgres://{APP}:{APP_PW}@localhost:5432/{db}'


def run(name, tree, args, db, owner=True, expect=0, env=None, check_fn=None):
    full_env = {**os.environ, 'DATABASE_URL': url(db, owner), 'EXPECT_ROLE': 'postgres' if owner else APP, **(env or {})}
    p = subprocess.run(args, cwd=tree, env=full_env, capture_output=True, text=True, timeout=2400, stdin=subprocess.DEVNULL)
    (OUT / f'{name}.log').write_text(f'$ {" ".join(map(str, args))}  (cwd={tree}, role={"owner" if owner else APP})\n'
                                     f'rc={p.returncode}\n{p.stdout}\n--- stderr ---\n{p.stderr}')
    ok = expect is None or p.returncode == expect
    detail = f'rc={p.returncode}'
    if ok and check_fn:
        ok, detail = check_fn(p.stdout + p.stderr)
    record(name, ok, detail)
    return p


def manage(name, tree, db, *args, **kw):
    return run(name, tree, [sys.executable, 'manage.py', *args], db, **kw)


def sql(query, params=None, db='postgres'):
    conn = psycopg2.connect(**{**ADMIN, 'dbname': db})
    conn.autocommit = True  # not "with conn": that opens a transaction, and CREATE/DROP DATABASE cannot run in one
    try:
        with conn.cursor() as cur:
            cur.execute(query, params)
            return cur.fetchall() if cur.description else None
    finally:
        conn.close()


def plan_is(expected):
    def judge(text):
        names = [line.strip() for line in text.splitlines()
                 if line.strip() and not line.startswith((' ', 'Planned')) and '.' in line and ' ' not in line.strip()]
        return sorted(names) == sorted(expected) and len(set(names)) == len(names), names
    return judge


def tables(db):
    return {r[0] for r in sql("select tablename from pg_tables where schemaname='public'", db=db)}


def app_dml(db, table):
    return {p: sql('select has_table_privilege(%s, %s, %s)', [APP, f'public.{table}', p], db=db)[0][0]
            for p in ('SELECT', 'INSERT', 'UPDATE', 'DELETE', 'TRUNCATE', 'REFERENCES', 'TRIGGER')}


def probe(name, tree, script, db, tag, env=None):
    out = OUT / f'{name}.json'
    run(name + '_run', tree, [sys.executable, str(HERE / script), tag, str(out)], db, owner=False, expect=None,
        env=env)
    if not out.exists():
        record(name, False, 'no result file')
        return
    result = json.loads(out.read_text())
    ordinary = [c for c in result['checks'] if not c.get('finding')]
    failed = [c['name'] for c in ordinary if not c['ok']]
    record(name, not failed, f"{sum(c['ok'] for c in ordinary)}/{len(ordinary)} failed={failed}")
    for c in result['checks']:
        if c.get('finding'):
            record(f'{name} FINDING: {c["name"]}', c['ok'], c['detail'])
    if result.get('info'):
        record(f'{name} values', True, json.dumps(result['info'], default=str))


def owner_apply(name, db, expect_new):
    out = OUT / f'{name}.json'
    run(name, 'cand', [sys.executable, str(HERE / 'owner_apply.py'), APP, str(out)], db)
    if not out.exists():
        record(f'{name} report', False, 'missing')
        return
    report = json.loads(out.read_text())
    new = set(report['new_tables'])
    record(f'{name}: new tables are exactly the expected set', new == expect_new, sorted(new))
    before = {t: v['app_privileges_before_grant'] for t, v in report['tables'].items()}
    record(f'{name}: app role had NO access to the new tables before the grant',
           all(not any(p.values()) for p in before.values()), before)
    record(f'{name}: every new table is owner-owned with an identity id (no sequence grant needed)',
           all(v['owner'] == 'postgres' and v['id_identity'] == 'd' for v in report['tables'].values()),
           {t: (v['owner'], v['id_identity']) for t, v in report['tables'].items()})
    after = {t: app_dml(db, t) for t in new}
    record(f'{name}: app role now has exactly SELECT/INSERT/UPDATE/DELETE on them',
           all(p == {'SELECT': True, 'INSERT': True, 'UPDATE': True, 'DELETE': True, 'TRUNCATE': False,
                     'REFERENCES': False, 'TRIGGER': False} for p in after.values()), after)
    record(f'{name}: grants', True, sorted(v['grant'] for v in report['tables'].values()))


def build(db, tree):
    sql(f'DROP DATABASE IF EXISTS {db}')
    sql(f'CREATE DATABASE {db}')
    manage(f'{db}_build_at_{tree}', tree, db, 'migrate', '--noinput')
    sql(f'GRANT CONNECT ON DATABASE {db} TO {APP}')
    for stmt in (f'REVOKE CREATE ON SCHEMA public FROM PUBLIC', f'GRANT USAGE ON SCHEMA public TO {APP}',
                 f'GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {APP}',
                 f'GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {APP}'):
        sql(stmt, db=db)
    record(f'{db}: app role has no CREATE on public and no default privileges',
           sql("select has_schema_privilege(%s, 'public', 'CREATE')", [APP], db=db)[0][0] is False
           and not sql('select 1 from pg_default_acl', db=db), 'production-like role')


def path(db, base_tree, pending, new_tables, tag):
    build(db, base_tree)
    manage(f'{db}_old_code_check', base_tree, db, 'check', owner=False)
    manage(f'{db}_cand_migrate_check_before_is_pending', 'cand', db, 'migrate', '--check', owner=False, expect=1)
    manage(f'{db}_cand_plan_is_exactly_{len(pending)}', 'cand', db, 'migrate', '--plan', owner=False,
           check_fn=plan_is(pending))
    applied = len(sql('select 1 from django_migrations', db=db))
    manage(f'{db}_app_role_cannot_migrate', 'cand', db, 'migrate', '--noinput', owner=False, expect=1,
           check_fn=lambda text: ('permission denied' in text, 'permission denied for schema public'
                                  if 'permission denied' in text else text[-300:]))
    record(f'{db}: the refused app-role migrate left nothing behind',
           len(sql('select 1 from django_migrations', db=db)) == applied and not (new_tables & tables(db)))
    owner_apply(f'{db}_owner_apply', db, new_tables)
    manage(f'{db}_cand_migrate_check_after', 'cand', db, 'migrate', '--check', owner=False)
    manage(f'{db}_cand_makemigrations_check', 'cand', db, 'makemigrations', '--check', '--dry-run', owner=False)
    manage(f'{db}_cand_check', 'cand', db, 'check', owner=False)
    flush = docker('exec', REDIS, 'redis-cli', 'flushall')
    record(f'{db}: Redis empty before the candidate probe', flush.stdout.strip() == 'OK', flush.stdout + flush.stderr)
    probe(f'{db}_candidate_probe', 'cand', 'probe_new.py', db, f'{tag}new', env=CANDIDATE_ENV)
    manage(f'{db}_old_code_check_on_upgraded_schema', base_tree, db, 'check', owner=False)
    probe(f'{db}_old_release_probe', base_tree, 'probe_old.py', db, f'{tag}old')
    # Reversal and re-apply: re-created tables come back WITHOUT the grant, so the kit must grant again.
    manage(f'{db}_owner_reverse_ledger', 'cand', db, 'migrate', 'billing', '0009', '--noinput')
    record(f'{db}: reversal dropped only the ledger tables',
           not (LEDGER_TABLES & tables(db)) and GROWTH_TABLES <= tables(db), sorted(tables(db) & (LEDGER_TABLES | GROWTH_TABLES)))
    probe(f'{db}_old_release_probe_after_reversal', base_tree, 'probe_old.py', db, f'{tag}rev')
    owner_apply(f'{db}_owner_reapply', db, LEDGER_TABLES)
    manage(f'{db}_cand_migrate_check_after_reapply', 'cand', db, 'migrate', '--check', owner=False)


record('postgres version', True, sql('SHOW server_version')[0][0])
for tree, sha in (('base', os.environ['BASE_SHA']), ('main', os.environ['MAIN_SHA']), ('cand', os.environ['CAND_SHA'])):
    head = subprocess.run(['git', '-C', tree, 'rev-parse', 'HEAD'], capture_output=True, text=True).stdout.strip()
    record(f'{tree} is {sha[:7]}', head == sha, head)
docker('rm', '-f', REDIS)
started = docker('run', '-d', '--name', REDIS, '-p', '127.0.0.1:6379:6379', 'redis:7-alpine')
for _ in range(60):
    if docker('exec', REDIS, 'redis-cli', 'ping').stdout.strip() == 'PONG':
        break
    subprocess.run(['sleep', '1'])
record('disposable Redis container is up', docker('exec', REDIS, 'redis-cli', 'ping').stdout.strip() == 'PONG',
       (started.stdout.strip()[:12], started.stderr[-200:]))
sql(f"DROP ROLE IF EXISTS {APP}")
sql(f"CREATE ROLE {APP} LOGIN PASSWORD '{APP_PW}' NOSUPERUSER NOCREATEDB NOCREATEROLE")

path('paya', 'base', [GROWTH, LEDGER], GROWTH_TABLES | LEDGER_TABLES, 'a')
path('payb', 'main', [LEDGER], LEDGER_TABLES, 'b')

# The candidate's own payment-metric tests, on PostgreSQL (the owner may create the test database).
manage('cand_payment_tests_on_postgres', 'cand', 'paya', 'test', '--noinput', '--verbosity=2',
       'billing.tests_payment_ledger', 'billing.tests_webhook_signed', 'growth')

failed = [s for s in steps if not s['ok']]
(OUT / 'summary.json').write_text(json.dumps({'passed': len(steps) - len(failed), 'total': len(steps), 'steps': steps},
                                             indent=2))
print(f'REHEARSAL {len(steps) - len(failed)}/{len(steps)} steps passed; failed: {[s["step"] for s in failed]}', flush=True)
sys.exit(1 if failed else 0)
