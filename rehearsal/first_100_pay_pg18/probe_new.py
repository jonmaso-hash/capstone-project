"""REHEARSAL ONLY. The CANDIDATE (22d13cc) on the upgraded schema, as the app role, with a real Redis broker and a real
Celery worker. The webhook only records invoices as pending and queues verification; the worker asks a local Stripe
stub for amount_paid_off_stripe. Redis is stopped, then replaced by a socket that accepts and never answers, with
several invoices pending, and every webhook is timed. Then Redis is restored, the worker recovers the pending invoices
(one Stripe lookup times out first), and cards 20 and 21 are read through the staff dashboard.

Run: python probe_new.py <tag> <out.json>   (cwd = candidate tree, DATABASE_URL = app role, EXPECT_ROLE set,
     CELERY_TASK_ALWAYS_EAGER=False, CELERY_BROKER_URL = the rehearsal Redis)
"""
import hashlib
import hmac
import json
import os
import subprocess
import sys
import threading
import time
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, os.getcwd())
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
import django  # noqa: E402

django.setup()

import socket  # noqa: E402

_connect = socket.create_connection


def _local_only(address, *args, **kwargs):
    if address[0] not in ('localhost', '127.0.0.1', '::1'):
        raise OSError(f'rehearsal: outbound network blocked ({address[0]})')
    return _connect(address, *args, **kwargs)


socket.create_connection = _local_only  # libpq (psycopg2) does not use Python sockets
from unittest import mock  # noqa: E402

import stripe  # noqa: E402
import stripe._stripe_client as stripe_client_module  # noqa: E402
from django.conf import settings  # noqa: E402
from django.contrib.auth import get_user_model  # noqa: E402
from django.contrib.auth.models import Permission  # noqa: E402
from django.db import connection  # noqa: E402
from django.test import Client  # noqa: E402
from django.urls import reverse  # noqa: E402
from django.utils import timezone  # noqa: E402

import matchmaking.product_analytics as product_analytics  # noqa: E402
from accounts.mfa_test_support import grant_staff_mfa  # noqa: E402
from billing.models import StripeCheckoutRecord as Record, StripeInvoicePayment, Subscription, ZeldaOrder  # noqa: E402
from billing.payment_ledger import (BROKER_TIMEOUT, _retrieve_invoice, first_live_payments,  # noqa: E402
                                    queue_invoice_verification, record_stripe_event, tracking_started_at)
from config.celery import app as celery_app  # noqa: E402
from growth.cohort_metrics import build_dashboard  # noqa: E402
from growth.cohort_tracking import enroll  # noqa: E402
from growth.models import LaunchCohort  # noqa: E402
from matchmaking.models import Application  # noqa: E402
from zelda_api.vector_models import DocumentSource  # noqa: E402

from zelda_api.tasks import generate_peer_market_benchmark  # noqa: E402

# Kept out of this rehearsal by request: invoice.paid also queues a Premium member's monthly benchmark with Celery's
# default publish retries and result-backend bookkeeping, uncaught, which fails the webhook while Redis is down.
# It is recorded, not published, so these timings measure only the invoice-verification queueing.
benchmark_publish = mock.patch.object(generate_peer_market_benchmark, 'delay').start()

TAG, OUT = sys.argv[1], sys.argv[2]
HERE, OUT_DIR = os.path.dirname(os.path.abspath(__file__)), os.path.dirname(os.path.abspath(OUT))
STUB_PORT, HUNG_PORT, REDIS = 12111, 6390, 'reh-redis'
User = get_user_model()
Invoice = StripeInvoicePayment
checks, info, timings = [], {}, {}
T0 = int(time.time()) + 60  # every Stripe event time is after every member's signup


def check(name, ok, detail='', finding=False):
    checks.append({'name': name, 'ok': bool(ok), 'detail': str(detail)[:600], 'finding': finding})
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:240]}", flush=True)


def scalar(sql, params=None):
    with connection.cursor() as k:
        k.execute(sql, params)
        return k.fetchone()[0]


def wait_for(predicate, timeout, step=0.5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(step)
    return predicate()


def docker(*args):
    return subprocess.run(['docker', *args], capture_output=True, text=True, timeout=90, stdin=subprocess.DEVNULL)


def redis_up():
    return docker('exec', REDIS, 'redis-cli', 'ping').stdout.strip() == 'PONG'


def port_refuses(port):
    s = socket.socket()
    s.settimeout(5)
    try:
        s.connect(('127.0.0.1', port))
        return False
    except ConnectionRefusedError:
        return True
    except OSError:
        return False
    finally:
        s.close()


# ── A local Stripe: what Stripe returns for an invoice lookup with amount_paid_off_stripe expanded ──
ANSWERS = {f'in_{TAG}_m1_first': (2500, 0), f'in_{TAG}_m3_marked_paid': (2500, 2500), f'in_{TAG}_race': (1200, 0)}
SLOW_ONCE = {f'in_{TAG}_m1_first'}  # its first lookup outlasts the client's 10 s read timeout
ALWAYS_SLOW, LOOKUP_FAILS = f'in_{TAG}_slow_direct', f'in_{TAG}_lookup_fails'
stub_log, stub_lock = [], threading.Lock()


class StripeStub(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, code, body):
        data = json.dumps(body).encode()
        try:
            self.send_response(code)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self):
        url = urlparse(self.path)
        invoice_id = url.path.rsplit('/', 1)[-1]
        query = parse_qs(url.query)
        with stub_lock:
            earlier = sum(1 for entry in stub_log if entry[0] == invoice_id)
            stub_log.append((invoice_id, query.get('expand[0]', []), time.time()))
        if invoice_id == ALWAYS_SLOW or (invoice_id in SLOW_ONCE and earlier == 0):
            time.sleep(15)
        if invoice_id == LOOKUP_FAILS:
            return self.reply(503, {'error': {'type': 'api_error', 'message': 'rehearsal: Stripe unavailable'}})
        if invoice_id in ANSWERS or invoice_id.startswith(f'in_{TAG}_load'):
            paid, off = ANSWERS.get(invoice_id, (2500, 0))
            return self.reply(200, {'id': invoice_id, 'object': 'invoice', 'livemode': True, 'amount_paid': paid,
                                    'amount_paid_off_stripe': off})
        return self.reply(404, {'error': {'type': 'invalid_request_error', 'message': 'No such invoice'}})


stub = ThreadingHTTPServer(('127.0.0.1', STUB_PORT), StripeStub)
stub.daemon_threads = True
threading.Thread(target=stub.serve_forever, daemon=True).start()
stripe_client_module.DEFAULT_API_BASE = f'http://127.0.0.1:{STUB_PORT}'  # for this process's direct timeout check


def lookups(invoice_id=None):
    with stub_lock:
        return [e for e in stub_log if invoice_id is None or e[0] == invoice_id]


# ── A broker that accepts connections and never answers ──
hung_conns, hung_stop = [], threading.Event()


def hung_broker(listener):
    listener.settimeout(0.2)
    while not hung_stop.is_set():
        try:
            hung_conns.append(listener.accept()[0])
        except OSError:
            pass


def signed_post(client, event_type, obj, created, livemode=True, event_id=None):
    payload = json.dumps({'id': event_id or f'evt_{event_type}_{obj["id"]}_{created}', 'object': 'event',
                          'type': event_type, 'api_version': '2026-06-24.dahlia', 'created': created,
                          'livemode': livemode, 'data': {'object': {'livemode': livemode, **obj}}})
    ts = int(time.time())
    sig = hmac.new(settings.STRIPE_WEBHOOK_SECRET.encode(), f'{ts}.{payload}'.encode(), hashlib.sha256).hexdigest()
    return client.post(reverse('billing:stripe_webhook'), data=payload, content_type='application/json',
                       HTTP_STRIPE_SIGNATURE=f't={ts},v1={sig}').status_code


hook = Client()


def timed(label, event_type, obj, created, **kwargs):
    pending = Invoice.objects.filter(verification=Invoice.PENDING, livemode=True).count()
    begun = time.monotonic()
    status = signed_post(hook, event_type, obj, created, **kwargs)
    elapsed = time.monotonic() - begun
    timings[label] = {'status': status, 'seconds': round(elapsed, 3), 'pending_before': pending}
    return status, elapsed


def invoice(name, customer, subscription, amount, paid_at):
    return {'id': f'in_{TAG}_{name}', 'object': 'invoice', 'customer': customer, 'status': 'paid', 'amount_due': amount,
            'amount_paid': amount, 'currency': 'usd', 'billing_reason': 'subscription_cycle',
            'status_transitions': {'paid_at': paid_at},
            'parent': {'subscription_details': {'subscription': subscription}}}


def member(name, joined):
    user = User.objects.create_user(f'{TAG}_{name}', email=f'{TAG}_{name}@example.invalid')
    User.objects.filter(pk=user.pk).update(date_joined=joined)
    Application.objects.bulk_create([Application(user=user)])  # no profile signals
    return User.objects.get(pk=user.pk)


role = scalar('select current_user')
check('runs as the app role', role == os.environ['EXPECT_ROLE'], role)
check('app role cannot create tables in public',
      scalar("select has_schema_privilege(current_user, 'public', 'CREATE')") is False)
check('tasks are queued, not run in the request (not eager; Redis broker)',
      celery_app.conf.task_always_eager is False and celery_app.conf.broker_url.startswith('redis://127.0.0.1')
      and redis_up(), (celery_app.conf.task_always_eager, celery_app.conf.broker_url))
started = tracking_started_at()
check('tracking start is the ledger migration time', started is not None, started)

# ── Cohort: four members joined after tracking began; one outsider joined before the cohort started ──
starts = started + timedelta(seconds=1)
LaunchCohort.objects.filter(enabled=True).update(enabled=False)
outsider = member('outsider', starts - timedelta(hours=2))
m1, m2, m3, m4 = (member(f'm{i}', starts + timedelta(seconds=i)) for i in range(1, 5))
cohort = LaunchCohort.objects.create(starts_at=starts, enabled=True)
added = enroll(cohort.pk)
ids = set(cohort.members.values_list('user_id', flat=True))
check('cohort is exactly the four members', added == 4 and ids == {m1.pk, m2.pk, m3.pk, m4.pk}, (added, sorted(ids)))
LaunchCohort.objects.filter(pk=cohort.pk).update(enabled=False)  # later users must not join

# ── Redis up, no worker yet: Checkout events (no invoice to queue) ──
opened = stripe.checkout.Session.construct_from({
    'id': f'cs_live_{TAG}_m1', 'object': 'checkout.session', 'livemode': True, 'mode': 'subscription',
    'status': 'open', 'url': 'https://checkout.stripe.com/c/pay/rehearsal', 'created': T0 - 30,
    'expires_at': T0 + 86400, 'amount_total': 2500, 'currency': 'usd', 'client_reference_id': str(m1.pk),
    'metadata': {'user_id': str(m1.pk), 'plan': 'FOUNDER_PREMIUM'}}, 'sk_rehearsal')
browser = Client()
browser.force_login(m1)
with mock.patch('billing.views.verify_membership_price', side_effect=lambda plan, price_id: price_id), \
        mock.patch('billing.views.stripe.checkout.Session.create', return_value=opened):
    r = browser.post(reverse('billing:create_checkout_session'), {'agree_to_renewal': 'on'})
check('candidate checkout redirects to Stripe', r.status_code == 302 and r['Location'] == opened.url, r.status_code)
rec = Record.objects.filter(stripe_session_id=opened.id).first()
check('app role recorded the opened session (open, live, m1)',
      rec is not None and (rec.state, rec.livemode, rec.user_id, rec.purpose) == ('open', True, m1.pk, 'membership'),
      rec and (rec.state, rec.livemode, rec.user_id, rec.purpose))
done = {**opened.to_dict(), 'status': 'complete', 'payment_status': 'paid', 'customer': f'cus_{TAG}_m1',
        'subscription': f'sub_{TAG}_m1'}
done.pop('url', None)
check('webhook: m1 completed -> 200', signed_post(hook, 'checkout.session.completed', done, T0 + 100) == 200)
check('billing activates m1', Subscription.objects.filter(user=m1, status='active').exists())
expired_m2 = {'id': f'cs_live_{TAG}_m2_abandoned', 'object': 'checkout.session', 'mode': 'subscription',
              'status': 'expired', 'payment_status': 'unpaid', 'amount_total': 2500, 'currency': 'usd',
              'created': T0 - 86400, 'expires_at': T0, 'metadata': {'user_id': str(m2.pk), 'plan': 'FOUNDER_PREMIUM'}}
status, _ = timed('redis_up_no_invoice', 'checkout.session.expired', expired_m2, T0 + 1)
check('webhook: m2 expired -> 200', status == 200)
doc = DocumentSource.objects.bulk_create([DocumentSource(uploaded_by=m2, filename='r.pdf', source_entity='R')])[0]
order = ZeldaOrder.objects.create(user=m2, source_document=doc, product='ic_memo', amount=499,
                                  stripe_session_id=f'cs_live_{TAG}_m2_order')
product = {'id': order.stripe_session_id, 'object': 'checkout.session', 'mode': 'payment', 'status': 'complete',
           'payment_status': 'paid', 'amount_total': 499, 'currency': 'usd', 'created': T0 + 3000,
           'metadata': {'purpose': 'zelda_product', 'order_id': str(order.pk), 'user_id': str(m2.pk)}}
with mock.patch('billing.tasks.fulfill_zelda_order.delay'):
    check('webhook: m2 product order -> 200', signed_post(hook, 'checkout.session.completed', product, T0 + 3600) == 200)
order.refresh_from_db()
check('billing marks the m2 order paid', order.status == 'paid', order.status)
check('webhook: m4 Sandbox expired -> 200', signed_post(hook, 'checkout.session.expired', {
    'id': f'cs_test_{TAG}_m4', 'object': 'checkout.session', 'mode': 'subscription', 'status': 'expired',
    'payment_status': 'unpaid', 'metadata': {'user_id': str(m4.pk)}}, T0 + 2, livemode=False) == 200)
with mock.patch('billing.views.verify_membership_price', side_effect=lambda plan, price_id: price_id), \
        mock.patch('billing.views.stripe.checkout.Session.create', return_value=stripe.checkout.Session.construct_from({
            'id': f'cs_live_{TAG}_m4_open', 'object': 'checkout.session', 'livemode': True, 'mode': 'subscription',
            'status': 'open', 'url': 'https://checkout.stripe.com/c/pay/m4', 'created': T0, 'expires_at': T0 + 86400,
            'metadata': {'user_id': str(m4.pk), 'plan': 'FOUNDER_PREMIUM'}}, 'sk_rehearsal')):
    browser.force_login(m4)
    browser.post(reverse('billing:create_checkout_session'), {'agree_to_renewal': 'on'})
for suffix, event_type, state, pay in (('gone', 'checkout.session.expired', 'expired', 'unpaid'),
                                       ('paid', 'checkout.session.completed', 'complete', 'paid')):
    check(f'webhook: outsider {suffix} -> 200', signed_post(hook, event_type, {
        'id': f'cs_live_{TAG}_out_{suffix}', 'object': 'checkout.session', 'mode': 'payment', 'status': state,
        'payment_status': pay, 'amount_total': 900, 'currency': 'usd',
        'metadata': {'user_id': str(outsider.pk)}}, T0 + 50) == 200)

# ── The Stripe client's own bound, against a stub that answers after 15 s ──
begun = time.monotonic()
try:
    _retrieve_invoice(ALWAYS_SLOW)
    direct = 'answered'
except Exception as exc:  # noqa: BLE001
    direct = type(exc).__name__
direct_s = time.monotonic() - begun
info['stripe_slow_lookup'] = {'outcome': direct, 'seconds': round(direct_s, 2), 'requests': len(lookups(ALWAYS_SLOW))}
check('Stripe client gives up on a slow lookup after its 10 s read timeout, without retrying',
      direct == 'APIConnectionError' and 9.5 <= direct_s < 13 and len(lookups(ALWAYS_SLOW)) == 1,
      info['stripe_slow_lookup'])
check('the lookup requests amount_paid_off_stripe',
      bool(lookups(ALWAYS_SLOW)) and lookups(ALWAYS_SLOW)[0][1] == ['amount_paid_off_stripe'], lookups(ALWAYS_SLOW))

# ── Redis stopped: m1's first invoice, then eight more, each webhook timed ──
billing_calls = []
real_track = product_analytics.track


def tracking(event, user_id, key, **kwargs):
    billing_calls.append((event, key))
    return real_track(event, user_id, key, **kwargs)


track_patch = mock.patch.object(product_analytics, 'track', side_effect=tracking)
track_patch.start()
stop = docker('stop', '-t', '2', REDIS)
check('Redis stopped (connections refused)', stop.returncode == 0 and port_refuses(6379), stop.stderr[-200:])
before_outage_lookups = len(lookups())
status, _ = timed('redis_stopped_m1', 'invoice.paid',
                  invoice('m1_first', f'cus_{TAG}_m1', f'sub_{TAG}_m1', 2500, T0 + 99), T0 + 101)
check('Redis stopped: m1 invoice.paid -> 200', status == 200, timings['redis_stopped_m1'])
check('Redis stopped: the billing handler ran (purchase_completed tracked for m1)',
      ('purchase_completed', f'invoice:in_{TAG}_m1_first') in billing_calls, billing_calls)
for k in range(1, 9):
    timed(f'redis_stopped_load{k}', 'invoice.paid',
          invoice(f'load{k}', f'cus_{TAG}_load', f'sub_{TAG}_load', 2500, T0 + 200 + k), T0 + 201 + k)
stopped = {k: v for k, v in timings.items() if k.startswith('redis_stopped')}
check('Redis stopped: every webhook 200 within the broker bound, however many invoices were pending',
      all(v['status'] == 200 and v['seconds'] < 2 * BROKER_TIMEOUT for v in stopped.values()), stopped)

# ── A broker that accepts and never answers, with nine and more invoices pending ──
listener = socket.create_server(('127.0.0.1', HUNG_PORT))
hung_thread = threading.Thread(target=hung_broker, args=(listener,), daemon=True)
hung_thread.start()
celery_app.conf.broker_write_url = f'redis://127.0.0.1:{HUNG_PORT}/0'
for k in (9, 10):
    timed(f'redis_hung_load{k}', 'invoice.paid',
          invoice(f'load{k}', f'cus_{TAG}_load', f'sub_{TAG}_load', 2500, T0 + 200 + k), T0 + 201 + k)
timed('redis_hung_no_invoice', 'checkout.session.expired', {
    'id': f'cs_live_{TAG}_out_hung', 'object': 'checkout.session', 'mode': 'payment', 'status': 'expired',
    'payment_status': 'unpaid', 'amount_total': 900, 'currency': 'usd', 'metadata': {'user_id': str(outsider.pk)}},
    T0 + 60)
hung = {k: v for k, v in timings.items() if k.startswith('redis_hung')}
check('hung Redis: every webhook 200 within the broker bound, with 9-11 invoices pending',
      all(v['status'] == 200 and v['seconds'] < 2 * BROKER_TIMEOUT for v in hung.values()), hung)
check('hung Redis: one broker connection per webhook (enqueue gives up at the first failure; delays do not add up)',
      len(hung_conns) == len(hung), (len(hung_conns), len(hung)))
pending = Invoice.objects.filter(verification=Invoice.PENDING, livemode=True)
m1_counted = first_live_payments(ids).get(m1.pk)
check('outage: all 11 invoices pending, none counted (m1 only by its Checkout, at T0+100), all released for recovery',
      pending.count() == 11 and not pending.filter(next_verification_at__gt=timezone.now()).exists()
      and m1_counted is not None and int(m1_counted.timestamp()) != T0 + 99
      and not Invoice.objects.filter(verification=Invoice.VERIFIED).exists(),
      (pending.count(), m1_counted))
check('outage: no webhook called Stripe', len(lookups()) == before_outage_lookups, len(lookups()))
track_patch.stop()
hung_stop.set()
hung_thread.join(2)
for conn in hung_conns:
    conn.close()
listener.close()
celery_app.conf.broker_write_url = None

# ── Restore Redis, start the worker: its start recovers the pending invoices ──
restart = docker('start', REDIS)
check('Redis restored', restart.returncode == 0 and wait_for(redis_up, 30), restart.stderr[-200:])
worker_log_path = os.path.join(OUT_DIR, f'worker_{TAG}.log')
worker_log = open(worker_log_path, 'w')
worker = subprocess.Popen([sys.executable, os.path.join(HERE, 'worker.py'), TAG], cwd=os.getcwd(),
                          stdin=subprocess.DEVNULL, stdout=worker_log, stderr=subprocess.STDOUT,
                          env={**os.environ, 'REHEARSAL_STRIPE_STUB': f'http://127.0.0.1:{STUB_PORT}'})
worker_started = time.time()
check('worker ready', wait_for(lambda: ' ready.' in open(worker_log_path).read(), 90), worker_log_path)
try:
    # No webhook until the worker's own start has re-queued (leased) every pending invoice.
    check('worker start re-queued all 11 pending invoices (no webhook needed)',
          wait_for(lambda: not Invoice.objects.filter(verification=Invoice.PENDING, livemode=True,
                                                      next_verification_at__lte=timezone.now()).exists(), 60),
          Invoice.objects.filter(verification=Invoice.PENDING).count())
    # ── Redis up, worker running: m3 trial, $0 invoice, an invoice marked paid outside Stripe ──
    trial = {'id': f'cs_live_{TAG}_m3', 'object': 'checkout.session', 'mode': 'subscription', 'status': 'complete',
             'payment_status': 'no_payment_required', 'amount_total': 0, 'currency': 'usd',
             'customer': f'cus_{TAG}_m3', 'subscription': f'sub_{TAG}_m3', 'created': T0 - 10,
             'metadata': {'user_id': str(m3.pk), 'plan': 'FOUNDER_PREMIUM'}}
    check('webhook: m3 $0 trial completed -> 200', signed_post(hook, 'checkout.session.completed', trial, T0 + 5) == 200)
    check('webhook: m3 $0 invoice -> 200', signed_post(
        hook, 'invoice.paid', invoice('m3_trial', f'cus_{TAG}_m3', f'sub_{TAG}_m3', 0, T0 + 5), T0 + 6) == 200)
    # What Stripe sends when an invoice is marked paid out of band: invoice.paid, amount_paid including it.
    out_of_band = {**invoice('m3_marked_paid', f'cus_{TAG}_m3', f'sub_{TAG}_m3', 2500, T0 + 7200),
                   'amount_remaining': 0, 'attempted': False}
    status, _ = timed('redis_up_invoice', 'invoice.paid', out_of_band, T0 + 7201)
    check('webhook: m3 marked-paid invoice -> 200 (Redis up)', status == 200, timings['redis_up_invoice'])
    check('webhook: invoice whose Stripe lookup keeps failing -> 200', signed_post(
        hook, 'invoice.paid', invoice('lookup_fails', f'cus_{TAG}_m1', f'sub_{TAG}_m1', 2500, T0 + 60), T0 + 61) == 200)
    check('webhook: Sandbox invoice -> 200', signed_post(
        hook, 'invoice.paid', invoice('sandbox', f'cus_{TAG}_m1', f'sub_{TAG}_m1', 900, T0 + 61), T0 + 62,
        livemode=False) == 200)

    # ── Duplicate and out-of-order deliveries racing on PostgreSQL row locks ──
    race_id = f'cs_live_{TAG}_race'
    race_session = {'id': race_id, 'object': 'checkout.session', 'livemode': True, 'mode': 'payment',
                    'amount_total': 700, 'currency': 'usd', 'metadata': {'user_id': str(outsider.pk)}}
    deliveries = []
    for i in range(24):
        kind = ('checkout.session.completed', 'checkout.session.async_payment_succeeded')[i % 2]
        deliveries.append({'type': kind, 'created': T0 + 500 - i, 'livemode': True, 'data': {'object': {
            **race_session, 'status': 'complete',
            'payment_status': 'paid' if kind.endswith('succeeded') else 'unpaid'}}})
    inv_race = {'id': f'in_{TAG}_race', 'object': 'invoice', 'livemode': True, 'customer': 'cus_race',
                'amount_paid': 1200, 'currency': 'usd', 'status_transitions': {}}
    deliveries += [{'type': 'invoice.paid', 'created': T0 + 900 - i, 'livemode': True, 'data': {'object': inv_race}}
                   for i in range(24)]
    gate, errors, returned = threading.Barrier(len(deliveries)), [], []

    def deliver(event):
        try:
            gate.wait()
            returned.append(record_stripe_event(event))
        except Exception as exc:  # noqa: BLE001
            errors.append(repr(exc))
        finally:
            connection.close()

    warnings = []
    with mock.patch('billing.payment_ledger.logger.warning', side_effect=lambda *a, **k: warnings.append(a[0])):
        threads = [threading.Thread(target=deliver, args=(e,)) for e in deliveries]
        [t.start() for t in threads]
        [t.join() for t in threads]
    to_queue = [i for r in returned for i in r]
    check('race: 48 simultaneous deliveries, no errors or ledger warnings', not errors and not warnings,
          (errors, warnings)[:3])
    check('race: only one of 24 invoice deliveries created the pending invoice', to_queue == [inv_race['id']],
          to_queue)
    queue_invoice_verification(to_queue)
    race = Record.objects.get(stripe_session_id=race_id)
    check('race: one checkout row, paid, earliest times kept',
          Record.objects.filter(stripe_session_id=race_id).count() == 1 and race.state == 'paid'
          and int(race.completed_at.timestamp()) == T0 + 500 - 23 and int(race.paid_at.timestamp()) == T0 + 500 - 23,
          (race.state, race.completed_at, race.paid_at))

    # ── Wait for the worker: m1's first lookup times out, its Celery retry 60 s later succeeds ──
    expected = [f'in_{TAG}_m1_first', f'in_{TAG}_m3_marked_paid', f'in_{TAG}_race'] + [
        f'in_{TAG}_load{k}' for k in range(1, 11)]
    finished = wait_for(lambda: Invoice.objects.filter(stripe_invoice_id__in=expected,
                                                       verification=Invoice.VERIFIED).count() == len(expected), 300, 2)
    info['verification_seconds_after_worker_start'] = round(time.time() - worker_started, 1)
    check('worker verified all 13 recoverable invoices', finished,
          dict(Invoice.objects.filter(stripe_invoice_id__in=expected).values_list('stripe_invoice_id', 'verification')))

    # ── A redelivered event and a duplicate task change nothing ──
    settled = len(lookups())
    check('webhook: m1 invoice redelivered -> 200', signed_post(
        hook, 'invoice.paid', invoice('m1_first', f'cus_{TAG}_m1', f'sub_{TAG}_m1', 2500, T0 + 99), T0 + 101,
        event_id=f'evt_redelivered_{TAG}') == 200)
    celery_app.tasks['billing.tasks.verify_launch_invoice'].apply_async((f'in_{TAG}_m1_first',))
    time.sleep(8)
    later = [e[0] for e in lookups()[settled:]]
    check('a redelivered event and a duplicate task make no further Stripe lookup for m1',
          f'in_{TAG}_m1_first' not in later and set(later) <= {LOOKUP_FAILS}, later)
finally:
    worker.terminate()
    try:
        worker.wait(30)
    except subprocess.TimeoutExpired:
        worker.kill()
    worker_log.close()

# ── Each invoice verified once, at its original payment time ──
rows = {p.stripe_invoice_id.replace(TAG + '_', ''): p for p in Invoice.objects.filter(stripe_invoice_id__contains=TAG)}
info['invoice_rows'] = {k: (p.verification, p.amount_paid, p.amount_collected, p.verification_attempts,
                            int(p.paid_at.timestamp()) - T0 if p.paid_at else None) for k, p in rows.items()}
m1_first = rows['in_m1_first']
m1_lookups = lookups(f'in_{TAG}_m1_first')
info['m1_lookup_gap_seconds'] = round(m1_lookups[1][2] - m1_lookups[0][2], 1) if len(m1_lookups) > 1 else None
check('m1: first lookup timed out, the Celery retry verified it; two lookups in all',
      (m1_first.verification, m1_first.amount_collected, m1_first.verification_attempts, len(m1_lookups))
      == ('verified', 2500, 2, 2) and (info['m1_lookup_gap_seconds'] or 0) >= 60,
      (info['invoice_rows']['in_m1_first'], info['m1_lookup_gap_seconds']))
check("m1: counted at Stripe's payment time, not the verification time",
      int(m1_first.paid_at.timestamp()) == T0 + 99 and m1_first.verified_at is not None
      and m1.pk in first_live_payments(ids) and int(first_live_payments(ids)[m1.pk].timestamp()) == T0 + 99,
      (m1_first.paid_at, m1_first.verified_at))
check('marked-paid invoice verified with 0 collected',
      (rows['in_m3_marked_paid'].verification, rows['in_m3_marked_paid'].amount_collected) == ('verified', 0))
check('race invoice: one row, verified once, earliest paid time kept',
      rows['in_race'].verification == 'verified' and len(lookups(f'in_{TAG}_race')) == 1
      and int(rows['in_race'].paid_at.timestamp()) == T0 + 900 - 23)
check('each recovered invoice was looked up exactly once',
      all(len(lookups(f'in_{TAG}_load{k}')) == 1 for k in range(1, 11)),
      {k: len(lookups(f'in_{TAG}_load{k}')) for k in range(1, 11)})
check('the failing lookup stays pending and is never counted',
      rows['in_lookup_fails'].verification == 'pending' and rows['in_lookup_fails'].verification_attempts >= 1,
      info['invoice_rows']['in_lookup_fails'])
check('$0 and Sandbox invoices need no lookup',
      rows['in_m3_trial'].verification == rows['in_sandbox'].verification == 'not_needed'
      and not lookups(f'in_{TAG}_m3_trial') and not lookups(f'in_{TAG}_sandbox'))
check('every Stripe lookup requested amount_paid_off_stripe',
      all(e[1] == ['amount_paid_off_stripe'] for e in lookups()),
      {e[0] for e in lookups() if e[1] != ['amount_paid_off_stripe']})
check('app role wrote checkout rows', Record.objects.filter(stripe_session_id__contains=TAG).count() == 10,
      Record.objects.filter(stripe_session_id__contains=TAG).count())

# ── Cards 20 and 21, through the staff dashboard ──
dash = build_dashboard(cohort, now=timezone.now())
cards = {c['id']: c for g in dash['groups'] for c in g['cards']}
info['card20'], info['card21'] = cards[20]['value'], cards[21]['value']
check('card 20 and 21 are measured', cards[20]['status'] == 'Measured' and cards[21]['status'] == 'Measured')
check('card 20: members\' live sessions only (1 expired of 4 finished, 1 open; Sandbox and outsider excluded)',
      cards[20]['value'].startswith('1/4 (25.0%) expired; 1 still open.'), cards[20]['value'])
check('card 20 and 21 state when tracking began, complete',
      f'Tracked from {started:%Y-%m-%d %H:%M} UTC.' in cards[20]['value']
      and 'Incomplete' not in cards[20]['value'] + cards[21]['value'])
payers = first_live_payments(ids)
info['payers'] = sorted(payers)
check("card 21: 2/4 paid after recovery (m1 membership, m2 product); m3's marked-paid invoice and the outsider never",
      set(payers) == {m1.pk, m2.pk} and cards[21]['value'].startswith('2/4 (50.0%) paid'), cards[21]['value'])
check('card 21: m1 counted once (one verified collected invoice) and its failing invoice disclosed as pending',
      Invoice.objects.filter(stripe_subscription_id=f'sub_{TAG}_m1', verification='verified',
                             amount_collected__gt=0).count() == 1
      and '1 invoice awaiting Stripe verification, not counted yet.' in cards[21]['value'], cards[21]['value'])

staff = User.objects.create_user(f'{TAG}_staff', is_staff=True)
staff.user_permissions.add(Permission.objects.get(codename='view_launchcohort'))
staff = User.objects.get(pk=staff.pk)
viewer = Client()
viewer.force_login(staff)
grant_staff_mfa(viewer, staff)
page = viewer.get(reverse('admin:growth_launch_dashboard', args=[cohort.pk]))
html = page.content.decode()
check('staff dashboard page renders both cards for the app role',
      page.status_code == 200 and cards[20]['value'].split(';')[0] in html and cards[21]['value'].split(';')[0] in html,
      page.status_code)

info['webhook_timings'] = timings
info['benchmark_publishes_kept_out'] = benchmark_publish.call_count
passed = sum(c['ok'] for c in checks)
findings = [c['name'] for c in checks if c['finding'] and not c['ok']]
json.dump({'passed': passed, 'total': len(checks), 'findings': findings, 'info': info, 'checks': checks},
          open(OUT, 'w'), indent=2, default=str)
print(f'NEW PROBE {passed}/{len(checks)}; findings: {findings}', flush=True)
sys.exit(0 if passed == len(checks) else 1)
