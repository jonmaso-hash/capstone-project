"""REHEARSAL ONLY (owner-kit rehearsal). The OLD release e0b4389, inside its own production-named container, as the app
role over TLS, on the schema the owner kit produced: membership checkout creation and the Stripe webhook for
memberships, invoices, expiry and a Zelda product order. Adapted from rehearsal/first_100_pay_pg18/probe_old.py:
rehearsal-network hosts are allowed and the test client speaks HTTPS (DEBUG is off, as in production).

Run: docker exec -w /app -e EXPECT_ROLE=<role> <container> python /kitreh/probes/old_release.py <tag> <out.json>
"""
import hashlib
import hmac
import json
import os
import sys
import time

sys.path.insert(0, os.getcwd())
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
import django  # noqa: E402

django.setup()

import socket  # noqa: E402

_connect = socket.create_connection


def _local_only(address, *args, **kwargs):
    if address[0] not in ('localhost', '127.0.0.1', '::1', 'kit-pg', 'kit-redis'):
        raise OSError(f'rehearsal: outbound network blocked ({address[0]})')
    return _connect(address, *args, **kwargs)


socket.create_connection = _local_only  # libpq (psycopg2) does not use Python sockets
from unittest import mock  # noqa: E402

from django.conf import settings  # noqa: E402
from django.contrib.auth import get_user_model  # noqa: E402
from django.db import connection  # noqa: E402
from django.test import Client  # noqa: E402
from django.urls import reverse  # noqa: E402

from billing.models import Subscription, SubscriptionConsent, ZeldaOrder  # noqa: E402
from matchmaking.models import Application  # noqa: E402
from zelda_api.vector_models import DocumentSource  # noqa: E402

TAG, OUT = sys.argv[1], sys.argv[2]
User = get_user_model()
checks = []


def check(name, ok, detail=''):
    checks.append({'name': name, 'ok': bool(ok), 'detail': str(detail)[:400]})
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:200]}", flush=True)


def scalar(sql):
    with connection.cursor() as k:
        k.execute(sql)
        return k.fetchone()[0]


# DEBUG off, so SECURE_SSL_REDIRECT is on: say HTTPS the way Caddy does in production (SECURE_PROXY_SSL_HEADER).
# A 'wsgi.url_scheme' default is overwritten by the test client on every request.
client = Client(HTTP_X_FORWARDED_PROTO='https')


def post(event_type, obj, livemode=True):
    obj = {'livemode': livemode, **obj}
    payload = json.dumps({'id': f'evt_old_{event_type}_{obj["id"]}', 'object': 'event', 'type': event_type,
                          'api_version': '2026-06-24.dahlia', 'created': int(time.time()), 'livemode': livemode,
                          'data': {'object': obj}})
    ts = int(time.time())
    sig = hmac.new(settings.STRIPE_WEBHOOK_SECRET.encode(), f'{ts}.{payload}'.encode(), hashlib.sha256).hexdigest()
    return client.post(reverse('billing:stripe_webhook'), data=payload, content_type='application/json',
                       HTTP_STRIPE_SIGNATURE=f't={ts},v1={sig}').status_code


check('runs as the app role', scalar('select current_user') == os.environ['EXPECT_ROLE'], scalar('select current_user'))
def ledger():
    # None when the ledger tables do not exist (after the reversal)
    if scalar("select to_regclass('billing_stripecheckoutrecord')") is None:
        return None
    return (scalar('select count(*) from billing_stripecheckoutrecord'),
            scalar('select count(*) from billing_stripeinvoicepayment'))


ledger_before = ledger()

user = User.objects.create_user(f'old_{TAG}_founder', email=f'old_{TAG}@example.invalid')
Application.objects.bulk_create([Application(user=user)])  # no profile signals
user = User.objects.get(pk=user.pk)

# 1. Membership checkout creation (Stripe mocked; the old code's view, consent row and redirect).
session = mock.Mock(id=f'cs_live_old_{TAG}', url='https://checkout.stripe.com/c/old')
with mock.patch('billing.views.verify_membership_price', side_effect=lambda plan, price_id: price_id), \
        mock.patch('billing.views.stripe.checkout.Session.create', return_value=session):
    client.force_login(user)
    response = client.post(reverse('billing:create_checkout_session'), {'agree_to_renewal': 'on'})
check('old checkout redirects to Stripe', response.status_code == 302 and response['Location'] == session.url,
      response.status_code)
check('old checkout stores its consent row',
      SubscriptionConsent.objects.filter(user=user, stripe_checkout_session_id=session.id).exists())

# 2. Webhooks through the old handler.
membership = {'id': session.id, 'object': 'checkout.session', 'mode': 'subscription', 'status': 'complete',
              'payment_status': 'paid', 'amount_total': 2500, 'currency': 'usd', 'customer': f'cus_old_{TAG}',
              'subscription': f'sub_old_{TAG}', 'client_reference_id': str(user.pk),
              'metadata': {'user_id': str(user.pk), 'plan': 'FOUNDER_PREMIUM'}}
check('old webhook: membership completed -> 200', post('checkout.session.completed', membership) == 200)
check('old webhook: subscription is active',
      Subscription.objects.filter(stripe_subscription_id=f'sub_old_{TAG}', status='active', user=user).exists())
invoice = {'id': f'in_old_{TAG}', 'object': 'invoice', 'customer': f'cus_old_{TAG}', 'amount_paid': 2500,
           'currency': 'usd', 'status': 'paid', 'parent': {'subscription_details': {'subscription': f'sub_old_{TAG}'}}}
check('old webhook: invoice.paid -> 200', post('invoice.paid', invoice) == 200)
expired = {**membership, 'id': f'cs_live_old_exp_{TAG}', 'status': 'expired', 'payment_status': 'unpaid'}
check('old webhook: checkout expired -> 200', post('checkout.session.expired', expired) == 200)

doc = DocumentSource.objects.bulk_create([DocumentSource(uploaded_by=user, filename='old.pdf', source_entity='Old Co',
                                                         is_product_input=True)])[0]
order = ZeldaOrder.objects.create(user=user, source_document=doc, product='ic_memo', amount=499,
                                  stripe_session_id=f'cs_live_old_order_{TAG}')
product = {'id': order.stripe_session_id, 'object': 'checkout.session', 'mode': 'payment', 'status': 'complete',
           'payment_status': 'paid', 'amount_total': 499, 'currency': 'usd',
           'metadata': {'purpose': 'zelda_product', 'order_id': str(order.pk), 'user_id': str(user.pk)}}
with mock.patch('billing.tasks.fulfill_zelda_order.delay'):
    check('old webhook: product order completed -> 200', post('checkout.session.completed', product) == 200)
order.refresh_from_db()
check('old webhook: product order is paid', order.status == 'paid' and order.paid_at is not None, order.status)

ledger_after = ledger()
check('old release leaves the new ledger untouched', ledger_after == ledger_before, (ledger_before, ledger_after))

passed = sum(c['ok'] for c in checks)
json.dump({'passed': passed, 'total': len(checks), 'checks': checks}, open(OUT, 'w'), indent=2)
print(f'OLD PROBE {passed}/{len(checks)}', flush=True)
sys.exit(0 if passed == len(checks) else 1)
