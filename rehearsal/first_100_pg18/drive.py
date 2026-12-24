"""REHEARSAL ONLY. Upgrade production baseline e0b4389 to the first-100 candidate on a
disposable PostgreSQL 18, prove the migration plan, reversal and old-code compatibility,
then run the concurrency/revenue/access probe and the cohort test modules on PostgreSQL.
Every credential here is a dummy for a throwaway database on the runner."""
import json
import os
import pathlib
import subprocess
import sys

import psycopg2

OUT = pathlib.Path(os.environ.get('REHEARSAL_OUT', 'rehearsal-out')).resolve()
OUT.mkdir(parents=True, exist_ok=True)
HERE = pathlib.Path(__file__).resolve().parent
ADMIN = dict(host='localhost', port=5432, user='postgres', password=os.environ['PGPASSWORD'], dbname='postgres')
DB = 'first100'
URL = f"postgres://postgres:{ADMIN['password']}@localhost:5432/{DB}"
MIGRATION = 'growth.0002_launchcohort_launchmember_launchevent_and_more'
CONSTRAINTS = {'launch_unique_position', 'launch_unique_user', 'launch_position_1_100', 'launch_event_once'}
steps = []


def record(name, ok, detail=''):
    steps.append({'step': name, 'ok': bool(ok), 'detail': str(detail)[:800]})
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:300]}", flush=True)


def run(name, tree, args, expect=0, env=None, check_fn=None):
    """Run a command in a tree. expect=None records the return code without judging it."""
    full_env = {**os.environ, 'DATABASE_URL': URL, **(env or {})}
    p = subprocess.run(args, cwd=tree, env=full_env, capture_output=True, text=True, timeout=2400, stdin=subprocess.DEVNULL)
    (OUT / f'{name}.log').write_text(f'$ {" ".join(args)}  (cwd={tree})\nrc={p.returncode}\n{p.stdout}\n--- stderr ---\n{p.stderr}')
    ok = expect is None or p.returncode == expect
    detail = f'rc={p.returncode}'
    if ok and check_fn:
        ok, detail = check_fn(p.stdout)
    record(name, ok, detail)
    return p


def manage(name, tree, *args, **kw):
    return run(name, tree, [sys.executable, 'manage.py', *args], **kw)


def sql(query, params=None, db=DB):
    conn = psycopg2.connect(**{**ADMIN, 'dbname': db})
    conn.autocommit = True
    # Not "with conn": since psycopg2 2.9 that opens a transaction even in autocommit,
    # and DROP/CREATE DATABASE cannot run inside one.
    try:
        with conn.cursor() as cur:
            cur.execute(query, params)
            rows = cur.fetchall() if cur.description else None
    finally:
        conn.close()
    return rows


def plan_is_exactly_growth_0002(stdout):
    names = [line.strip() for line in stdout.splitlines() if line and not line.startswith((' ', 'Planned'))]
    return names == [MIGRATION], names


# 0. A fresh, disposable database.
sql(f'DROP DATABASE IF EXISTS {DB}', db='postgres')
sql(f'CREATE DATABASE {DB}', db='postgres')
record('postgres version', True, sql('SHOW server_version')[0][0])

# 1. Production baseline schema and pre-launch accounts, using the e0b4389 code.
manage('base_migrate', 'base', 'migrate', '--noinput')
run('base_seed_prelaunch_accounts', 'base', [sys.executable, str(HERE / 'seed_base.py')])

# 2. The upgrade, as the release kit would see it.
manage('cand_migrate_check_before_is_pending', 'cand', 'migrate', '--check', expect=1)
manage('cand_migrate_plan_is_exactly_growth_0002', 'cand', 'migrate', '--plan', check_fn=plan_is_exactly_growth_0002)
manage('cand_migrate', 'cand', 'migrate', '--noinput')
manage('cand_migrate_check_after', 'cand', 'migrate', '--check')
manage('cand_makemigrations_check', 'cand', 'makemigrations', '--check', '--dry-run')
found = {r[0] for r in sql("SELECT conname FROM pg_constraint WHERE conname LIKE 'launch_%%'")}
record('postgres has every cohort constraint', CONSTRAINTS <= found, sorted(found))
check_def = sql("SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = 'launch_position_1_100'")
record('position check is 1..100', bool(check_def) and '>= 1' in check_def[0][0] and '<= 100' in check_def[0][0], check_def)

# 3. Rolling-release safety: the old code keeps working on the upgraded schema.
manage('base_check_on_upgraded_schema', 'base', 'check')
run('base_signup_on_upgraded_schema', 'base', [sys.executable, '-c',
    "import os,sys;sys.path.insert(0,os.getcwd());os.environ.setdefault('DJANGO_SETTINGS_MODULE','config.settings');"
    "import django;django.setup();from django.contrib.auth import get_user_model as g;"
    "u=g().objects.create_user('old_code_signup');print('created',u.pk);u.delete()"])

# 4. Reversal and re-apply.
manage('cand_reverse_to_growth_0001', 'cand', 'migrate', 'growth', '0001', '--noinput')
record('reversal dropped the cohort tables', sql("SELECT to_regclass('growth_launchcohort')")[0][0] is None)
manage('cand_reapply_growth_0002', 'cand', 'migrate', '--noinput')
manage('cand_migrate_check_after_reapply', 'cand', 'migrate', '--check')

# 5. Concurrency, cap, exclusions, constraints, revenue, metrics, staff-only access.
probe_out = OUT / 'probe.json'
run('cand_probe', 'cand', [sys.executable, str(HERE / 'probe.py')],
    env={'PROBE_OUT': str(probe_out), 'PROBE_WORKERS': '40'})
if probe_out.exists():
    probe = json.loads(probe_out.read_text())
    record('probe checks', probe['passed'] == probe['total'], f"{probe['passed']}/{probe['total']} info={probe['info'].get('control_no_lock')}")
else:
    record('probe checks', False, 'probe.json missing')

# 6. The patch's own tests, on PostgreSQL (Django creates test_first100 on this server).
manage('cand_cohort_tests_on_postgres', 'cand', 'test', '--noinput', '--verbosity=2',
       'growth', 'matchmaking.tests_product_analytics')

failed = [s for s in steps if not s['ok']]
(OUT / 'summary.json').write_text(json.dumps({'passed': len(steps) - len(failed), 'total': len(steps), 'steps': steps}, indent=2))
print(f'REHEARSAL {len(steps) - len(failed)}/{len(steps)} steps passed', flush=True)
sys.exit(1 if failed else 0)
