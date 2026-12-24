#!/usr/bin/env python3
"""REHEARSAL ONLY (GitHub runner): the owner kit for billing 0010 + growth 0002 (kit/, byte-identical to the reviewed
copy; the workflow checks its sha256 manifest) end to end on disposable PostgreSQL 18 with TLS verify-full, upgraded
from production's exact 234 applied migrations, with the production owner/app role split and the OLD release e0b4389
running as interlink-web-prod / interlink-worker-prod. The kit is driven through a pseudo-terminal (pexpect) as an
operator would type, with dummy passwords.

Needs: CAND_SHA, CAND_IMAGE, OLD_IMAGE, PG_IMAGE; pip install pexpect."""
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pexpect

HERE = Path(__file__).resolve().parent
KIT = HERE / 'kit'
CAND_SHA, CAND, OLD = os.environ['CAND_SHA'], os.environ['CAND_IMAGE'], os.environ['OLD_IMAGE']
PG_IMAGE = os.environ.get('PG_IMAGE', 'pgvector/pgvector:pg18')
OUT = Path(os.environ.get('REHEARSAL_OUT', 'kit-out')).resolve()
NET, DB, APP, PGHOST = 'kitnet', 'interlink_foundry_db', 'interlink_prod_app', 'kit-pg'
OWNER_PW, APP_PW = 'owner-kit-dummy', 'app-kit-dummy'
WEB, WORKER, NODE = 'interlink-web-prod', 'interlink-worker-prod', 'production@ec2'
KIT_CONTAINER = 'launch-ledger-admin-kit'
CERTS = Path(os.environ.get('RUNNER_TEMP', '/tmp')) / 'kit-certs'
MIGS = [('billing', '0010_launch_payment_ledger'), ('growth', '0002_launchcohort_launchmember_launchevent_and_more')]
TABLES = ['billing_stripecheckoutrecord', 'billing_stripeinvoicepayment', 'growth_launchcohort',
          'growth_launchcohort_excluded_users', 'growth_launchmember', 'growth_launchevent']
DML = {'SELECT', 'INSERT', 'UPDATE', 'DELETE'}
T0 = time.time()
RESULTS = []


def log(*a):
    print(f'[{time.time() - T0:7.1f}s]', *a, flush=True)


def check(cid, name, ok, detail=''):
    status = 'PASS' if ok else 'FAIL'
    RESULTS.append(dict(id=cid, name=name, status=status, detail=str(detail)))
    log(f'{status} {cid} {name}' + (f' -- {detail}' if detail else ''))
    return ok


def run(args, timeout=600, input=None):
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=timeout, input=input)
        return r.returncode, r.stdout, r.stderr
    except subprocess.TimeoutExpired:
        return 124, '', 'timeout'


def psql(sql, user='postgres'):
    code, out, err = run(['docker', 'exec', PGHOST, 'psql', '-U', user, '-d', DB, '-v', 'ON_ERROR_STOP=1', '-At', '-c', sql])
    if code:
        log('psql failed:', err.strip()[-300:])
    return out.strip()


def env_args(user, pw):
    e = {'DEBUG': 'False', 'SECRET_KEY': 'kit-rehearsal-not-secret', 'ALLOWED_HOSTS': 'localhost,127.0.0.1,testserver',
         'DATABASE_URL': f'postgres://{user}:{pw}@{PGHOST}:5432/{DB}', 'PGSSLMODE': 'verify-full',
         'PGSSLROOTCERT': '/run/rds-ca.pem', 'CELERY_BROKER_URL': 'redis://kit-redis:6379/0',
         'CELERY_RESULT_BACKEND': 'redis://kit-redis:6379/1', 'CACHE_URL': 'redis://kit-redis:6379/2',
         'STRIPE_SECRET_KEY': 'sk_test_kit_simulated', 'STRIPE_PUBLISHABLE_KEY': 'pk_test_kit_simulated',
         'STRIPE_WEBHOOK_SECRET': 'whsec_kit_simulated', 'STRIPE_FOUNDER_PRICE_ID': 'price_kit_founder',
         'MIXPANEL_TOKEN': '', 'ANTHROPIC_API_KEY': '', 'FILED_API_KEY': '', 'ALLOW_EPHEMERAL_MEDIA': 'True',
         'RUN_MIGRATIONS': '0'}
    return sum((['-e', f'{k}={v}'] for k, v in e.items()), [])


CA_MOUNT = ['-v', f'{CERTS}/ca.pem:/run/rds-ca.pem:ro']
PROBES = ['-v', f'{HERE}:/kitreh:ro']


def manage(image, user, pw, *args, timeout=900):
    return run(['docker', 'run', '--rm', '--network', NET, *env_args(user, pw), *CA_MOUNT,
                '--entrypoint', 'python', image, 'manage.py', *args], timeout=timeout)


def recorded():
    rows = psql("select app || '.' || name from django_migrations where (app, name) in "
                "(('billing', '0010_launch_payment_ledger'), "
                "('growth', '0002_launchcohort_launchmember_launchevent_and_more')) order by 1")
    return [r for r in rows.splitlines() if r]


def new_tables():
    names = ','.join(f"'{t}'" for t in TABLES)
    return [r for r in psql(f"select tablename from pg_tables where schemaname='public' and tablename in ({names}) "
                            "order by 1").splitlines() if r]


def app_grants():
    """{table: set(privileges)} the app role holds on the new tables, from the catalog (independent of the kit)."""
    names = ','.join(f"'{t}'" for t in TABLES)
    rows = psql(f"select table_name || ' ' || privilege_type from information_schema.role_table_grants "
                f"where grantee = '{APP}' and table_schema = 'public' and table_name in ({names})")
    out = {}
    for r in rows.splitlines():
        if r:
            t, p = r.split(' ', 1)
            out.setdefault(t, set()).add(p)
    return out


def kit_backends():
    return psql("select count(*) from pg_stat_activity where usename='postgres' and application_name <> 'psql' "
                "and backend_type='client backend' and pid <> pg_backend_pid()")


def no_leftovers():
    envs = sorted(p.name for p in KIT.glob('admin.*.env'))
    code, _, _ = run(['docker', 'container', 'inspect', KIT_CONTAINER])
    return not envs and code != 0, f'env files {envs}; kit container exists {code == 0}'


def unchanged():
    return recorded() == [] and new_tables() == [] and app_grants() == {}


def kit(mode, answers=(), hold=None, timeout=300):
    """Run admin_db.sh like an operator. answers: (prompt regex, reply) pairs. hold: (pattern, callback)."""
    logf = OUT / f'kit-{len(RESULTS):02d}-{mode}.log'
    child = pexpect.spawn('bash', ['admin_db.sh', mode, CAND_SHA], cwd=str(KIT), encoding='utf-8', timeout=timeout,
                          env={**os.environ, 'KIT_CA': f'{CERTS}/ca.pem', 'KIT_DOCKER': 'docker'})
    child.logfile_read = open(logf, 'w', encoding='utf-8')     # what the operator sees; passwords are not echoed
    try:
        for prompt, reply in answers:
            if child.expect([prompt, pexpect.EOF]) == 1:
                break
            child.sendline(reply)
        if hold:
            pattern, action = hold
            if child.expect([pattern, pexpect.EOF]) == 0:
                action(child)
        child.expect(pexpect.EOF)
    except pexpect.TIMEOUT:
        log(f'kit {mode} timed out')
        child.terminate(force=True)
    child.close()
    child.logfile_read.close()
    text = re.sub(r'\x1b\[[0-9;?]*[A-Za-z]', '', logf.read_text(encoding='utf-8')).replace('\r', '')
    logf.write_text(text, encoding='utf-8')
    code = child.exitstatus if child.exitstatus is not None else -(child.signalstatus or 1000)
    print(f'::group::transcript {logf.name} (exit {code})', flush=True)
    print(text, flush=True)
    print('::endgroup::', flush=True)
    return code, text


PW = (r'Password for RDS user postgres', OWNER_PW)
OK = (r'Type APPLY to create', 'APPLY')

SMOKE = r'''
import json, urllib.request, urllib.error
out = {}
for p in ['/', '/billing/pricing/', '/accounts/login/', '/api/v1/zelda/health/']:
    req = urllib.request.Request('http://127.0.0.1:8000' + p, headers={'Host': 'localhost', 'X-Forwarded-Proto': 'https'})
    try:
        out[p] = urllib.request.urlopen(req, timeout=30).status
    except urllib.error.HTTPError as e:
        out[p] = e.code
    except Exception as e:
        out[p] = type(e).__name__
print('SMOKE ' + json.dumps(out))
'''


def old_release(cid, tag):
    """The old e0b4389 release, as the app role over TLS: HTTP pages (one writes a PageEvent), a Celery round trip
    through the old worker, migrate --check, and the payment-flow probe (checkout + 5 webhooks + product order)."""
    code, out, err = run(['docker', 'exec', WEB, 'python', '-c', SMOKE], timeout=180)
    pages = json.loads(next((ln[6:] for ln in out.splitlines() if ln.startswith('SMOKE ')), '{}'))
    code_acc, acc, _ = run(['docker', 'exec', '-w', '/app', WEB, 'python', 'manage.py', 'shell', '-c',
                            "from config.celery import app; print('ACC', list(app.send_task('celery.accumulate', "
                            "args=(1, 2)).get(timeout=60)))"], timeout=180)
    code_chk, _, chk_err = run(['docker', 'exec', '-w', '/app', WEB, 'python', 'manage.py', 'migrate', '--check'],
                               timeout=300)
    code_p, pout, perr = run(['docker', 'exec', '-w', '/app', '-e', f'EXPECT_ROLE={APP}', WEB, 'python',
                              '/kitreh/probes/old_release.py', tag, f'/tmp/old_{tag}.json'], timeout=600)
    m = re.search(r'OLD PROBE (\d+)/(\d+)', pout)
    (OUT / f'old_release_{tag}.log').write_text(pout + perr, encoding='utf-8')
    print(f'::group::old release probe {tag} (exit {code_p})', flush=True)
    print(pout + perr[-3000:], flush=True)
    print('::endgroup::', flush=True)
    ok = (pages and all(v == 200 for v in pages.values()) and 'ACC [1, 2]' in acc and code_chk == 0
          and code_p == 0 and m is not None and m.group(1) == m.group(2))
    return check(cid, f'old release e0b4389 works ({tag}): pages 200, Celery round trip, migrate --check, '
                      'checkout + webhooks + product order', ok,
                 f'pages {pages}; celery {acc.strip().splitlines()[-1:] if acc.strip() else code_acc}; '
                 f'migrate --check rc {code_chk} {chk_err.strip()[-120:] if code_chk else ""}; '
                 f'payment probe {m.group(0) if m else perr.strip()[-300:]}')


def setup():
    OUT.mkdir(parents=True, exist_ok=True)
    CERTS.mkdir(parents=True, exist_ok=True)
    c = str(CERTS)
    for cmd in (f'openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj /CN=kit-rehearsal-ca -keyout {c}/ca.key -out {c}/ca.pem',
                f'openssl req -newkey rsa:2048 -nodes -subj /CN={PGHOST} -keyout {c}/server.key -out {c}/server.csr',
                f"bash -c 'openssl x509 -req -in {c}/server.csr -CA {c}/ca.pem -CAkey {c}/ca.key -CAcreateserial -days 2 "
                f"-extfile <(printf subjectAltName=DNS:{PGHOST}) -out {c}/server.pem'"):
        code, _, err = run(['bash', '-c', cmd])
        assert code == 0, err
    os.chmod(f'{c}/ca.pem', 0o644)
    run(['docker', 'network', 'create', NET])
    run(['docker', 'run', '-d', '--name', PGHOST, '--network', NET, '-e', f'POSTGRES_PASSWORD={OWNER_PW}',
         '-e', f'POSTGRES_DB={DB}', PG_IMAGE])
    run(['docker', 'run', '-d', '--name', 'kit-redis', '--network', NET, 'redis:7-alpine'])
    for _ in range(45):
        if run(['docker', 'exec', PGHOST, 'pg_isready', '-U', 'postgres', '-d', DB])[0] == 0:
            break
        time.sleep(2)
    time.sleep(3)
    for f in ('server.pem', 'server.key'):
        run(['docker', 'cp', f'{c}/{f}', f'{PGHOST}:/var/lib/postgresql/{f}'])
    run(['docker', 'exec', '-u', 'root', PGHOST, 'bash', '-c',
         'chown postgres:postgres /var/lib/postgresql/server.* && chmod 600 /var/lib/postgresql/server.key'])
    psql("alter system set ssl = on")
    psql("alter system set ssl_cert_file = '/var/lib/postgresql/server.pem'")
    psql("alter system set ssl_key_file = '/var/lib/postgresql/server.key'")
    psql('select pg_reload_conf()')
    time.sleep(2)
    check('S1', 'disposable PostgreSQL 18 with TLS on', psql('show server_version').startswith('18')
          and psql('show ssl') == 'on', f"{psql('show server_version')}; ssl {psql('show ssl')}")

    code, _, err = manage(OLD, 'postgres', OWNER_PW, 'migrate', '--noinput')
    expected = {tuple(r) for r in json.loads((HERE / 'fixtures' / 'prod_applied_migrations.json').read_text())}
    applied = {tuple(r.split(' ', 1)) for r in psql("select app || ' ' || name from django_migrations").splitlines() if r}
    check('S2', "schema built by e0b4389 as the owner has production's 234 applied migrations exactly",
          code == 0 and applied == expected and len(expected) == 234,
          f'{len(applied)} applied; missing {sorted(expected - applied)[:5]}; extra {sorted(applied - expected)[:5]}; '
          f'{err[-200:] if code else ""}')
    # Production's split: tables owned by postgres; the app role has USAGE (no CREATE) on public and DML only.
    psql(f"create role {APP} login password '{APP_PW}' nosuperuser nocreatedb nocreaterole")
    psql(f'grant connect on database {DB} to {APP}')
    psql(f'grant usage on schema public to {APP}')
    psql('revoke create on schema public from public')
    psql(f'grant select, insert, update, delete on all tables in schema public to {APP}')
    owners = psql("select string_agg(distinct tableowner, ',') from pg_tables where schemaname='public'")
    check('S3', 'production-like roles: every table owned by postgres; app role no CREATE on public, not superuser, '
          'no default privileges',
          owners == 'postgres' and psql(f"select has_schema_privilege('{APP}', 'public', 'CREATE')") == 'f'
          and psql(f"select rolsuper from pg_roles where rolname='{APP}'") == 'f'
          and psql('select count(*) from pg_default_acl') == '0', f'owners {owners}')

    run(['docker', 'run', '-d', '--name', WORKER, '--network', NET, *env_args(APP, APP_PW), *CA_MOUNT, *PROBES, OLD,
         'celery', '-A', 'config', 'worker', '--loglevel=info', '--concurrency=2', f'--hostname={NODE}'])
    run(['docker', 'run', '-d', '--name', WEB, '--network', NET, *env_args(APP, APP_PW), *CA_MOUNT, *PROBES, OLD])
    ping = health = False
    for _ in range(60):
        if not ping:
            code, out, _ = run(['docker', 'exec', WORKER, 'celery', '-A', 'config', 'inspect', 'ping', '--timeout', '5'],
                               timeout=60)
            ping = code == 0 and NODE in out
        if not health:
            code, out, _ = run(['docker', 'exec', WEB, 'python', '-c', SMOKE], timeout=120)
            health = '"/api/v1/zelda/health/": 200' in out
        if ping and health:
            break
        time.sleep(4)
    tls = {}
    for cname in (WEB, WORKER):
        code, out, _ = run(['docker', 'exec', '-w', '/app', cname, 'python', '/kitreh/probes/tls.py'], timeout=120)
        line = next((ln[7:] for ln in out.splitlines() if ln.startswith('COMPAT ')), '{}')
        tls[cname] = json.loads(line)
    check('S4', 'old e0b4389 as interlink-web-prod + interlink-worker-prod, both on the app role over TLS',
          ping and health and all(t.get('db_user') == APP and t.get('ssl') is True for t in tls.values()),
          f'worker ping {ping}; web health {health}; {tls}')
    old_release('S5', 'baseline')


def blocker(seconds):
    """Another session holds the name growth_launchevent in an open transaction, so the kit's growth 0002 waits on
    it after billing 0010 and three growth tables already ran inside the kit's transaction."""
    p = subprocess.Popen(['docker', 'exec', '-i', PGHOST, 'psql', '-U', 'postgres', '-d', DB, '-q'],
                         stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, text=True)
    p.stdin.write(f'begin; create table growth_launchevent (blocker int); select pg_sleep({seconds}); rollback;\n')
    p.stdin.flush()
    time.sleep(2)
    return p


def release(p):
    p.terminate()
    run(['docker', 'exec', PGHOST, 'psql', '-U', 'postgres', '-d', DB, '-c',
         "select pg_terminate_backend(pid) from pg_stat_activity where query like '%pg_sleep%' and pid <> pg_backend_pid()"])
    time.sleep(2)


def walk():
    code, out, err = run(['python3', str(KIT / 'test_classify.py'), str(KIT)])
    check('U1', 'kit/test_classify.py: every state case', code == 0 and '13/13 passed' in out, out.strip()[-80:])

    setup()

    # 1. preflight on production's state
    code, text = kit('preflight', [PW])
    check('K1', 'preflight: PASS, plan = billing 0010 + growth 0002, six grants, as postgres over verify-full; '
          'nothing changed',
          code == 0 and 'PREFLIGHT PASS: apply will run billing.0010_launch_payment_ledger, '
          'growth.0002_launchcohort_launchmember_launchevent_and_more and grant DML on 6 tables' in text
          and 'current_user=postgres' in text and 'sslmode=verify-full' in text and unchanged(),
          f'exit {code}; recorded {recorded()}; tables {new_tables()}')

    # 2. confirmation is required
    code, text = kit('apply', [PW, (r'Type APPLY to create', 'no')])
    ok, d = no_leftovers()
    check('K2', 'apply without the typed APPLY: STOP, nothing changed, no settings file or container left',
          code == 1 and 'STOP: not confirmed' in text and unchanged() and ok, f'exit {code}; {d}')

    # 3. injected failure on the LAST grant, after both migrations and five grants ran inside the transaction
    psql("create function kit_fail_grant() returns event_trigger language plpgsql as $f$ begin "
         "if current_query() ilike '%growth_launchevent%' then "
         "raise exception 'injected grant failure (rehearsal)'; end if; end $f$")
    psql("create event trigger kit_fail_grant on ddl_command_end when tag in ('GRANT') execute function kit_fail_grant()")
    code, text = kit('apply', [PW, OK])
    reached = [t for t in TABLES if f'{t}: owner=postgres' in text]
    ok, d = no_leftovers()
    backends = kit_backends()
    check('K3', 'injected failure on the 6th GRANT (after both migrations + 5 grants in the transaction): STOP, '
          'all rolled back (no record, no table, no grant), nothing left behind',
          code == 1 and 'injected grant failure' in text and 'the transaction was rolled back' in text
          and reached == TABLES and 'applying billing.0010' in text and 'applying growth.0002' in text
          and unchanged() and ok and backends == '0',
          f'exit {code}; tables reached before the failure {len(reached)}/6; after: recorded {recorded()}, '
          f'tables {new_tables()}, app grants {app_grants()}; postgres sessions {backends}; {d}')
    psql('drop event trigger kit_fail_grant')
    psql('drop function kit_fail_grant()')
    old_release('K4', 'after-grant-failure')

    # 4. the operator's session dies mid-transaction (container killed while waiting on a lock)
    blk = blocker(90)
    seen = {}

    def kill(child):
        time.sleep(3)
        seen['waiting'] = psql("select count(*) from pg_stat_activity where usename='postgres' and wait_event_type='Lock'")
        seen['visible_outside'] = (recorded(), new_tables())
        run(['docker', 'kill', KIT_CONTAINER])
        t = time.time()
        while time.time() - t < 30 and kit_backends() != '0':
            time.sleep(1)
        seen['gone_after_s'] = round(time.time() - t, 1)
    code, text = kit('apply', [PW, OK], hold=(r'applying growth\.0002', kill))
    release(blk)
    ok, d = no_leftovers()
    check('K5', 'kit container killed inside the transaction (billing 0010 done, growth 0002 waiting): server rolls '
          'everything back, nothing visible before or after',
          seen.get('waiting') == '1' and seen.get('visible_outside') == ([], []) and code != 0 and unchanged()
          and ok and seen.get('gone_after_s', 99) < 30,
          f'exit {code}; waiting {seen.get("waiting")}; visible while open {seen.get("visible_outside")}; '
          f'server dropped it in {seen.get("gone_after_s")} s; after: recorded {recorded()}, tables {new_tables()}; {d}')

    # 5. lock timeout
    blk = blocker(60)
    code, text = kit('apply', [PW, OK])
    release(blk)
    check('K6', 'lock held elsewhere: lock_timeout STOP, rolled back, nothing recorded',
          code == 1 and 'lock timeout' in text.lower() and 'rolled back' in text and unchanged(),
          f'exit {code}; recorded {recorded()}')

    # 6. resume: someone ran billing 0010 by hand (no grants)
    code, _, err = manage(CAND, 'postgres', OWNER_PW, 'migrate', 'billing', '0010_launch_payment_ledger', '--noinput')
    no_access = psql(f"select has_table_privilege('{APP}', 'public.billing_stripeinvoicepayment', 'SELECT')")
    check('K7', 'state left by a manual billing 0010: recorded, its 2 tables present, app role has NO access',
          code == 0 and recorded() == ['billing.0010_launch_payment_ledger'] and new_tables() == sorted(TABLES[:2])
          and no_access == 'f', f'recorded {recorded()}; tables {new_tables()}; app SELECT {no_access}; {err[-200:]}')
    code, text = kit('preflight', [PW])
    check('K8', 'preflight sees it: plan = growth 0002 only',
          code == 0 and 'PREFLIGHT PASS: apply will run growth.0002_launchcohort_launchmember_launchevent_and_more '
          'and grant DML on 6 tables' in text, f'exit {code}')

    # 7. the real apply
    code, text = kit('apply', [PW, OK])
    ok, d = no_leftovers()
    check('K9', 'apply resumes: growth 0002 only, then grants on all 6 tables, report PASS, nothing left behind',
          code == 0 and 'APPLY PASS' in text and 'RESULT PASS' in text and 'applying growth.0002' in text
          and 'applying billing' not in text and len(recorded()) == 2 and new_tables() == sorted(TABLES) and ok,
          f'exit {code}; recorded {recorded()}; {d}')
    grants = app_grants()
    owners = psql("select string_agg(tablename || '=' || tableowner, ',' order by tablename) from pg_tables "
                  f"where schemaname='public' and tablename in ({','.join(repr(t) for t in TABLES)})")
    extra = psql("select count(*) from (select t from unnest(array[" + ','.join(f"'public.{t}'" for t in TABLES)
                 + "]) t, unnest(array['TRUNCATE','REFERENCES','TRIGGER']) p "
                 f"where has_table_privilege('{APP}', t, p)) x")
    check('K10', 'catalog check (independent of the kit): app role holds exactly SELECT/INSERT/UPDATE/DELETE on each '
          'of the 6 tables, nothing more; all owned by postgres; still no CREATE on public',
          set(grants) == set(TABLES) and all(v == DML for v in grants.values()) and extra == '0'
          and owners.count('=postgres') == 6
          and psql(f"select has_schema_privilege('{APP}', 'public', 'CREATE')") == 'f',
          f'{ {t: sorted(v) for t, v in grants.items()} }; extra {extra}; owners {owners}')

    # 8. verify as the app role
    code, text = kit('verify')
    check('K11', 'verify as the app role: PASS, insert/update/delete on all 6 tables via the release models, '
          'rolled back, 0 rows left',
          code == 0 and f'write as {APP}: insert/update/delete on all 6 tables ok' in text
          and 'rows left behind: 0' in text and 'RESULT PASS' in text and 'VERIFIED' in text
          and psql('select count(*) from growth_launchcohort') == '0', f'exit {code}')
    code, _, err = manage(CAND, APP, APP_PW, 'migrate', '--check')
    check('K12', 'e0b1489 as the app role: migrate --check clean (nothing pending)', code == 0, err.strip()[-200:])

    # 9. negative control and repair
    psql(f'revoke delete on growth_launchcohort_excluded_users from {APP}')
    code, text = kit('verify')
    check('K13', 'negative control: DELETE revoked on one table -> verify FAIL, no VERIFIED',
          code == 1 and 'RESULT FAIL' in text and 'VERIFIED' not in text
          and 'growth_launchcohort_excluded_users: owner=postgres' in text, f'exit {code}')
    code, text = kit('apply', [PW, OK])
    check('K14', 'apply rerun is grant-only and restores it', code == 0 and 'applying' not in text
          and 'RESULT PASS' in text and app_grants().get('growth_launchcohort_excluded_users') == DML, f'exit {code}')
    code, text = kit('verify')
    check('K15', 'verify PASS again', code == 0 and 'RESULT PASS' in text and 'VERIFIED' in text, f'exit {code}')

    # 10. the old release on the upgraded schema
    old_release('K16', 'after-apply')
    code, out, _ = run(['docker', 'inspect', '-f', '{{.State.Running}} {{.RestartCount}}', WEB, WORKER])
    check('K17', 'old web and worker never restarted during the whole run', out.split() == ['true', '0', 'true', '0'],
          out.strip())


def finish():
    for c in (WEB, WORKER, PGHOST):
        code, out, err = run(['docker', 'logs', c])
        (OUT / f'{c}.log').write_text(out + err, encoding='utf-8')
    fails = [r for r in RESULTS if r['status'] != 'PASS']
    (OUT / 'kit_results.json').write_text(json.dumps(RESULTS, indent=1), encoding='utf-8')
    lines = ['# Owner kit rehearsal (billing 0010 + growth 0002 + six grants)', '',
             f'Release image `{CAND_SHA}`; old release e0b4389; {PG_IMAGE} with TLS verify-full.', '',
             f'**{len(RESULTS) - len(fails)} of {len(RESULTS)} PASS.**', '', '| Check | Status | Detail |', '|---|---|---|']
    lines += [f"| {r['id']} {r['name']} | {r['status']} | {r['detail'][:400].replace('|', '/')} |" for r in RESULTS]
    (OUT / 'kit_summary.md').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    if os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8') as fh:
            fh.write('\n'.join(lines) + '\n')
    log(f'done: {len(fails)} failed of {len(RESULTS)}')
    print(f'KIT REHEARSAL {len(RESULTS) - len(fails)}/{len(RESULTS)}', flush=True)
    shutil.rmtree(CERTS, ignore_errors=True)
    sys.exit(1 if fails else 0)


if __name__ == '__main__':
    try:
        walk()
    except Exception as exc:  # noqa: BLE001
        check('Z', 'the kit walk raised', False, f'{type(exc).__name__}: {exc}')
    finish()
