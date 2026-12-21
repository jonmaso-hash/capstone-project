#!/usr/bin/env python3
"""REHEARSAL ONLY (runs on a GitHub runner; stdlib only): IC Memo schema compatibility, from production's starting
migration state, in disposable PostgreSQL 18 + Redis.

Roles as in production: the owner `postgres` runs migrations and owns every table; the app role
`interlink_prod_app` (what web and worker connect as) has USAGE on public, no CREATE, and table DML only.

  A  images: candidate (fix branch), old web a452ed4, old worker ced4a43
  B  starting state: production's 230 applied migrations exactly, owner/app split
  C  old stack (web a452ed4 + worker ced4a43): health, queue processing, old-code insight insert, Coming Soon
  D  candidate 0048 alone (owner): old-code insight inserts fail (the hazard)
  E  candidate 0050 (owner): the same inserts succeed
  F  readiness table grant: the app role cannot write before it, can after
  G  upgrade worker then web to the candidate, IC Memo flags off
  H  roll back to web a452ed4 + worker ced4a43, schema kept at 0050

No live credential: every password and key is a dummy value for this throwaway database."""
import json
import os
import secrets
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
CAND, OLD_WEB, OLD_WORKER = os.environ['CANDIDATE_IMAGE'], os.environ['OLD_WEB_IMAGE'], os.environ['OLD_WORKER_IMAGE']
CAND_SHA = os.environ['CANDIDATE_SHA']
OLD_WEB_SHA, OLD_WORKER_SHA = os.environ['OLD_WEB_SHA'], os.environ['OLD_WORKER_SHA']
PG_IMAGE = os.environ.get('PG_IMAGE', 'pgvector/pgvector:pg18')
OUT = Path(os.environ.get('REHEARSAL_OUT', 'compat-out')).resolve()
LOGS = OUT / 'logs'
NET, PORT, MOUNT, DB = 'sc', 8000, '/compat', 'interlink'
APP = 'interlink_prod_app'
OWNER_URL = f'postgres://postgres:owner-rehearsal-dummy@sc-pg:5432/{DB}'
APP_URL = f'postgres://{APP}:app-rehearsal-dummy@sc-pg:5432/{DB}'
SECRET_KEY = 'rehearsal-' + secrets.token_hex(24)
WORKER_CMD = ['celery', '-A', 'config', 'worker', '--loglevel=info', '--concurrency=2', '--hostname=production@ec2']
WORKER = 'production@ec2'
T0 = time.time()
RESULTS = []


def log(*parts):
    print(f'[{time.time() - T0:7.1f}s]', *parts, flush=True)


def check(cid, name, ok, detail=''):
    status = 'PASS' if ok is True else ('INFO' if ok is None else 'FAIL')
    RESULTS.append(dict(id=cid, name=name, status=status, detail=detail))
    log(f'{status:4} {cid} {name}' + (f' -- {detail}' if detail else ''))
    return ok


def run(args, timeout=600):
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout, r.stderr
    except subprocess.TimeoutExpired:
        return 124, '', 'timeout'


def wait_until(fn, timeout, interval=2.0):
    deadline, value = time.time() + timeout, None
    while time.time() < deadline:
        value = fn()
        if value:
            return value
        time.sleep(interval)
    return value


def env(url):
    e = {'DEBUG': 'False', 'SECRET_KEY': SECRET_KEY, 'ALLOWED_HOSTS': 'localhost,127.0.0.1,sc-web',
         'SITE_URL': f'https://localhost:{PORT}', 'DATABASE_URL': url,
         'CELERY_BROKER_URL': 'redis://sc-redis:6379/0', 'CELERY_RESULT_BACKEND': 'redis://sc-redis:6379/1',
         'CACHE_URL': 'redis://sc-redis:6379/2', 'STRIPE_SECRET_KEY': 'sk_test_rehearsal_simulated',
         'STRIPE_PUBLISHABLE_KEY': 'pk_test_rehearsal_simulated', 'STRIPE_WEBHOOK_SECRET': 'whsec_rehearsal_dummy',
         'ANTHROPIC_API_KEY': '', 'FILED_API_KEY': '', 'ALLOW_EPHEMERAL_MEDIA': 'True', 'RUN_MIGRATIONS': '0'}
    out = []
    for k, v in e.items():
        out += ['-e', f'{k}={v}']
    return out


def psql(sql):
    code, out, err = run(['docker', 'exec', 'sc-pg', 'psql', '-U', 'postgres', '-d', DB, '-v', 'ON_ERROR_STOP=1', '-At',
                          '-c', sql])
    if code != 0:
        log(f'psql failed: {err.strip()[-400:]}')
    return code, out.strip()


def manage(image, url, *args, timeout=900):
    """One-off manage.py command in a throwaway container of `image`, connected as `url`'s role."""
    code, out, err = run(['docker', 'run', '--rm', '--network', NET, *env(url), '--entrypoint', 'python', image,
                          'manage.py', *args], timeout=timeout)
    if code != 0:
        log(f'manage {" ".join(args)} on {image} exited {code}: {err.strip()[-800:]}')
    return code, out, err


def _parse(out):
    lines = [ln[len('COMPAT '):] for ln in out.splitlines() if ln.startswith('COMPAT ')]
    return json.loads(lines[-1]) if lines else None


def probe(container, script, *args):
    """A probe inside a running service container (its image's code, its role)."""
    code, out, err = run(['docker', 'exec', '-w', '/app', container, 'python', f'{MOUNT}/probes/{script}', *args],
                         timeout=180)
    res = _parse(out)
    if res is None:
        log(f'probe {script} in {container} failed ({code}): {err.strip()[-600:]}')
    return res if res is not None else {}


def probe_image(image, url, script, *args):
    """A probe in a throwaway container of `image` connected as `url`'s role."""
    code, out, err = run(['docker', 'run', '--rm', '--network', NET, *env(url), '-v', f'{HERE}:{MOUNT}:ro', '-w', '/app',
                          '--entrypoint', 'python', image, f'{MOUNT}/probes/{script}', *args], timeout=300)
    res = _parse(out)
    if res is None:
        log(f'probe {script} on {image} failed ({code}): {err.strip()[-600:]}')
    return res if res is not None else {}


def save_logs(name, phase):
    code, out, err = run(['docker', 'logs', name])
    LOGS.mkdir(parents=True, exist_ok=True)
    (LOGS / f'{name}-{phase}.log').write_text(out + err, encoding='utf-8')
    return out + err


def stop(name, phase):
    save_logs(name, phase)
    run(['docker', 'rm', '-f', name])


def health():
    req = urllib.request.Request(f'http://127.0.0.1:{PORT}/api/v1/zelda/health/',
                                 headers={'Host': 'localhost', 'X-Forwarded-Proto': 'https'})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status
    except Exception:  # noqa: BLE001
        return None


def start_web(image):
    run(['docker', 'rm', '-f', 'sc-web'])
    code, _, err = run(['docker', 'run', '-d', '--name', 'sc-web', '--network', NET, '-p', f'127.0.0.1:{PORT}:8000',
                        '-v', f'{HERE}:{MOUNT}:ro', *env(APP_URL), image])
    if code != 0:
        log('web did not start:', err[-400:])
        return None
    return wait_until(lambda: health() == 200, 300, 3) and 200


def ping():
    code, out, _ = run(['docker', 'exec', 'sc-worker', 'celery', '-A', 'config', 'inspect', 'ping', '--timeout', '10'],
                       timeout=60)
    return code == 0 and WORKER in out and 'pong' in out


def start_worker(image):
    run(['docker', 'rm', '-f', 'sc-worker'])
    code, _, err = run(['docker', 'run', '-d', '--name', 'sc-worker', '--network', NET, '-v', f'{HERE}:{MOUNT}:ro',
                        *env(APP_URL), image, *WORKER_CMD])
    if code != 0:
        log('worker did not start:', err[-400:])
        return False
    return bool(wait_until(ping, 240, 4))


def active_queues():
    code, out, _ = run(['docker', 'exec', 'sc-worker', 'celery', '-A', 'config', 'inspect', 'active_queues',
                        '--timeout', '10', '--json'], timeout=60)
    try:
        data = json.loads(out.strip().splitlines()[-1])
        return sorted(q['name'] for q in data.get(WORKER, []))
    except Exception:  # noqa: BLE001
        return None


def insert_ok(res):
    return res.get('ok') is True and res.get('db_user') == APP


def insert_detail(res):
    if res.get('ok'):
        return f"ok as {res.get('db_user')}; stated_source={res.get('stated_source')!r}; model knows the column: {res.get('knows_stated_source')}"
    return f"{res.get('error')} ({res.get('cause')}) as {res.get('db_user')}: {res.get('message')}"


def finish(code_hint=None):
    for name in ('sc-web', 'sc-worker'):
        save_logs(name, 'final')
    fails = [r for r in RESULTS if r['status'] == 'FAIL']
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / 'results.json').write_text(json.dumps(RESULTS, indent=1), encoding='utf-8')
    lines = ['# IC Memo schema compatibility rehearsal', '',
             f'Candidate `{CAND_SHA}`; old web `{OLD_WEB_SHA}`; old worker `{OLD_WORKER_SHA}`; {PG_IMAGE}.', '',
             f'**{len(RESULTS) - len(fails)} of {len(RESULTS)} recorded checks not failed; {len(fails)} failed.**', '',
             '| Check | Status | Detail |', '|---|---|---|']
    lines += [f"| {r['id']} {r['name']} | {r['status']} | {r['detail'][:300].replace('|', '/')} |" for r in RESULTS]
    summary = '\n'.join(lines) + '\n'
    (OUT / 'summary.md').write_text(summary, encoding='utf-8')
    if os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8') as fh:
            fh.write(summary)
    log(f'done: {len(fails)} failed of {len(RESULTS)}')
    sys.exit(1 if fails or code_hint else 0)


def walk():
    # A. Images
    for label, image, sha in (('candidate', CAND, CAND_SHA), ('old web', OLD_WEB, OLD_WEB_SHA),
                              ('old worker', OLD_WORKER, OLD_WORKER_SHA)):
        _, out, _ = run(['docker', 'image', 'inspect', image, '--format',
                         '{{.Id}} {{index .Config.Labels "org.opencontainers.image.revision"}}'])
        image_id, _, revision = out.strip().partition(' ')
        check('A1', f'{label} image built from {sha[:7]}', revision == sha, f'{image} {image_id} label {revision}')
    _, out, _ = run(['docker', 'image', 'inspect', CAND, '--format', '{{range .Config.Env}}{{println .}}{{end}}'])
    baked = [ln for ln in out.splitlines() if ln.startswith(('RELEASE_SHA=', 'ZELDA_IC_MEMO'))]
    check('A2', 'candidate image bakes its RELEASE_SHA and no IC Memo flag', baked == [f'RELEASE_SHA={CAND_SHA}'], str(baked))

    # Infrastructure
    run(['docker', 'network', 'create', NET])
    run(['docker', 'run', '-d', '--name', 'sc-pg', '--network', NET, '-e', 'POSTGRES_PASSWORD=owner-rehearsal-dummy',
         '-e', f'POSTGRES_DB={DB}', PG_IMAGE])
    run(['docker', 'run', '-d', '--name', 'sc-redis', '--network', NET, 'redis:7-alpine'])
    wait_until(lambda: run(['docker', 'exec', 'sc-pg', 'pg_isready', '-U', 'postgres', '-d', DB])[0] == 0, 90, 2)
    time.sleep(3)
    _, version = psql('show server_version')
    check('A3', 'disposable PostgreSQL 18', version.startswith('18'), version)

    # B. Production's starting state: the old web image migrates as the owner, which gives the release before 0047
    code, _, _ = manage(OLD_WEB, OWNER_URL, 'migrate', '--noinput')
    expected = {tuple(r) for r in json.loads((HERE / 'fixtures' / 'prod_applied_migrations.json').read_text())}
    _, rows = psql("select app || ' ' || name from django_migrations")
    applied = {tuple(r.split(' ', 1)) for r in rows.splitlines() if r}
    check('B1', "applied migrations equal production's 230 rows exactly (read 2026-12-21)", code == 0 and applied == expected,
          f'{len(applied)} applied; missing {sorted(expected - applied)[:5]}; extra {sorted(applied - expected)[:5]}')
    psql(f"create role {APP} login password 'app-rehearsal-dummy' nosuperuser nocreatedb nocreaterole")
    psql(f'grant connect on database {DB} to {APP}')
    psql(f'grant usage on schema public to {APP}')
    psql('revoke create on schema public from public')
    psql(f'grant select, insert, update, delete on all tables in schema public to {APP}')
    s = probe_image(OLD_WEB, APP_URL, 'schema.py')
    check('B2', 'owner/app split as in production: app role not superuser, no CREATE on public, every table owned by postgres',
          s.get('db_user') == APP and s.get('app_role') == [False, False, False] and s.get('app_create_on_public') is False
          and [o for o, _ in s.get('table_owners', [])] == ['postgres'] and s.get('zelda_from_0045') == []
          and s.get('stated_source', {}).get('exists') is False,
          f"role {s.get('app_role')}, CREATE {s.get('app_create_on_public')}, owners {s.get('table_owners')}, "
          f"zelda >= 0045 applied {s.get('zelda_from_0045')}, stated_source exists {s.get('stated_source', {}).get('exists')}")

    # C. The old stack, as production runs it today
    worker_up = start_worker(OLD_WORKER)
    web_up = start_web(OLD_WEB)
    check('C1', 'old worker ced4a43 answers and old web a452ed4 is healthy (app role)', worker_up and web_up == 200,
          f'worker ping {worker_up}, health {web_up}')
    rt = probe('sc-web', 'roundtrip.py')
    check('C2', 'queue processing on the old worker (celery.accumulate round trip)', rt.get('ok') is True, json.dumps(rt))
    for cid, container, who in (('C3', 'sc-worker', 'old worker image'), ('C4', 'sc-web', 'old web image')):
        res = probe(container, 'insight_insert.py', f'baseline-{container}')
        check(cid, f'{who}: old-code insight insert before any new migration', insert_ok(res), insert_detail(res))
    g = probe('sc-web', 'gate.py')
    check('C5', 'old web: IC Memo Coming Soon', g.get('ic_memo_coming_soon') is True, json.dumps(g)[:300])

    # D. 0048 alone (the candidate's migrate as the owner, stopping at 0048): the hazard
    code, _, _ = manage(CAND, OWNER_URL, 'migrate', 'zelda_api', '0048', '--noinput')
    s = probe_image(CAND, APP_URL, 'schema.py')
    check('D1', 'after 0048 alone: stated_source NOT NULL with no database default',
          code == 0 and s.get('stated_source') == {'exists': True, 'nullable': 'NO', 'default': None}
          and s.get('zelda_from_0045') == ['0047_document_extraction_coverage', '0048_insight_stated_source'],
          f"{s.get('stated_source')}; zelda applied {s.get('zelda_from_0045')}")
    for cid, container, who in (('D2', 'sc-worker', 'old worker image'), ('D3', 'sc-web', 'old web image')):
        res = probe(container, 'insight_insert.py', f'after0048-{container}')
        check(cid, f'{who}: old-code insight insert FAILS with 0048 alone (reproduces the hazard)',
              res.get('ok') is False and res.get('error') == 'IntegrityError' and 'stated_source' in (res.get('message') or ''),
              insert_detail(res))

    # E. The fix: migrate on to 0050 (0049 + 0050)
    code, _, _ = manage(CAND, OWNER_URL, 'migrate', 'zelda_api', '0050', '--noinput')
    s = probe_image(CAND, APP_URL, 'schema.py')
    check('E1', "after 0050: stated_source has DEFAULT '' in the database; 0049 and 0050 recorded",
          code == 0 and s.get('stated_source', {}).get('nullable') == 'NO'
          and str(s.get('stated_source', {}).get('default') or '').startswith("''")
          and s.get('zelda_from_0045', [])[-2:] == ['0049_ic_memo_worker_readiness', '0050_insight_stated_source_db_default'],
          f"{s.get('stated_source')}; zelda applied {s.get('zelda_from_0045')}")
    for cid, container, who in (('E2', 'sc-worker', 'old worker image'), ('E3', 'sc-web', 'old web image')):
        res = probe(container, 'insight_insert.py', f'after0050-{container}')
        check(cid, f'{who}: old-code insight insert succeeds with the fix, stated_source empty',
              insert_ok(res) and res.get('stated_source') == '' and res.get('knows_stated_source') is False,
              insert_detail(res))

    # F. The readiness table: created by the owner, so the app role needs an explicit grant
    s = probe_image(CAND, APP_URL, 'schema.py')
    w = probe_image(CAND, APP_URL, 'readiness_write.py')
    check('F1', 'before the grant: the app role has no privilege on the readiness table and cannot write a heartbeat row',
          s.get('readiness_owner') == 'postgres' and not any((s.get('app_readiness_privileges') or {}).values())
          and w.get('ok') is False and 'permission denied' in (w.get('message') or ''),
          f"owner {s.get('readiness_owner')}, privileges {s.get('app_readiness_privileges')}; write: {w}")
    psql(f'grant select, insert, update, delete on zelda_api_icmemoworkerreadiness to {APP}')
    s = probe_image(CAND, APP_URL, 'schema.py')
    w = probe_image(CAND, APP_URL, 'readiness_write.py')
    check('F2', 'after the grant: SELECT/INSERT/UPDATE/DELETE, a heartbeat row write succeeds as the app role (rolled back), '
          'CREATE on public still refused',
          all((s.get('app_readiness_privileges') or {}).values()) and w.get('ok') is True
          and s.get('app_create_on_public') is False,
          f"privileges {s.get('app_readiness_privileges')}; write {w}; CREATE on public {s.get('app_create_on_public')}")
    code, out, err = manage(CAND, APP_URL, 'migrate', '--check')
    check('F3', 'candidate sees no unapplied migration (migrate --check as the app role)', code == 0,
          (out + err).strip()[-200:])

    # G. Upgrade: worker first, then web; IC Memo flags unset (default off)
    stop('sc-worker', 'old-before-upgrade')
    worker_up = start_worker(CAND)
    g = wait_until(lambda: (lambda x: x if any(r['hostname'] == WORKER for r in x.get('rows', [])) else None)(
        probe_image(CAND, APP_URL, 'gate.py')), 90, 3) or {}
    row = next((r for r in g.get('rows', []) if r['hostname'] == WORKER), {})
    check('G1', 'candidate worker up; its heartbeat row (written as the app role) names the candidate release, renderer off, '
          'not consuming ic_memo',
          worker_up and row.get('release') == CAND_SHA and row.get('renderer') is False
          and row.get('consumes_ic_memo') is False and not row.get('stopped'), f'ping {worker_up}; row {row}')
    q = active_queues()
    check('G1b', 'candidate worker consumes only celery (production command, no -Q)', q == ['celery'], str(q))
    stop('sc-web', 'old-before-upgrade')
    web_up = start_web(CAND)
    g = probe('sc-web', 'gate.py')
    check('G2', 'candidate web healthy; web and worker report the same release', web_up == 200
          and g.get('RELEASE_SHA') == CAND_SHA == row.get('release'),
          f"health {web_up}; web {str(g.get('RELEASE_SHA'))[:12]}, worker {str(row.get('release'))[:12]}")
    check('G3', 'IC Memo stays Coming Soon with the flags off (gate closed by the flag)',
          g.get('ic_memo_coming_soon') is True and g.get('ZELDA_IC_MEMO_ENABLED') is False
          and g.get('ZELDA_IC_MEMO_EVIDENCE_RENDERER') is False and g.get('gate_reason') == 'ZELDA_IC_MEMO_ENABLED is off',
          f"coming_soon {g.get('ic_memo_coming_soon')}, flags {g.get('ZELDA_IC_MEMO_ENABLED')}/"
          f"{g.get('ZELDA_IC_MEMO_EVIDENCE_RENDERER')}, reason {g.get('gate_reason')}")
    rt = probe('sc-web', 'roundtrip.py')
    check('G4', 'queue processing on the candidate worker', rt.get('ok') is True, json.dumps(rt))
    res = probe('sc-worker', 'insight_insert.py', 'upgraded-candidate')
    check('G5', 'candidate-code insight insert as the app role', insert_ok(res) and res.get('stated_source') == '',
          insert_detail(res))
    time.sleep(45)   # two more heartbeats
    wlog = save_logs('sc-worker', 'candidate')
    bad = [ln for ln in wlog.splitlines() if 'heartbeat failed' in ln or 'starting row failed' in ln
           or 'permission denied' in ln.lower()]
    g = probe_image(CAND, APP_URL, 'gate.py')
    row = next((r for r in g.get('rows', []) if r['hostname'] == WORKER), {})
    check('G6', 'heartbeats keep landing (row under 60 s old, no heartbeat error in the worker log)',
          not bad and row.get('age_s') is not None and row['age_s'] < 60, f'row age {row.get("age_s")} s; errors {bad[:2]}')

    # H. Roll back to the running production images, keeping the upgraded schema
    stop('sc-web', 'candidate')
    stop('sc-worker', 'candidate')
    worker_up = start_worker(OLD_WORKER)
    web_up = start_web(OLD_WEB)
    check('H1', 'rollback: old worker ced4a43 answers and old web a452ed4 is healthy on the 0050 schema',
          worker_up and web_up == 200, f'worker ping {worker_up}, health {web_up}')
    rt = probe('sc-web', 'roundtrip.py')
    check('H2', 'rollback: queue processing on the old worker', rt.get('ok') is True, json.dumps(rt))
    for cid, container, who in (('H3', 'sc-worker', 'old worker image'), ('H4', 'sc-web', 'old web image')):
        res = probe(container, 'insight_insert.py', f'rollback-{container}')
        check(cid, f'rollback: {who} old-code insight insert succeeds', insert_ok(res) and res.get('stated_source') == '',
              insert_detail(res))
    g = probe('sc-web', 'gate.py')
    check('H5', 'rollback: IC Memo Coming Soon on the old web', g.get('ic_memo_coming_soon') is True,
          f"coming_soon {g.get('ic_memo_coming_soon')}; {g.get('gate_reason')}")
    s = probe('sc-web', 'schema.py')
    check('H6', 'rollback kept the upgraded schema (0047-0050 recorded, the database default in place)',
          s.get('zelda_from_0045') == ['0047_document_extraction_coverage', '0048_insight_stated_source',
                                       '0049_ic_memo_worker_readiness', '0050_insight_stated_source_db_default']
          and str(s.get('stated_source', {}).get('default') or '').startswith("''"),
          f"zelda {s.get('zelda_from_0045')}; stated_source {s.get('stated_source')}")


if __name__ == '__main__':
    try:
        walk()
    except Exception as exc:  # noqa: BLE001
        check('Z', 'the walk raised', False, f'{type(exc).__name__}: {exc}')
    finish()
