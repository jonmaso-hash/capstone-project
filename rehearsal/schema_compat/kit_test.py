#!/usr/bin/env python3
"""REHEARSAL ONLY (GitHub runner): test the owner's admin kit (kit/admin_db.sh) end to end against disposable
PostgreSQL 18 with TLS (verify-full, like RDS), production's 230 applied migrations, the owner/app role split, and the
two production containers by their production names (interlink-web-prod a452ed4, interlink-worker-prod ced4a43).
The kit is driven through a pseudo-terminal (pexpect) exactly as an operator would type, with dummy passwords.

Needs: CANDIDATE_IMAGE/SHA, OLD_WEB_IMAGE, OLD_WORKER_IMAGE, PG_IMAGE; pip install pexpect."""
import importlib.util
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
CAND, CAND_SHA = os.environ['CANDIDATE_IMAGE'], os.environ['CANDIDATE_SHA']
OLD_WEB, OLD_WORKER = os.environ['OLD_WEB_IMAGE'], os.environ['OLD_WORKER_IMAGE']
PG_IMAGE = os.environ.get('PG_IMAGE', 'pgvector/pgvector:pg18')
OUT = Path(os.environ.get('REHEARSAL_OUT', 'kit-out')).resolve()
NET, DB, APP, PGHOST = 'kitnet', 'interlink_foundry_db', 'interlink_prod_app', 'kit-pg'
OWNER_PW, APP_PW = 'owner-kit-dummy', 'app-kit-dummy'
WEB, WORKER, NODE = 'interlink-web-prod', 'interlink-worker-prod', 'production@ec2'
CERTS = Path(os.environ.get('RUNNER_TEMP', '/tmp')) / 'kit-certs'
NAMES = ['0047_document_extraction_coverage', '0048_insight_stated_source', '0049_ic_memo_worker_readiness',
         '0050_insight_stated_source_db_default']
T0 = time.time()
RESULTS = []


def log(*a):
    print(f'[{time.time() - T0:7.1f}s]', *a, flush=True)


def check(cid, name, ok, detail=''):
    status = 'PASS' if ok else 'FAIL'
    RESULTS.append(dict(id=cid, name=name, status=status, detail=detail))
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
    e = {'DEBUG': 'False', 'SECRET_KEY': 'kit-rehearsal-not-secret', 'ALLOWED_HOSTS': 'localhost,127.0.0.1',
         'DATABASE_URL': f'postgres://{user}:{pw}@{PGHOST}:5432/{DB}', 'PGSSLMODE': 'verify-full',
         'PGSSLROOTCERT': '/run/rds-ca.pem', 'CELERY_BROKER_URL': 'redis://kit-redis:6379/0',
         'CELERY_RESULT_BACKEND': 'redis://kit-redis:6379/1', 'CACHE_URL': 'redis://kit-redis:6379/2',
         'STRIPE_SECRET_KEY': 'sk_test_kit_simulated', 'STRIPE_PUBLISHABLE_KEY': 'pk_test_kit_simulated',
         'ANTHROPIC_API_KEY': '', 'FILED_API_KEY': '', 'ALLOW_EPHEMERAL_MEDIA': 'True', 'RUN_MIGRATIONS': '0'}
    return sum((['-e', f'{k}={v}'] for k, v in e.items()), [])


CA_MOUNT = ['-v', f'{CERTS}/ca.pem:/run/rds-ca.pem:ro']
PROBES = ['-v', f'{HERE}:/compat:ro']


def manage_owner(image, *args):
    return run(['docker', 'run', '--rm', '--network', NET, *env_args('postgres', OWNER_PW), *CA_MOUNT,
                '--entrypoint', 'python', image, 'manage.py', *args], timeout=900)


def probe(container, script, *args):
    code, out, err = run(['docker', 'exec', '-w', '/app', container, 'python', f'/compat/probes/{script}', *args], timeout=180)
    lines = [ln[7:] for ln in out.splitlines() if ln.startswith('COMPAT ')]
    if not lines:
        log(f'probe {script} failed: {err.strip()[-400:]}')
    return json.loads(lines[-1]) if lines else {}


def recorded():
    rows = psql(f"select name from django_migrations where app='zelda_api' and name >= '0047' order by name")
    return [r for r in rows.splitlines() if r]


def stated_default():
    return psql("select coalesce(column_default, '<none>') from information_schema.columns "
                "where table_name='zelda_api_intelligenceinsight' and column_name='stated_source'") or '<absent>'


def no_leftovers():
    envs = sorted(p.name for p in KIT.glob('admin.*.env'))
    code, _, _ = run(['docker', 'container', 'inspect', 'zelda-admin-kit'])
    return not envs and code != 0, f'env files {envs}; kit container exists {code == 0}'


def kit(mode, answers=(), expect_exit=None, hold=None, timeout=300):
    """Run admin_db.sh like an operator. answers: list of (prompt regex, reply). hold(child): optional callback run
    once the transcript matches hold[0]; it may kill things. Returns (exit, transcript)."""
    logf = OUT / f'kit-{len(RESULTS):02d}-{mode}.log'
    child = pexpect.spawn('bash', ['admin_db.sh', mode, CAND_SHA], cwd=str(KIT), encoding='utf-8', timeout=timeout,
                          env={**os.environ, 'KIT_CA': f'{CERTS}/ca.pem', 'KIT_DOCKER': 'docker'})
    child.logfile_read = open(logf, 'w', encoding='utf-8')     # what the operator sees; typed passwords are not echoed
    try:
        for prompt, reply in answers:
            i = child.expect([prompt, pexpect.EOF])
            if i == 1:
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
OK = (r'Type PAUSED to confirm', 'PAUSED')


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

    code, _, err = manage_owner(OLD_WEB, 'migrate', '--noinput')
    expected = {tuple(r) for r in json.loads((HERE / 'fixtures' / 'prod_applied_migrations.json').read_text())}
    applied = {tuple(r.split(' ', 1)) for r in psql("select app || ' ' || name from django_migrations").splitlines() if r}
    check('S2', "production's 230 applied migrations exactly", code == 0 and applied == expected,
          f'{len(applied)} applied; missing {len(expected - applied)}; extra {len(applied - expected)}; {err[-200:] if code else ""}')
    psql(f"create role {APP} login password '{APP_PW}' nosuperuser nocreatedb nocreaterole")
    psql(f'grant connect on database {DB} to {APP}')
    psql(f'grant usage on schema public to {APP}')
    psql('revoke create on schema public from public')
    psql(f'grant select, insert, update, delete on all tables in schema public to {APP}')

    run(['docker', 'run', '-d', '--name', WORKER, '--network', NET, *env_args(APP, APP_PW), *CA_MOUNT, *PROBES, OLD_WORKER,
         'celery', '-A', 'config', 'worker', '--loglevel=info', '--concurrency=2', f'--hostname={NODE}'])
    run(['docker', 'run', '-d', '--name', WEB, '--network', NET, *env_args(APP, APP_PW), *CA_MOUNT, *PROBES, OLD_WEB])
    ok = False
    for _ in range(40):
        code, out, _ = run(['docker', 'exec', WORKER, 'celery', '-A', 'config', 'inspect', 'ping', '--timeout', '5'], timeout=60)
        if code == 0 and NODE in out:
            ok = True
            break
        time.sleep(4)
    tls = [probe(c, 'tls.py') for c in (WEB, WORKER)]
    ins = probe(WEB, 'insight_insert.py', 'baseline')
    check('S3', 'production-named web a452ed4 and worker ced4a43 up; both connect as the app role over TLS; old insert OK',
          ok and all(t.get('db_user') == APP and t.get('ssl') is True for t in tls) and ins.get('ok') is True,
          f'worker ping {ok}; {tls}; baseline insert ok {ins.get("ok")}')


def blocker_on_readiness(seconds):
    """Another session creates the readiness table's name in an open transaction, so the kit's 0049 waits on it:
    the kit is then stopped after 0047 and 0048 ran inside its transaction."""
    return subprocess.Popen(['docker', 'exec', '-i', PGHOST, 'psql', '-U', 'postgres', '-d', DB, '-q'],
                            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, text=True), \
        f"begin; create table zelda_api_icmemoworkerreadiness (blocker int); select pg_sleep({seconds}); rollback;\n"


def kit_backends():
    return psql("select count(*) from pg_stat_activity where usename='postgres' and application_name <> 'psql' "
                "and backend_type='client backend' and pid <> pg_backend_pid()")


def walk():
    spec = importlib.util.spec_from_file_location('admin_migrate', KIT / 'admin_migrate.py')
    am = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(am)
    f0 = dict(uncovered_column=False, stated_source=False, readiness_table=False, stated_default=None)
    f2 = dict(uncovered_column=True, stated_source=True, readiness_table=False, stated_default=None)
    f4 = dict(uncovered_column=True, stated_source=True, readiness_table=True, stated_default="''::character varying")
    plan = lambda ns: [('zelda_api', n) for n in ns]  # noqa: E731
    cases = [am.classify(plan(NAMES), [], f0) == ('migrate', NAMES, False),
             am.classify(plan(NAMES[2:]), NAMES[:2], f2) == ('migrate', NAMES[2:], True),
             am.classify([], NAMES, f4) == ('grant-only', [], False)]
    for bad in ((plan(NAMES[1:]), [NAMES[0]], f0), (plan(NAMES[2:]), NAMES[:2], {**f2, 'stated_source': False}),
                (plan(NAMES) + [('billing', 'x')], [], f0), ([], NAMES, {**f4, 'stated_default': None}),
                (plan([NAMES[0], NAMES[2], NAMES[3]]), [NAMES[1]], f0)):
        try:
            am.classify(*bad)
            cases.append(False)
        except am.Stop:
            cases.append(True)
    check('U1', 'classify: 3 valid states accepted, 5 inconsistent states refused', all(cases), str(cases))

    setup()

    code, text = kit('preflight', [PW])
    check('K1', 'preflight on production state: PASS, plan 0047-0050, not drained noted, nothing changed',
          code == 0 and 'PREFLIGHT PASS' in text and 'NOT DRAINED' in text and 'not drained yet' in text
          and recorded() == [] and 'sslmode=verify-full' in text, f'exit {code}; recorded {recorded()}')

    code, text = kit('apply', [PW, OK])
    check('K2', 'apply refuses while the old worker consumes (no password asked, nothing changed)',
          code == 1 and 'STOP: apply needs every worker drained' in text and 'Password for' not in text
          and recorded() == [], f'exit {code}; recorded {recorded()}')

    run(['docker', 'exec', WORKER, 'celery', '-A', 'config', 'control', 'cancel_consumer', 'celery', '-d', NODE])
    code, out, _ = run(['python3', str(KIT / 'drain_check.py'), WEB, 'docker'])
    check('K3', 'after cancel_consumer the drain check reports DRAINED', code == 0 and 'DRAINED' in out, out.strip())

    code, text = kit('apply', [PW, (r'Type PAUSED to confirm', 'no')])
    ok, d = no_leftovers()
    check('K4', 'apply refuses without the typed PAUSED confirmation; nothing changed; no settings file left',
          code == 1 and 'STOP: not confirmed' in text and recorded() == [] and ok, f'exit {code}; {d}')

    # Interruption 1: the operator's session dies after 0047 and 0048 ran inside the kit's transaction
    blk, sql = blocker_on_readiness(90)
    blk.stdin.write(sql); blk.stdin.flush()
    time.sleep(2)
    seen = {}

    def kill(child):
        time.sleep(2)
        seen['waiting'] = psql("select count(*) from pg_stat_activity where usename='postgres' and wait_event_type='Lock'")
        seen['recorded_inside'] = recorded()
        run(['docker', 'kill', 'zelda-admin-kit'])
        t = time.time()
        while time.time() - t < 30 and psql("select count(*) from pg_stat_activity where usename='postgres' "
                                             "and wait_event_type='Lock'") != '0':
            time.sleep(1)
        seen['gone_after_s'] = round(time.time() - t, 1)
    code, text = kit('apply', [PW, OK], hold=(r'applying zelda_api\.0049', kill))
    blk.terminate()
    run(['docker', 'exec', PGHOST, 'psql', '-U', 'postgres', '-d', DB, '-c',
         "select pg_terminate_backend(pid) from pg_stat_activity where query like '%pg_sleep%' and pid <> pg_backend_pid()"])
    time.sleep(2)
    ins = probe(WEB, 'insight_insert.py', 'after-kill')
    ok, d = no_leftovers()
    check('K5', 'interrupted after 0048 inside the transaction (container killed): everything rolled back, old inserts OK',
          "0048_insight_stated_source... OK" in text.replace('\r', '') and seen.get('waiting') == '1'
          and seen.get('recorded_inside') == [] and code != 0 and recorded() == [] and stated_default() == '<absent>'
          and ins.get('ok') is True and ok and seen.get('gone_after_s', 99) < 30,
          f'exit {code}; kit waited on lock {seen.get("waiting")}; visible outside while open {seen.get("recorded_inside")}; '
          f'server dropped it in {seen.get("gone_after_s")} s; after: recorded {recorded()}, stated_source '
          f'{stated_default()}; old insert ok {ins.get("ok")}; {d}')

    # Interruption 2: lock timeout (something holds a conflicting lock too long)
    blk, sql = blocker_on_readiness(60)
    blk.stdin.write(sql); blk.stdin.flush()
    time.sleep(2)
    code, text = kit('apply', [PW, OK])
    blk.terminate()
    run(['docker', 'exec', PGHOST, 'psql', '-U', 'postgres', '-d', DB, '-c',
         "select pg_terminate_backend(pid) from pg_stat_activity where query like '%pg_sleep%' and pid <> pg_backend_pid()"])
    check('K6', 'lock timeout during apply: STOP, transaction rolled back, nothing recorded',
          code == 1 and 'lock timeout' in text.lower() and 'rolled back' in text and recorded() == []
          and stated_default() == '<absent>', f'exit {code}; recorded {recorded()}')

    # Interruption 3: a manual or per-migration run stopped after 0048 (outside this kit)
    code, _, err = manage_owner(CAND, 'migrate', 'zelda_api', '0048', '--noinput')
    hz = probe(WEB, 'insight_insert.py', 'hazard')
    check('K7', 'state left by a run stopped after 0048: old-code insert fails (the hazard)',
          code == 0 and recorded() == NAMES[:2] and stated_default() == '<none>' and hz.get('ok') is False
          and 'stated_source' in (hz.get('message') or ''), f'recorded {recorded()}; default {stated_default()}; '
          f'insert {hz.get("error")} {hz.get("message")}')
    code, text = kit('preflight', [PW])
    check('K8', 'preflight detects it: INTERRUPTED STATE, plan 0049 + 0050',
          code == 0 and 'INTERRUPTED STATE' in text and 'apply will run 0049_ic_memo_worker_readiness, '
          '0050_insight_stated_source_db_default' in text, f'exit {code}')
    count_before = psql('select count(*) from zelda_api_intelligenceinsight')
    code, text = kit('apply', [PW, OK])
    ins = probe(WEB, 'insight_insert.py', 'after-apply')
    ok, d = no_leftovers()
    check('K9', 'apply resumes from it: 0049 + 0050 + grant in one transaction, report PASS, still drained',
          code == 0 and 'RESULT PASS' in text and 'APPLY PASS' in text and recorded() == NAMES
          and stated_default().startswith("''") and ok, f'exit {code}; recorded {recorded()}; default {stated_default()}; {d}')
    check('K10', 'old-code insert from the old web succeeds after apply, stated_source empty; no insight written during apply',
          ins.get('ok') is True and ins.get('stated_source') == '' and 'insights before: count=' + count_before in text
          and 'insights after: count=' + count_before in text, f'{ins}; count before {count_before}')

    code, text = kit('verify')
    check('K11', 'verify as the app role: PASS, heartbeat insert/update/mark_stopped through the worker code, '
          'no row left, RESUME printed',
          code == 0 and f'heartbeat as {APP}' in text and 'heartbeat rows left behind: 0' in text and 'RESULT PASS' in text
          and 'RESUME:' in text and psql('select count(*) from zelda_api_icmemoworkerreadiness') == '0', f'exit {code}')

    # Negative control: without the grant the verify gate fails
    psql(f'revoke insert on zelda_api_icmemoworkerreadiness from {APP}')
    code, text = kit('verify')
    check('K12', 'negative control: INSERT revoked -> verify FAIL (heartbeat write fails), no RESUME',
          code == 1 and 'heartbeat write FAILED' in text and 'RESULT FAIL' in text and 'RESUME' not in text, f'exit {code}')
    code, text = kit('apply', [PW, OK])
    check('K13', 'apply re-run is grant-only and restores the grant', code == 0 and 'applying' not in text
          and 'RESULT PASS' in text, f'exit {code}')

    # Negative control: a worker that starts consuming before verify blocks RESUME
    run(['docker', 'exec', WORKER, 'celery', '-A', 'config', 'control', 'add_consumer', 'celery', '-d', NODE])
    time.sleep(2)
    code, text = kit('verify')
    check('K14', 'negative control: worker consuming again before verify -> FAIL, no RESUME',
          code == 1 and 'did not stay drained' in text and 'RESUME' not in text, f'exit {code}')
    run(['docker', 'exec', WORKER, 'celery', '-A', 'config', 'control', 'cancel_consumer', 'celery', '-d', NODE])
    time.sleep(2)
    code, text = kit('verify')
    check('K15', 'drained again -> verify PASS and RESUME', code == 0 and 'RESUME:' in text, f'exit {code}')

    # After RESUME: the candidate worker writes its own heartbeat as the app role
    run(['docker', 'rm', '-f', WORKER])
    run(['docker', 'run', '-d', '--name', WORKER, '--network', NET, *env_args(APP, APP_PW), *CA_MOUNT, *PROBES, CAND,
         'celery', '-A', 'config', 'worker', '--loglevel=info', '--concurrency=2', f'--hostname={NODE}'])
    row = ''
    for _ in range(30):
        row = psql("select release_sha || ' ' || consumes_ic_memo_queue || ' ' || renderer_enabled || ' ' || "
                   "round(extract(epoch from now() - recorded_at)) from zelda_api_icmemoworkerreadiness "
                   f"where hostname='{NODE}'")
        if row:
            break
        time.sleep(4)
    check('K16', 'candidate worker started after RESUME writes its heartbeat row as the app role',
          row.startswith(CAND_SHA + ' false false'), row)


def finish():
    for c in (WEB, WORKER):
        code, out, err = run(['docker', 'logs', c])
        (OUT / f'{c}.log').write_text(out + err, encoding='utf-8')
    fails = [r for r in RESULTS if r['status'] != 'PASS']
    (OUT / 'kit_results.json').write_text(json.dumps(RESULTS, indent=1), encoding='utf-8')
    lines = ['# Admin kit rehearsal (zelda 0047-0050 + readiness grant)', '',
             f'Release image `{CAND_SHA}`; {PG_IMAGE} with TLS verify-full.', '',
             f'**{len(RESULTS) - len(fails)} of {len(RESULTS)} PASS.**', '', '| Check | Status | Detail |', '|---|---|---|']
    lines += [f"| {r['id']} {r['name']} | {r['status']} | {r['detail'][:300].replace('|', '/')} |" for r in RESULTS]
    (OUT / 'kit_summary.md').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    if os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8') as fh:
            fh.write('\n'.join(lines) + '\n')
    log(f'done: {len(fails)} failed of {len(RESULTS)}')
    shutil.rmtree(CERTS, ignore_errors=True)
    sys.exit(1 if fails else 0)


if __name__ == '__main__':
    try:
        walk()
    except Exception as exc:  # noqa: BLE001
        check('Z', 'the kit walk raised', False, f'{type(exc).__name__}: {exc}')
    finish()
