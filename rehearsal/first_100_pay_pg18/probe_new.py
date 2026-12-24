"""REHEARSAL ONLY. The CANDIDATE (7d27239) on the upgraded schema, as the app role: open a membership Checkout through
the real view, record Checkout and invoice events through the signed webhook, race duplicate and out-of-order
deliveries on PostgreSQL row locks, then read cards 20 and 21 through the staff dashboard.

Run: python probe_new.py <tag> <out.json>   (cwd = candidate tree, DATABASE_URL = app role, EXPECT_ROLE set)
"""
import hashlib
import hmac
import json
import os
import sys
import threading
import time
from datetime import timedelta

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
from django.conf import settings  # noqa: E402
from django.contrib.auth import get_user_model  # noqa: E402
from django.contrib.auth.models import Permission  # noqa: E402
from django.db import connection  # noqa: E402
from django.test import Client  # noqa: E402
from django.urls import reverse  # noqa: E402
from django.utils import timezone  # noqa: E402

from accounts.mfa_test_support import grant_staff_mfa  # noqa: E402
from billing.models import StripeCheckoutRecord as Record, StripeInvoicePayment, Subscription, ZeldaOrder  # noqa: E402
from billing.payment_ledger import first_live_payments, record_stripe_event, tracking_started_at  # noqa: E402
from growth.cohort_metrics import build_dashboard  # noqa: E402
from growth.cohort_tracking import enroll  # noqa: E402
from growth.models import LaunchCohort  # noqa: E402
from matchmaking.models import Application  # noqa: E402
from zelda_api.vector_models import DocumentSource  # noqa: E402

TAG, OUT = sys.argv[1], sys.argv[2]
User = get_user_model()
checks, info = [], {}
T0 = int(time.time()) + 60  # every Stripe event time is after every member's signup


def check(name, ok, detail='', finding=False):
    checks.append({'name': name, 'ok': bool(ok), 'detail': str(detail)[:600], 'finding': finding})
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:240]}", flush=True)


def scalar(sql, params=None):
    with connection.cursor() as k:
        k.execute(sql, params)
        return k.fetchone()[0]


def signed_post(client, event_type, obj, created, livemode=True, event_id=None):
    payload = json.dumps({'id': event_id or f'evt_{event_type}_{obj["id"]}_{created}', 'object': 'event',
                          'type': event_type, 'api_version': '2026-06-24.dahlia', 'created': created,
                          'livemode': livemode, 'data': {'object': {'livemode': livemode, **obj}}})
    ts = int(time.time())
    sig = hmac.new(settings.STRIPE_WEBHOOK_SECRET.encode(), f'{ts}.{payload}'.encode(), hashlib.sha256).hexdigest()
    return client.post(reverse('billing:stripe_webhook'), data=payload, content_type='application/json',
                       HTTP_STRIPE_SIGNATURE=f't={ts},v1={sig}').status_code


# Stripe's invoice lookup, mocked for the whole probe. What Stripe would return with amount_paid_off_stripe expanded:
# the marked-paid invoice was paid entirely outside Stripe; the "fails" invoice cannot be looked up.
STRIPE_INVOICES = {
    f'in_{TAG}_m1_first': {'amount_paid': 2500, 'amount_paid_off_stripe': 0},
    f'in_{TAG}_m3_marked_paid': {'amount_paid': 2500, 'amount_paid_off_stripe': 2500},
    f'in_{TAG}_race': {'amount_paid': 1200, 'amount_paid_off_stripe': 0},
}
LOOKUP_FAILS = f'in_{TAG}_lookup_fails'
lookups = []  # (invoice id, kwargs) for every call


def invoice_lookup(invoice_id, **kwargs):
    lookups.append((invoice_id, kwargs))
    if invoice_id not in STRIPE_INVOICES:
        raise stripe.error.APIConnectionError('rehearsal: Stripe unreachable')
    return stripe.Invoice.construct_from({'id': invoice_id, 'object': 'invoice', 'livemode': True,
                                          **STRIPE_INVOICES[invoice_id]}, 'sk_rehearsal')


mock.patch('billing.payment_ledger.stripe.Invoice.retrieve', side_effect=invoice_lookup).start()


def member(name, joined):
    user = User.objects.create_user(f'{TAG}_{name}', email=f'{TAG}_{name}@example.invalid')
    User.objects.filter(pk=user.pk).update(date_joined=joined)
    Application.objects.bulk_create([Application(user=user)])  # no profile signals
    return User.objects.get(pk=user.pk)


role = scalar('select current_user')
check('runs as the app role', role == os.environ['EXPECT_ROLE'], role)
check('app role cannot create tables in public',
      scalar("select has_schema_privilege(current_user, 'public', 'CREATE')") is False)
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

hook = Client()

# ── m1: membership Checkout opened through the real view, then paid, then its first invoice ──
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
check('billing still activates m1', Subscription.objects.filter(user=m1, status='active').exists())
invoice_m1 = {'id': f'in_{TAG}_m1_first', 'object': 'invoice', 'customer': f'cus_{TAG}_m1', 'status': 'paid',
              'amount_due': 2500, 'amount_paid': 2500, 'currency': 'usd', 'billing_reason': 'subscription_create',
              'status_transitions': {'paid_at': T0 + 99},
              'parent': {'subscription_details': {'subscription': f'sub_{TAG}_m1'}}}
check('webhook: m1 invoice.paid -> 200', signed_post(hook, 'invoice.paid', invoice_m1, T0 + 101) == 200)

# ── m2: an expired live session, then a paid product order ──
expired_m2 = {'id': f'cs_live_{TAG}_m2_abandoned', 'object': 'checkout.session', 'mode': 'subscription',
              'status': 'expired', 'payment_status': 'unpaid', 'amount_total': 2500, 'currency': 'usd',
              'created': T0 - 86400, 'expires_at': T0, 'metadata': {'user_id': str(m2.pk), 'plan': 'FOUNDER_PREMIUM'}}
check('webhook: m2 expired -> 200', signed_post(hook, 'checkout.session.expired', expired_m2, T0 + 1) == 200)
doc = DocumentSource.objects.bulk_create([DocumentSource(uploaded_by=m2, filename='r.pdf', source_entity='R')])[0]
order = ZeldaOrder.objects.create(user=m2, source_document=doc, product='ic_memo', amount=499,
                                  stripe_session_id=f'cs_live_{TAG}_m2_order')
product = {'id': order.stripe_session_id, 'object': 'checkout.session', 'mode': 'payment', 'status': 'complete',
           'payment_status': 'paid', 'amount_total': 499, 'currency': 'usd', 'created': T0 + 3000,
           'metadata': {'purpose': 'zelda_product', 'order_id': str(order.pk), 'user_id': str(m2.pk)}}
with mock.patch('billing.tasks.fulfill_zelda_order.delay'):
    check('webhook: m2 product order -> 200', signed_post(hook, 'checkout.session.completed', product, T0 + 3600) == 200)
order.refresh_from_db()
check('billing still marks the m2 order paid', order.status == 'paid', order.status)

# ── m3: a $0 trial, then an invoice the owner MARKED PAID outside Stripe ──
trial = {'id': f'cs_live_{TAG}_m3', 'object': 'checkout.session', 'mode': 'subscription', 'status': 'complete',
         'payment_status': 'no_payment_required', 'amount_total': 0, 'currency': 'usd', 'customer': f'cus_{TAG}_m3',
         'subscription': f'sub_{TAG}_m3', 'created': T0 - 10, 'metadata': {'user_id': str(m3.pk), 'plan': 'FOUNDER_PREMIUM'}}
check('webhook: m3 $0 trial completed -> 200', signed_post(hook, 'checkout.session.completed', trial, T0 + 5) == 200)
zero = {'id': f'in_{TAG}_m3_trial', 'object': 'invoice', 'customer': f'cus_{TAG}_m3', 'status': 'paid',
        'amount_due': 0, 'amount_paid': 0, 'currency': 'usd', 'billing_reason': 'subscription_create',
        'status_transitions': {'paid_at': T0 + 5}, 'parent': {'subscription_details': {'subscription': f'sub_{TAG}_m3'}}}
check('webhook: m3 $0 invoice -> 200', signed_post(hook, 'invoice.paid', zero, T0 + 6) == 200)
# What Stripe sends (API 2025-03-31 and later) when an invoice is marked paid out of band: invoice.paid, with
# amount_paid including the out-of-band amount. `payments` and `amount_paid_off_stripe` are not in event payloads.
out_of_band = {'id': f'in_{TAG}_m3_marked_paid', 'object': 'invoice', 'customer': f'cus_{TAG}_m3', 'status': 'paid',
               'amount_due': 2500, 'amount_paid': 2500, 'amount_remaining': 0, 'attempted': False, 'currency': 'usd',
               'billing_reason': 'subscription_cycle', 'status_transitions': {'paid_at': T0 + 7200},
               'parent': {'subscription_details': {'subscription': f'sub_{TAG}_m3'}}}
check('webhook: m3 marked-paid invoice -> 200', signed_post(hook, 'invoice.paid', out_of_band, T0 + 7201) == 200)

# ── m4: a Sandbox session (expired) and a live session still open ──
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

# ── outsider: live sessions that must never reach the cohort's cards ──
for suffix, event_type, status, pay in (('gone', 'checkout.session.expired', 'expired', 'unpaid'),
                                        ('paid', 'checkout.session.completed', 'complete', 'paid')):
    check(f'webhook: outsider {suffix} -> 200', signed_post(hook, event_type, {
        'id': f'cs_live_{TAG}_out_{suffix}', 'object': 'checkout.session', 'mode': 'payment', 'status': status,
        'payment_status': pay, 'amount_total': 900, 'currency': 'usd',
        'metadata': {'user_id': str(outsider.pk)}}, T0 + 50) == 200)

# ── Invoices whose lookup fails, and a Sandbox invoice (no lookup) ──
billing_subscriptions = Subscription.objects.count()
check('webhook: invoice whose Stripe lookup fails -> 200', signed_post(hook, 'invoice.paid', {
    'id': LOOKUP_FAILS, 'object': 'invoice', 'customer': f'cus_{TAG}_m1', 'status': 'paid', 'amount_paid': 2500,
    'currency': 'usd', 'parent': {'subscription_details': {'subscription': f'sub_{TAG}_m1'}}}, T0 + 60) == 200)
check('webhook: Sandbox invoice -> 200', signed_post(hook, 'invoice.paid', {
    'id': f'in_{TAG}_sandbox', 'object': 'invoice', 'customer': f'cus_{TAG}_m1', 'status': 'paid', 'amount_paid': 900,
    'currency': 'usd', 'parent': {'subscription_details': {'subscription': f'sub_{TAG}_m1'}}}, T0 + 61,
    livemode=False) == 200)
check('a failed lookup leaves billing unchanged', Subscription.objects.count() == billing_subscriptions
      and Subscription.objects.filter(user=m1, status='active').exists())

EXPAND = {'expand': ['amount_paid_off_stripe']}
info['lookups_before_race'] = [(i.replace(TAG + '_', ''), k) for i, k in lookups]
check('lookup: one per positive live invoice, each requesting amount_paid_off_stripe',
      lookups == [(f'in_{TAG}_m1_first', EXPAND), (f'in_{TAG}_m3_marked_paid', EXPAND), (LOOKUP_FAILS, EXPAND)],
      info['lookups_before_race'])
check('lookup: none for the $0 trial invoice or the Sandbox invoice',
      not any(i in (f'in_{TAG}_m3_trial', f'in_{TAG}_sandbox') for i, _ in lookups))
rows = {p.stripe_invoice_id.replace(TAG + '_', ''): (p.amount_paid, p.livemode)
        for p in StripeInvoicePayment.objects.filter(stripe_invoice_id__contains=TAG)}
info['invoice_rows'] = rows
check('app role wrote invoice rows: Stripe-collected amounts, failed lookup not recorded',
      rows == {'in_m1_first': (2500, True), 'in_m3_trial': (0, True), 'in_m3_marked_paid': (0, True),
               'in_sandbox': (900, False)}, rows)
check('app role wrote checkout rows', Record.objects.filter(stripe_session_id__contains=TAG).count() == 8,
      Record.objects.filter(stripe_session_id__contains=TAG).count())

# ── Duplicate and out-of-order deliveries racing on PostgreSQL row locks ──
race_id = f'cs_live_{TAG}_race'
race_session = {'id': race_id, 'object': 'checkout.session', 'livemode': True, 'mode': 'payment', 'amount_total': 700,
                'currency': 'usd', 'metadata': {'user_id': str(outsider.pk)}}
deliveries = []
for i in range(24):
    kind = ('checkout.session.completed', 'checkout.session.async_payment_succeeded')[i % 2]
    deliveries.append({'type': kind, 'created': T0 + 500 - i, 'livemode': True, 'data': {'object': {
        **race_session, 'status': 'complete', 'payment_status': 'paid' if kind.endswith('succeeded') else 'unpaid'}}})
inv_race = {'id': f'in_{TAG}_race', 'object': 'invoice', 'livemode': True, 'customer': 'cus_race', 'amount_paid': 1200,
            'currency': 'usd', 'status_transitions': {}}
deliveries += [{'type': 'invoice.paid', 'created': T0 + 900 - i, 'livemode': True, 'data': {'object': inv_race}}
               for i in range(24)]
gate, errors = threading.Barrier(len(deliveries)), []


def deliver(event):
    try:
        gate.wait()
        record_stripe_event(event)
    except Exception as exc:  # noqa: BLE001
        errors.append(repr(exc))
    finally:
        connection.close()


warnings = []
with mock.patch('billing.payment_ledger.logger.warning', side_effect=lambda *a, **k: warnings.append(a[0])):
    threads = [threading.Thread(target=deliver, args=(e,)) for e in deliveries]
    [t.start() for t in threads]
    [t.join() for t in threads]
race = Record.objects.get(stripe_session_id=race_id)
inv = StripeInvoicePayment.objects.filter(stripe_invoice_id=inv_race['id'])
check('race: 48 simultaneous deliveries, no errors or ledger warnings', not errors and not warnings, (errors, warnings)[:3])
check('race: one checkout row, paid, earliest times kept',
      Record.objects.filter(stripe_session_id=race_id).count() == 1 and race.state == 'paid'
      and int(race.completed_at.timestamp()) == T0 + 500 - 23 and int(race.paid_at.timestamp()) == T0 + 500 - 23,
      (race.state, race.completed_at, race.paid_at))
check('race: one invoice row, earliest paid time kept',
      inv.count() == 1 and int(inv.get().paid_at.timestamp()) == T0 + 900 - 23, [p.paid_at for p in inv])
race_lookups = [k for i, k in lookups if i == inv_race['id']]
check('race: every invoice delivery looked up with amount_paid_off_stripe; Stripe-collected amount stored',
      len(race_lookups) == 24 and all(k == EXPAND for k in race_lookups) and inv.get().amount_paid == 1200,
      (len(race_lookups), inv.get().amount_paid))

# ── Cards 20 and 21, through the staff dashboard ──
now = timezone.now()
dash = build_dashboard(cohort, now=now)
cards = {c['id']: c for g in dash['groups'] for c in g['cards']}
info['card20'], info['card21'] = cards[20]['value'], cards[21]['value']
check('card 20 and 21 are measured', cards[20]['status'] == 'Measured' and cards[21]['status'] == 'Measured')
check('card 20: members\' live sessions only (1 expired of 4 finished, 1 open; Sandbox and outsider excluded)',
      cards[20]['value'].startswith('1/4 (25.0%) expired; 1 still open.'), cards[20]['value'])
check('card 20 and 21 state when tracking began, complete', f'Tracked from {started:%Y-%m-%d %H:%M} UTC.' in cards[20]['value']
      and 'Incomplete' not in cards[20]['value'] + cards[21]['value'])
payers = set(first_live_payments(ids))
info['payers'] = sorted(payers)
check("card 21: members' Stripe-collected payments count (m1 membership, m2 product); outsider never counted",
      {m1.pk, m2.pk} <= payers and outsider.pk not in payers, (sorted(payers), m1.pk, m2.pk, outsider.pk))
check("card 21: m3's invoice marked paid outside Stripe is not counted as a payment",
      m3.pk not in payers and cards[21]['value'].startswith('2/4 (50.0%) paid'), cards[21]['value'])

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

passed = sum(c['ok'] for c in checks)
findings = [c['name'] for c in checks if c['finding'] and not c['ok']]
json.dump({'passed': passed, 'total': len(checks), 'findings': findings, 'info': info, 'checks': checks},
          open(OUT, 'w'), indent=2, default=str)
print(f'NEW PROBE {passed}/{len(checks)}; findings: {findings}', flush=True)
sys.exit(0 if passed == len(checks) else 1)
