"""
IC Memo release-image rehearsal driver (runs on a disposable GitHub Actions runner; stdlib only).

Starts the release image as a web container and Celery worker containers beside disposable PostgreSQL (pgvector) and
Redis, plus a simulated Stripe API, and walks: migrations, matching release SHAs, Coming Soon by default, the checkout
gate, worker startup / runtime-join / release-mismatch / broker-reconnect guards, intake, checkout, SIMULATED payments
(signed checkout.session.completed webhooks; no Stripe account, key or card), fulfillment from saved fixtures, a
forced memo-stage failure and its retry while purchases are paused, a payment confirmed after the pause, Library, the
report page, printing and grading, and the abrupt-stop expiry.

No live credential exists anywhere in this run: the Stripe key and webhook secret are dummies (the secret is random
per run), ANTHROPIC_API_KEY and FILED_API_KEY are empty, and the workers block every model client. Nothing secret is
printed. Results: $REHEARSAL_OUT/results.json and summary.md.

env: REHEARSAL_IMAGE (tag), RELEASE_SHA_FULL, TREE_EXPECTED, TREE_ACTUAL, REHEARSAL_OUT
"""
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
IMAGE = os.environ['REHEARSAL_IMAGE']
SHA = os.environ['RELEASE_SHA_FULL']
OUT = Path(os.environ.get('REHEARSAL_OUT', 'rehearsal-out')).resolve()
STATE, MEDIA, HF, LOGS, PDFS = OUT / 'state', OUT / 'media', OUT / 'hf', OUT / 'logs', OUT / 'pdf'
NET, PORT, PROXY_PORT = 'rh', 8000, 8099
MOUNT = '/rehearsal/ic_memo_release'
SECRET_KEY = 'rehearsal-' + secrets.token_hex(24)
WHSEC = 'whsec_rehearsal_' + secrets.token_hex(16)
DECKS = [  # company, deck file, grader key, role in the walk
    ('Pallet Ledger, Inc.', 'pallet_ledger.pdf', 'pallet', 'paid while open'),
    ('Brindle Bay Tutoring, Inc.', 'brindle_bay.pdf', 'brindle', 'paid while open'),
    ('Fernway Soil Sensors', 'fernway_sparse.pdf', 'fernway', 'paid while open; first memo stage forced to fail; retried while paused'),
    ('Harborline Dental, Inc.', 'harborline_dental.pdf', 'harborline', 'checkout opened while open; payment confirmed after the pause'),
]
FAIL_FIRST = 'Fernway Soil Sensors'
RESULTS = []
T0 = time.time()


def log(*parts):
    print(f'[{time.time() - T0:7.1f}s]', *parts, flush=True)


def check(cid, name, ok, detail=''):
    status = 'PASS' if ok is True else ('INFO' if ok is None else 'FAIL')
    RESULTS.append(dict(id=cid, name=name, status=status, detail=detail))
    log(f'{status:4} {cid} {name}' + (f' -- {detail}' if detail else ''))
    return ok


def run(args, timeout=600, input_text=None):
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=timeout, input=input_text)
        return r.returncode, r.stdout, r.stderr
    except subprocess.TimeoutExpired:
        return 124, '', 'timeout'


def env_args(env):
    out = []
    for k, v in env.items():
        out += ['-e', f'{k}={v}']
    return out


def base_env():
    return {
        'DEBUG': 'False', 'SECRET_KEY': SECRET_KEY, 'ALLOWED_HOSTS': 'localhost,127.0.0.1,rh-web',
        'SITE_URL': f'https://localhost:{PORT}',
        'DATABASE_URL': 'postgres://rh:rh@rh-postgres:5432/rh',
        'CELERY_BROKER_URL': 'redis://rh-redis:6379/0', 'CELERY_RESULT_BACKEND': 'redis://rh-redis:6379/1',
        'CACHE_URL': 'redis://rh-redis:6379/2',
        'STRIPE_SECRET_KEY': 'sk_test_rehearsal_simulated', 'STRIPE_PUBLISHABLE_KEY': 'pk_test_rehearsal_simulated',
        'STRIPE_WEBHOOK_SECRET': WHSEC, 'ANTHROPIC_API_KEY': '', 'FILED_API_KEY': '',
        'ALLOW_EPHEMERAL_MEDIA': 'True', 'HF_HOME': '/hf',
        'PYTHONPATH': f'{MOUNT}/site:/app', 'REHEARSAL_STATE_DIR': '/state',
        'REHEARSAL_STRIPE_API_BASE': 'http://rh-stripe:12111',
    }


def mounts():
    return ['-v', f'{HERE}:{MOUNT}:ro', '-v', f'{STATE}:/state', '-v', f'{MEDIA}:/app/media', '-v', f'{HF}:/hf']


def dexec(container, script, *args, timeout=120):
    code, out, err = run(['docker', 'exec', container, 'python', f'{MOUNT}/probes/{script}', *args], timeout=timeout)
    lines = [ln for ln in out.splitlines() if ln.strip().startswith(('{', '[', '"', 'null'))]
    if code != 0 or not lines:
        log(f'probe {script} failed ({code}): {err.strip()[-600:]}')
        return None
    return json.loads(lines[-1])


def gate():
    return dexec('rh-web', 'gate.py') or {}


def row(g, worker):
    return next((r for r in g.get('rows', []) if r['hostname'] == worker), None)


def queues():
    return dexec('rh-web', 'ctl.py', 'queues') or {}


def wait_until(fn, timeout, interval=3.0):
    deadline, value = time.time() + timeout, None
    while time.time() < deadline:
        value = fn()
        if value:
            return value
        time.sleep(interval)
    return value


# ---------------------------------------------------------------- containers

def start_infra():
    run(['docker', 'network', 'create', NET])
    run(['docker', 'run', '-d', '--name', 'rh-postgres', '--network', NET, '-e', 'POSTGRES_DB=rh',
         '-e', 'POSTGRES_USER=rh', '-e', 'POSTGRES_PASSWORD=rh', 'pgvector/pgvector:pg16'])
    run(['docker', 'run', '-d', '--name', 'rh-redis', '--network', NET, 'redis:7-alpine'])
    pg = wait_until(lambda: run(['docker', 'exec', 'rh-postgres', 'pg_isready', '-U', 'rh', '-d', 'rh'])[0] == 0, 120, 2)
    rd = wait_until(lambda: run(['docker', 'exec', 'rh-redis', 'redis-cli', 'ping'])[1].strip() == 'PONG', 60, 1)
    _, pgv, _ = run(['docker', 'exec', 'rh-postgres', 'postgres', '--version'])
    _, rdv, _ = run(['docker', 'exec', 'rh-redis', 'redis-server', '--version'])
    check('A4', 'disposable PostgreSQL (pgvector) and Redis are up', bool(pg and rd),
          f'{pgv.strip()}; {rdv.split(" sha=")[0].strip()}')
    code, out, _ = run(['docker', 'run', '--rm', '--network', 'none', '--entrypoint', 'python', *mounts(),
                        *env_args({**base_env(), 'DATABASE_URL': 'sqlite:////tmp/x.sqlite3'}), IMAGE,
                        f'{MOUNT}/probes/catalog.py'])
    catalog = json.loads(out.strip().splitlines()[-1]) if code == 0 else []
    run(['docker', 'run', '-d', '--name', 'rh-stripe', '--network', NET, '--entrypoint', 'python', *mounts(),
         '-e', 'FAKE_STRIPE_CATALOG=' + json.dumps(catalog), IMAGE, f'{MOUNT}/fake_stripe.py', '12111', '/state'])
    ok = wait_until(lambda: run(['docker', 'exec', 'rh-stripe', 'python', '-c',
                                 'import urllib.request;print(urllib.request.urlopen("http://127.0.0.1:12111/health").read().decode())'])[0] == 0, 60, 1)
    ic = next((c for c in catalog if c['key'] == 'ic_memo'), None)
    check('A5', 'simulated Stripe API is up with the app\'s own catalog (no Stripe account or key)', bool(ok and ic),
          f'IC Memo catalog entry: {ic["name"]!r} {ic["amount"]} USD cents' if ic else 'no ic_memo entry')


def start_web(flag, migrate=False):
    run(['docker', 'rm', '-f', 'rh-web'])
    env = base_env()
    env['WEB_CONCURRENCY'] = '2'
    if flag:
        env['ZELDA_IC_MEMO_ENABLED'] = 'True'
    if migrate:
        env['RUN_MIGRATIONS'] = '1'
    code, _, err = run(['docker', 'run', '-d', '--name', 'rh-web', '--network', NET, '-p', f'127.0.0.1:{PORT}:8000',
                        *mounts(), *env_args(env), IMAGE])
    if code != 0:
        log('web did not start:', err[-400:])
        return False

    def healthy():
        try:
            with urllib.request.urlopen(f'http://127.0.0.1:{PORT}/api/v1/zelda/health/', timeout=5) as r:
                return r.status == 200
        except Exception:  # noqa: BLE001
            return False
    up = wait_until(healthy, 300, 3)
    if not up:
        log('web health did not answer; last log lines:\n' + run(['docker', 'logs', '--tail', '40', 'rh-web'])[2][-3000:])
    return bool(up)


def start_worker(name, renderer, queues_arg, release=None, fault=False, replay=True):
    container = f'rh-w-{name}'
    run(['docker', 'rm', '-f', container])
    env = base_env()
    env['REHEARSAL_WORKER'] = f'{name}@rehearsal'
    if renderer:
        env['ZELDA_IC_MEMO_EVIDENCE_RENDERER'] = 'True'
    if release is not None:
        env['RELEASE_SHA'] = release
    if fault:
        env['REHEARSAL_FAULT_FILE'] = '/state/fault.on'
    if replay:
        env['REHEARSAL_REPLAY_DIR'] = f'{MOUNT}/fixtures/replay'
        env['REHEARSAL_FAIL_FIRST_COMPANY'] = FAIL_FIRST
    code, _, err = run(['docker', 'run', '-d', '--name', container, '--network', NET, *mounts(), *env_args(env), IMAGE,
                        'celery', '-A', 'config', 'worker', '--loglevel=info', '-n', f'{name}@rehearsal',
                        '-Q', queues_arg, '--concurrency=2'])
    if code != 0:
        log(f'worker {name} did not start:', err[-400:])
        return False
    worker = f'{name}@rehearsal'
    up = wait_until(lambda: worker in (dexec('rh-web', 'ctl.py', 'ping') or []), 240, 3)
    if up:
        wait_until(lambda: row(gate(), worker), 60, 2)
    else:
        log(f'{worker} did not answer ping:\n' + run(['docker', 'logs', '--tail', '40', container])[2][-3000:])
    return bool(up)


def worker_log(name):
    code, out, err = run(['docker', 'logs', f'rh-w-{name}'])
    return out + err


# ---------------------------------------------------------------- HTTP (as the production proxy would send it)

class Web:
    def __init__(self, session=None):
        self.session, self.csrf = session, secrets.token_hex(16)

    def request(self, method, path, body=None, content_type=None, extra=None, signed_in=True):
        headers = {'Host': f'localhost:{PORT}', 'X-Forwarded-Proto': 'https'}
        if signed_in and self.session:
            headers.update({'Cookie': f'sessionid={self.session}; csrftoken={self.csrf}', 'X-CSRFToken': self.csrf,
                            'Origin': f'https://localhost:{PORT}', 'Referer': f'https://localhost:{PORT}/billing/'})
        if content_type:
            headers['Content-Type'] = content_type
        headers.update(extra or {})
        req = urllib.request.Request(f'http://127.0.0.1:{PORT}{path}', data=body, headers=headers, method=method)
        opener = urllib.request.build_opener(NoRedirect)
        try:
            with opener.open(req, timeout=60) as r:
                return r.status, r.read().decode('utf-8', 'replace')
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode('utf-8', 'replace')

    def json(self, method, path, payload=None, **kw):
        status, text = self.request(method, path, json.dumps(payload).encode() if payload is not None else None,
                                    'application/json' if payload is not None else None, **kw)
        try:
            return status, json.loads(text)
        except ValueError:
            return status, {'_text': text[:300]}

    def intake(self, company, deck_path):
        boundary = uuid.uuid4().hex
        data = deck_path.read_bytes()
        body = (f'--{boundary}\r\nContent-Disposition: form-data; name="company"\r\n\r\n{company}\r\n'
                f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{deck_path.name}"\r\n'
                f'Content-Type: application/pdf\r\n\r\n').encode() + data + f'\r\n--{boundary}--\r\n'.encode()
        status, text = self.request('POST', '/billing/zelda/intake/', body, f'multipart/form-data; boundary={boundary}')
        try:
            return status, json.loads(text)
        except ValueError:
            return status, {'_text': text[:300]}

    def checkout(self, document_id):
        return self.json('POST', '/billing/zelda/checkout/', {'product': 'ic_memo', 'document_id': document_id})


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def webhook(order, signature_ok=True):
    """A SIMULATED Stripe payment: a checkout.session.completed event signed with this run's dummy webhook secret."""
    session = {'id': order['session'], 'object': 'checkout.session', 'mode': 'payment', 'status': 'complete',
               'payment_status': 'paid', 'currency': order['currency'], 'amount_total': order['amount'],
               'livemode': False, 'metadata': {'purpose': 'zelda_product', 'order_id': order['order'],
                                               'user_id': order['user_id']}}
    event = {'id': 'evt_rehearsal_' + uuid.uuid4().hex[:20], 'object': 'event', 'type': 'checkout.session.completed',
             'livemode': False, 'created': int(time.time()), 'data': {'object': session}}
    payload = json.dumps(event)
    t = int(time.time())
    secret = WHSEC if signature_ok else 'whsec_wrong_' + secrets.token_hex(8)
    sig = hmac.new(secret.encode(), f'{t}.{payload}'.encode(), hashlib.sha256).hexdigest()
    return Web().request('POST', '/billing/webhook/', payload.encode(), 'application/json',
                         extra={'Stripe-Signature': f't={t},v1={sig}'}, signed_in=False)[0]


def order_state(*ids):
    return dexec('rh-web', 'order.py', *ids, timeout=180) or {}


def wait_orders(ids, done=('ready', 'failed'), timeout=900):
    def finished():
        st = order_state(*ids)
        return st if st and all((st.get(i) or {}).get('status') in done for i in ids) else None
    return wait_until(finished, timeout, 10) or order_state(*ids)


def stripe_calls():
    path = STATE / 'stripe_calls.jsonl'
    rows = [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []
    return [r for r in rows if r['path'] != '/health']   # the harness's own readiness probe is not app traffic


# ---------------------------------------------------------------- the walk

def main():
    for d in (STATE, MEDIA, HF, LOGS, PDFS):
        d.mkdir(parents=True, exist_ok=True)
        os.chmod(d, 0o777)

    # A. The image
    code, out, _ = run(['docker', 'image', 'inspect', IMAGE])
    info = json.loads(out)[0]
    env = dict(e.split('=', 1) for e in info['Config']['Env'])
    labels = info['Config'].get('Labels') or {}
    check('A1', 'image RELEASE_SHA is the release commit', env.get('RELEASE_SHA') == SHA, env.get('RELEASE_SHA', ''))
    check('A2', 'image revision label is the release commit',
          labels.get('org.opencontainers.image.revision') == SHA, labels.get('org.opencontainers.image.revision', ''))
    check('A3', 'build context tree is the CI-tested integrated tree',
          os.environ.get('TREE_ACTUAL') == os.environ.get('TREE_EXPECTED'),
          f'{os.environ.get("TREE_ACTUAL")} (expected {os.environ.get("TREE_EXPECTED")})')
    check('A0', 'image', None, f'{IMAGE} id {info["Id"]} size {info["Size"] // (1 << 20)} MiB')
    start_infra()

    # B. Migrations (the entrypoint's RUN_MIGRATIONS=1 path, as production's web service)
    up = start_web(flag=False, migrate=True)
    check('B1', 'web (gunicorn, DEBUG=False) starts and migrates on a fresh PostgreSQL', up)
    if not up:
        return
    code, out, err = run(['docker', 'exec', 'rh-web', 'python', 'manage.py', 'showmigrations', '--plan'])
    applied, pending = out.count('[X]'), out.count('[ ]')
    check('B2', 'every migration applied', code == 0 and pending == 0 and applied > 0, f'{applied} applied, {pending} pending')
    code, out, err = run(['docker', 'exec', 'rh-web', 'python', 'manage.py', 'makemigrations', '--check', '--dry-run'])
    check('B3', 'no model change lacks a migration', code == 0, (out or err).strip()[-200:])
    code, out, _ = run(['docker', 'exec', 'rh-web', 'python', 'manage.py', 'showmigrations', 'zelda_api'])
    tail = [ln.strip() for ln in out.splitlines() if re.search(r'004[5-9]|005\d', ln)]
    check('B4', 'IC Memo migrations present and applied (incl. worker readiness table)',
          bool(tail) and all(ln.startswith('[X]') for ln in tail), '; '.join(tail))

    # C. Coming Soon by default
    g = gate()
    check('C1', 'flags at code defaults: IC Memo is Coming Soon', g.get('coming_soon') is True and g.get('web_flag') is False,
          f'web_flag={g.get("web_flag")} coming_soon={g.get("coming_soon")}')
    check('C2', 'web reports the image release', g.get('web_release') == SHA, g.get('web_release', ''))
    code, out, _ = run(['docker', 'exec', 'rh-web', 'python', MOUNT + '/probes/make_founder.py', '/state/session.local'])
    session = (STATE / 'session.local').read_text().strip() if (STATE / 'session.local').exists() else ''
    check('C3', 'test founder signed in (unusable password, session written to the run state, never printed)',
          bool(session), out.strip()[-200:])
    web = Web(session)
    docs = {}
    for company, deck, key, _ in DECKS:
        status, body = web.intake(company, HERE / 'fixtures' / 'decks' / deck)
        docs[key] = body.get('document_id')
        check('C4', f'intake {key}', status == 201 and bool(docs[key]), f'HTTP {status}')
    status, body = web.checkout(docs['pallet'])
    check('C5', 'checkout refused while Coming Soon (403), no Stripe call', status == 403 and body.get('coming_soon') is True
          and not stripe_calls(), f'HTTP {status} coming_soon={body.get("coming_soon")} stripe_calls={len(stripe_calls())}')

    # D. Gate with the web flag on (rehearsal environment only)
    start_web(flag=True)
    g = gate()
    status, body = web.checkout(docs['pallet'])
    check('D1', 'flag on but no worker: gate closed, checkout 403', not g.get('gate_open') and status == 403,
          f'HTTP {status}; reason: {g.get("reason")}')
    start_worker('ready', renderer=True, queues_arg='celery,ic_memo')
    g = wait_until(lambda: (lambda x: x if x.get('gate_open') else None)(gate()), 90, 3) or gate()
    r = row(g, 'ready@rehearsal') or {}
    check('D2', 'renderer-ready worker on -Q celery,ic_memo opens the gate', g.get('gate_open') is True,
          f'reason: {g.get("reason")}; row: renderer={r.get("renderer")} self_test={r.get("self_test")} consumes={r.get("consumes_ic_memo")}')
    check('D3', 'web and worker report the same release SHA (from the image)',
          g.get('web_release') == SHA and r.get('release') == SHA, f'web {g.get("web_release", "")[:12]} worker {r.get("release", "")[:12]}')

    # E. Startup guard
    start_worker('off', renderer=False, queues_arg='celery,ic_memo')
    q = queues()
    g = gate()
    r = row(g, 'off@rehearsal') or {}
    check('E1', 'renderer-off worker given -Q celery,ic_memo consumes only celery', q.get('off@rehearsal') == ['celery'],
          f'queues {q}')
    check('E2', 'its row: renderer off, not consuming, same release', r.get('renderer') is False and
          r.get('consumes_ic_memo') is False and r.get('release') == SHA, json.dumps(r)[:240])
    check('E3', 'gate stays open beside it', g.get('gate_open') is True, g.get('reason', ''))
    check('E4', 'startup warning logged', 'will not consume the IC Memo queue' in worker_log('off'), '')

    # F. Runtime join guard
    rep = dexec('rh-web', 'ctl.py', 'add', 'ic_memo', 'off@rehearsal') or []
    check('F1', 'add_consumer ic_memo refused on the renderer-off worker', 'refused' in json.dumps(rep), json.dumps(rep)[:240])
    rep = dexec('rh-web', 'ctl.py', 'add', 'side_ic', 'off@rehearsal', 'ic_memo', 'ic_memo') or []
    check('F2', 'a side queue bound to the ic_memo exchange/routing key refused', 'refused' in json.dumps(rep), json.dumps(rep)[:240])
    rep_add = dexec('rh-web', 'ctl.py', 'add', 'rehearsal_side', 'off@rehearsal') or []
    q_mid = queues().get('off@rehearsal')
    rep_cancel = dexec('rh-web', 'ctl.py', 'cancel', 'rehearsal_side', 'off@rehearsal') or []
    check('F3', 'an ordinary queue still joins and leaves', 'ok' in json.dumps(rep_add) and 'rehearsal_side' in (q_mid or [])
          and 'ok' in json.dumps(rep_cancel), f'mid-join queues {q_mid}')
    time.sleep(45)
    q, g = queues(), gate()
    check('F4', 'after two heartbeats: still celery only, gate open', q.get('off@rehearsal') == ['celery'] and g.get('gate_open') is True,
          f'queues {q.get("off@rehearsal")}; {g.get("reason")}')

    # G. Release mismatch
    start_worker('stale', renderer=True, queues_arg='celery', release='0' * 40, replay=False)
    g = wait_until(lambda: (lambda x: x if not x.get('gate_open') else None)(gate()), 60, 3) or gate()
    check('G1', 'a live worker on another release closes the gate', g.get('gate_open') is False, g.get('reason', ''))
    dexec('rh-web', 'ctl.py', 'shutdown', 'stale@rehearsal')
    wait_until(lambda: run(['docker', 'inspect', '-f', '{{.State.Running}}', 'rh-w-stale'])[1].strip() == 'false', 90, 2)
    g = wait_until(lambda: (lambda x: x if x.get('gate_open') else None)(gate()), 90, 3) or gate()
    check('G2', 'after its clean stop the gate reopens', g.get('gate_open') is True, g.get('reason', ''))

    # H. Broker reconnect after the self-test starts failing
    start_worker('flaky', renderer=True, queues_arg='celery,ic_memo', fault=True)
    q = queues()
    check('H1', 'second ready worker joins ic_memo', q.get('flaky@rehearsal') == ['celery', 'ic_memo'], f'queues {q}')
    (STATE / 'fault.on').write_text('on')
    g = wait_until(lambda: (lambda x: x if not x.get('gate_open') else None)(gate()), 60, 3) or gate()
    r, q = row(g, 'flaky@rehearsal') or {}, queues()
    check('H2', 'self-test fails while connected: subscription kept, checkout closes on the next heartbeat (documented)',
          g.get('gate_open') is False and r.get('self_test') is False and 'ic_memo' in (q.get('flaky@rehearsal') or []),
          f'gate: {g.get("reason")}; flaky queues {q.get("flaky@rehearsal")}')
    code, out, _ = run(['docker', 'exec', 'rh-redis', 'redis-cli', 'CLIENT', 'KILL', 'TYPE', 'normal'])
    log('killed broker client connections:', out.strip())

    def reconnected():
        qq = queues()
        return qq if (qq.get('flaky@rehearsal') == ['celery'] and qq.get('ready@rehearsal') == ['celery', 'ic_memo']) else None
    q = wait_until(reconnected, 120, 4) or queues()
    check('H3', 'after the broker reconnect: flaky on celery only, ready back on celery,ic_memo, off on celery',
          q.get('flaky@rehearsal') == ['celery'] and q.get('ready@rehearsal') == ['celery', 'ic_memo']
          and q.get('off@rehearsal') == ['celery'], f'queues {q}')
    check('H4', 'reconnect warning logged', 'consumer start or reconnect' in worker_log('flaky'), '')
    g = wait_until(lambda: (lambda x: x if x.get('gate_open') else None)(gate()), 90, 3) or gate()
    check('H5', 'gate reopens once only eligible workers consume ic_memo', g.get('gate_open') is True, g.get('reason', ''))
    # How the gate behaves in the minute after a broker reconnect (sampled every 3 s, every closed reason recorded).
    samples, closed = [], {}
    t_start = time.time()
    while time.time() - t_start < 60:
        gg = gate()
        samples.append(bool(gg.get('gate_open')))
        if not gg.get('gate_open'):
            closed[gg.get('reason', '?')] = closed.get(gg.get('reason', '?'), 0) + 1
        time.sleep(3)
    check('H6', 'gate in the 60 s after the reconnect (closed is fail-safe; recorded, not judged)', None,
          f'{samples.count(True)}/{len(samples)} samples open; closed reasons: {closed or "none"}')
    stable = wait_until(lambda: all((gate().get('gate_open'), time.sleep(10) or gate().get('gate_open'),
                                     time.sleep(10) or gate().get('gate_open'))), 120, 1)
    check('H7', 'gate open and stable (3 samples over 20 s) before purchases', bool(stable), gate().get('reason', ''))

    # I. Checkout and SIMULATED payments while purchases are open
    orders = {}
    for company, deck, key, role in DECKS:
        status, body = web.checkout(docs[key])
        if status != 200:
            gg = gate()
            log(f'checkout {key} refused: HTTP {status} body {json.dumps(body)[:200]}; gate {gg.get("gate_open")}: {gg.get("reason")}')
        url = body.get('checkout_url', '')
        sid = url.rstrip('/').rsplit('/', 1)[-1] if url else ''
        o = dexec('rh-web', 'order_for_session.py', sid) if sid else None
        if o:
            o['session'] = sid
            orders[key] = o
        check('I1', f'checkout opens for {key} (simulated Checkout session)', status == 200 and bool(o)
              and url.startswith('https://checkout.stripe.test/'), f'HTTP {status}; order {o and o["order"][:8]}; {role}')
    creates = [c for c in stripe_calls() if c['method'] == 'POST' and c['path'] == '/v1/checkout/sessions']
    check('I2', 'one simulated Checkout session per order', len(creates) == len(DECKS), f'{len(creates)} session creates')
    missing = [k for _, _, k, _ in DECKS if k not in orders]
    if missing:
        raise RuntimeError(f'no order for {missing}; cannot continue the payment walk')
    status = webhook(orders['pallet'], signature_ok=False)
    st = order_state(orders['pallet']['order'])[orders['pallet']['order']]
    check('I3', 'a webhook with a wrong signature is refused and changes nothing', status == 400 and st['status'] == 'awaiting_payment',
          f'HTTP {status}; order {st["status"]}')
    for key in ('pallet', 'brindle', 'fernway'):
        status = webhook(orders[key])
        check('I4', f'SIMULATED payment accepted for {key} (signed checkout.session.completed)', status == 200, f'HTTP {status}')
    ids = [orders[k]['order'] for k in ('pallet', 'brindle', 'fernway')]
    st = wait_orders(ids)
    for key in ('pallet', 'brindle'):
        s = st.get(orders[key]['order']) or {}
        check('I5', f'{key} fulfilled: ready, one memo, evidence sections from the renderer', s.get('status') == 'ready'
              and s.get('memos') == 1 and s.get('renderer_sections_match') is True and not s.get('empty_fields'),
              json.dumps({k: s.get(k) for k in ('status', 'memos', 'renderer_sections_match', 'empty_fields')}))
    s = st.get(orders['fernway']['order']) or {}
    check('I6', 'fernway first memo stage forced to fail: order failed, no memo', s.get('status') == 'failed' and s.get('memos') == 0,
          json.dumps({k: s.get(k) for k in ('status', 'memos', 'document_status')}))

    # J. Pause purchases (web flag off, as production's pause), then fulfil and retry
    start_web(flag=False)
    status, body = web.intake('Pallet Ledger, Inc.', HERE / 'fixtures' / 'decks' / 'pallet_ledger.pdf')
    status, body = web.checkout(body.get('document_id'))
    check('J1', 'purchases paused: a new checkout is refused (403 Coming Soon)', status == 403 and body.get('coming_soon') is True,
          f'HTTP {status}')
    status = webhook(orders['harborline'])
    check('J2', 'harborline: payment for a session opened before the pause is accepted after it (simulated)', status == 200,
          f'HTTP {status}')
    status, body = web.json('POST', f'/billing/zelda/orders/{orders["fernway"]["order"]}/retry/')
    check('J3', 'fernway retried while paused', status == 200 and body.get('status') == 'paid', f'HTTP {status} {body}')
    ids = [orders[k]['order'] for k in ('harborline', 'fernway')]
    st = wait_orders(ids)
    for key in ('harborline', 'fernway'):
        s = st.get(orders[key]['order']) or {}
        check('J4', f'{key} fulfilled while paused: ready, one memo, renderer sections', s.get('status') == 'ready'
              and s.get('memos') == 1 and s.get('renderer_sections_match') is True and not s.get('empty_fields'),
              json.dumps({k: s.get(k) for k in ('status', 'memos', 'renderer_sections_match', 'empty_fields')}))
    received = {n: len(re.findall(r'generate_intelligence_memo\[[^\]]+\] received', worker_log(n))) for n in ('ready', 'off', 'flaky')}
    check('J5', 'every memo job ran on the renderer-ready worker only', received['ready'] >= 5 and received['off'] == 0
          and received['flaky'] == 0, f'memo jobs received: {received}')
    counts = {}
    for p in STATE.glob('replay_*.json'):
        c = json.loads(p.read_text())
        for k in ('memo_replies', 'blocked_model_clients', 'checks_replayed', 'refs_unmatched', 'forced_renderer_failures'):
            counts[k] = counts.get(k, 0) + c.get(k, 0)
    check('J6', 'no model call was attempted; replies and checks came from saved fixtures', counts.get('blocked_model_clients') == 0
          and counts.get('memo_replies', 0) >= 5 and counts.get('refs_unmatched') == 0 and counts.get('forced_renderer_failures') == 1,
          json.dumps(counts))
    calls = stripe_calls()
    kinds = sorted({c['method'] + ' ' + re.sub(r'/[a-z]+_rehearsal_\w+$', '/<id>', c['path']) for c in calls})
    check('J7', 'Stripe traffic stayed on the simulated API', bool(calls) and all(c['path'].startswith('/v1/') for c in calls),
          f'{len(calls)} simulated calls: ' + ', '.join(kinds))

    # K. Library, report page, print, grade
    status, lib = web.json('GET', '/api/v1/zelda/library/')
    purchases = {p.get('order_id'): p for p in (lib.get('purchases') or [])} if isinstance(lib, dict) else {}
    for company, deck, key, _ in DECKS:
        p = purchases.get(orders[key]['order']) or {}
        check('K1', f'{key} in Library', status == 200 and bool(p) and bool(p.get('reports')),
              f'state {p.get("state")}; reports {len(p.get("reports") or [])}')
        status_r, html = web.request('GET', f'/billing/zelda/orders/{orders[key]["order"]}/reports/ic_memo/')
        check('K2', f'{key} report page renders', status_r == 200 and company in html and 'Evidence cited' in html,
              f'HTTP {status_r}, {len(html)} chars')
        (PDFS / f'{key}_report.html').write_text(html, encoding='utf-8')
        stale = re.findall(r'\[([SCP]\d+)\] is not in the current evidence set', html)
        listed = re.findall(r'\[([SCP]\d+)\] [A-Z][^\n<]{0,40}? \u00b7 ', html)
        check('K2b', f'{key} report page lists every cited record (served HTML, no PDF involved)', not stale,
              f'{len(set(listed))} records listed; cited but not in the current evidence set: {sorted(set(stale)) or "none"}')
    # The stored memos against the release-tree replay of the same fixtures (9acf8bb, renderer on, SQLite), field by field.
    ids = [orders[k]['order'] for _, _, k, _ in DECKS]
    stored = dexec('rh-web', 'memo_sections.py', *ids, timeout=180) or {}
    for _, _, key, _ in DECKS:
        expected = json.loads((HERE / 'fixtures' / 'expected' / f'{key}.json').read_text(encoding='utf-8'))
        got = stored.get(orders[key]['order']) or {}
        differ = [f for f in expected if (got.get(f) or '') != (expected[f] or '')]
        (PDFS / f'{key}_memo.json').write_text(json.dumps(got, indent=1, ensure_ascii=False), encoding='utf-8')
        check('K5', f'{key} stored memo is identical to the release-tree replay of the same fixtures', bool(got) and not differ,
              f'{len(expected) - len(differ)}/{len(expected)} fields identical' + (f'; differ: {differ}' if differ else ''))

    proxy = subprocess.Popen([sys.executable, str(HERE / 'print_proxy.py'), str(PROXY_PORT), str(PORT), str(STATE / 'session.local')])
    chrome_bin = shutil.which('google-chrome') or shutil.which('chromium') or 'google-chrome'
    chrome = subprocess.Popen([chrome_bin, '--headless=new', '--disable-gpu', '--no-first-run', '--no-sandbox',
                               '--remote-debugging-port=9333', f'--user-data-dir={OUT / "chrome"}', 'about:blank'],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def devtools_up():
        try:
            with urllib.request.urlopen('http://127.0.0.1:9333/json/version', timeout=2):
                return True
        except Exception:  # noqa: BLE001
            return False
    wait_until(devtools_up, 30, 1)
    os.chmod(PDFS, 0o777)

    def probe(script, *args):
        code, out, err = run(['docker', 'run', '--rm', '--network', 'none', '--entrypoint', 'python',
                              '-v', f'{HERE}:{MOUNT}:ro', '-v', f'{PDFS}:/pdf', '-e', 'PYTHONPATH=/app', IMAGE,
                              f'{MOUNT}/probes/{script}', *args], timeout=300)
        return json.loads(out.strip().splitlines()[-1]) if code == 0 and out.strip() else {'error': err.strip()[-300:]}
    try:
        for company, deck, key, _ in DECKS:
            pdf = PDFS / f'{key}_ic_memo_rehearsal_{SHA[:7]}.pdf'
            page = PDFS / f'{key}_page.txt'
            code, out, err = run(['node', str(HERE / 'cdp_page.mjs'), '9333',
                                  f'http://127.0.0.1:{PROXY_PORT}/billing/zelda/orders/{orders[key]["order"]}/reports/ic_memo/',
                                  str(page), str(pdf)], timeout=180)
            if code != 0:
                log(f'cdp_page {key} failed: {err.strip()[-300:]}')
            size = pdf.stat().st_size if pdf.exists() else 0
            # K4: the saved browser page text, graded as it is (the grader's designed input; no PDF reader involved)
            res_page = probe('grade_pdf.py', f'/pdf/{page.name}', key, '/pdf') if page.exists() else {'error': 'no page text'}
            check('K4', f"{key} report page text graded directly (the grader's designed input)",
                  res_page.get('input') == 'page' and res_page.get('verdict') == 'PASS',
                  f'grader {res_page.get("verdict")} on {res_page.get("chars")} chars, {res_page.get("evidence_entries")} '
                  f'evidence entries; FAIL findings: {res_page.get("fail_findings") or res_page.get("error") or "none"}; '
                  f'REVIEW findings: {res_page.get("review_findings")}')
            # K3: the exported PDF on its own terms: it opens, names the company, holds every cited evidence entry,
            # and its text is the page's text apart from screen-only chrome and line-break spacing
            cited = set()
            for f in (stored.get(orders[key]['order']) or {}).values():
                for grp in re.findall(r'\[([SC]\d+(?:,\s*[SC]\d+)*)\]', f or ''):
                    cited.update(r.strip() for r in grp.split(','))
            res_pdf = probe('pdf_check.py', f'/pdf/{pdf.name}', f'/pdf/{page.name}', company, ','.join(sorted(cited)), key,
                            '/pdf') if size and page.exists() else {'error': 'no PDF or no page text'}
            check('K3', f'{key} exported PDF opens and contains every cited evidence entry',
                  res_pdf.get('opens') is True and (res_pdf.get('pages') or 0) > 0 and size > 10000 and bool(cited)
                  and res_pdf.get('company_in_pdf') is True and res_pdf.get('missing_entries') == [],
                  f'{size} bytes, {res_pdf.get("pages")} pages, opens {res_pdf.get("opens")}; {len(cited)} cited records, '
                  f'entries missing: {res_pdf.get("missing_entries")}; company named: {res_pdf.get("company_in_pdf")}'
                  + (f'; {res_pdf.get("error")}' if res_pdf.get('error') else ''))
            check('K3b', f'{key} PDF text is the rendered page text (only screen-only chrome and line-break spacing differ)',
                  res_pdf.get('opens') is True and res_pdf.get('unexpected_count') == 0,
                  f'{res_pdf.get("page_words")} page words, {res_pdf.get("pdf_words")} PDF words; '
                  f'{res_pdf.get("allowed_differences")} allowed differences; unexpected: {res_pdf.get("unexpected")}')
            gr, gn = res_pdf.get('grader_raw') or {}, res_pdf.get('grader_normal') or {}
            check('K3c', f'{key} grader on extracted PDF text (informational: PDF extraction splits ligatures and wrapped lines)',
                  None, f'raw PDF text {gr.get("verdict")} ({len(gr.get("fail_findings") or [])} FAIL); after NFKC and '
                  f'rejoining wrapped entries {gn.get("verdict")}: {gn.get("fail_findings") or "no FAIL findings"}')
    finally:
        chrome.terminate()
        proxy.terminate()

    # L. Worker stops with purchases enabled. Disposable QA only: web restarts with ZELDA_IC_MEMO_ENABLED on, so the
    # flag cannot account for a closure; each check requires the flag on and checkout open right before its stop.
    start_web(flag=True)
    ttl = 60
    worker = 'ready@rehearsal'

    def open_after_fresh_heartbeat():
        # open, flag on, not Coming Soon, and the ready worker's row just refreshed (stop it at a known heartbeat age)
        g = gate()
        r = row(g, worker) or {}
        return g if (g.get('gate_open') is True and g.get('web_flag') is True and g.get('coming_soon') is False
                     and r.get('fresh') and (r.get('age_s') or 99) < 4) else None

    def flag_free(g):
        return g.get('web_flag') is True and 'ZELDA_IC_MEMO_ENABLED' not in (g.get('reason') or '')

    # L1: abrupt stop of the only ready consumer; the gate must close when its row expires, measured from its last heartbeat
    before = wait_until(open_after_fresh_heartbeat, 120, 1) or {}
    t_probe = time.time() - 2.0   # the probe's clock reading precedes its return by up to a probe's run time
    pre = bool(before)
    age_at_kill_max = None
    if pre:
        run(['docker', 'kill', 'rh-w-ready'])
        killed = time.time()
        age_at_kill_max = round((row(before, worker) or {}).get('age_s', 0) + (killed - t_probe), 1)
    last_open, closed, samples = before, None, 0
    while pre and time.time() - killed < 150:
        g = gate()
        samples += 1
        if not g.get('gate_open'):
            closed = g
            break
        last_open = g
        time.sleep(1)
    r_open, r_closed = row(last_open or {}, worker) or {}, row(closed or {}, worker) or {}
    l1_ok = (pre and closed is not None and flag_free(closed)
             and closed.get('reason') in ('no live worker consumes the IC Memo queue', f'no worker readiness in the last {ttl}s')
             and r_closed.get('stopped') is False and (r_open.get('age_s') or 0) <= ttl
             and r_closed.get('age_s') is not None and ttl < r_closed['age_s'] <= ttl + 10)
    check('L1', 'abrupt stop with purchases enabled: checkout stays open while the last heartbeat is under 60 s old, '
          'then worker readiness closes it (not the purchase flag)', l1_ok,
          f'before the stop: open {before.get("gate_open")}, flag {before.get("web_flag")}, coming_soon {before.get("coming_soon")}, '
          f'last heartbeat <= {age_at_kill_max} s old at the kill; last open sample: heartbeat {r_open.get("age_s")} s old; '
          f'first closed sample: heartbeat {r_closed.get("age_s")} s old (TTL {ttl} s), flag {(closed or {}).get("web_flag")}, '
          f'reason: {(closed or {}).get("reason")}; {samples} samples')

    # L2: same-name restart without the renderer; must close before the prior row would expire and consume only celery
    start_worker('ready', renderer=True, queues_arg='celery,ic_memo')
    before = wait_until(open_after_fresh_heartbeat, 120, 1) or {}
    t_probe = time.time() - 2.0
    pre = bool(before)
    closed, prior_age_at_close, q, r_new = {}, None, {}, {}
    if pre:
        prior_age = (row(before, worker) or {}).get('age_s', 0)
        run(['docker', 'kill', 'rh-w-ready'])
        killed = time.time()
        start_worker('ready', renderer=False, queues_arg='celery,ic_memo')
        closed = wait_until(lambda: (lambda x: x if x.get('gate_open') is False else None)(gate()), 60, 1) or gate()
        prior_age_at_close = round(prior_age + (time.time() - t_probe), 1)   # upper bound
        q = queues()
        r_new = row(closed, worker) or {}
    l2_ok = (pre and closed.get('gate_open') is False and flag_free(closed)
             and closed.get('reason') == 'no live worker consumes the IC Memo queue'
             and prior_age_at_close is not None and prior_age_at_close < ttl
             and r_new.get('renderer') is False and r_new.get('consumes_ic_memo') is False
             and q.get(worker) == ['celery'])
    check('L2', 'same-name restart without the renderer, purchases enabled: checkout closes before the prior readiness row '
          'would expire, and the worker consumes only celery', l2_ok,
          f'before the stop: open {before.get("gate_open")}, flag {before.get("web_flag")}, coming_soon {before.get("coming_soon")}; '
          f'closed with the prior row at most {prior_age_at_close} s past its last heartbeat (TTL {ttl} s); flag '
          f'{closed.get("web_flag")}; reason: {closed.get("reason")}; new row renderer {r_new.get("renderer")}, '
          f'consumes ic_memo {r_new.get("consumes_ic_memo")}; queues {q.get(worker)}')


def finish():
    for c in ('rh-web', 'rh-w-ready', 'rh-w-off', 'rh-w-flaky', 'rh-w-stale', 'rh-stripe', 'rh-postgres', 'rh-redis'):
        code, out, err = run(['docker', 'logs', c])
        if code == 0:
            (LOGS / f'{c}.log').write_text(out + err, encoding='utf-8')
    for name in ('session.local', 'fault.on'):
        (STATE / name).unlink(missing_ok=True)
    shutil.rmtree(OUT / 'chrome', ignore_errors=True)
    shutil.rmtree(HF, ignore_errors=True)
    shutil.rmtree(MEDIA, ignore_errors=True)
    fails = [r for r in RESULTS if r['status'] == 'FAIL']
    (OUT / 'results.json').write_text(json.dumps(dict(release=SHA, image=IMAGE, results=RESULTS), indent=1), encoding='utf-8')
    lines = [f'## IC Memo release-image rehearsal: {SHA[:7]}', '',
             'Payments are SIMULATED (signed test webhooks to the app; no Stripe account, key or card). Model replies and '
             'check outcomes are replayed from saved fixtures (P22, 528b140); no model or public source was called.', '',
             f'**{len(RESULTS) - len(fails)} passed or informational, {len(fails)} failed.**', '',
             '| id | check | result | detail |', '|---|---|---|---|']
    for r in RESULTS:
        lines.append(f'| {r["id"]} | {r["name"]} | {r["status"]} | {r["detail"].replace("|", "/")[:300]} |')
    (OUT / 'summary.md').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    if os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8') as f:
            f.write('\n'.join(lines) + '\n')
    log(f'done: {len(fails)} failed of {len(RESULTS)}')
    return 1 if fails or not RESULTS else 0


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        check('Z', 'driver error', False, f'{type(exc).__name__}: {exc}')
    sys.exit(finish())
