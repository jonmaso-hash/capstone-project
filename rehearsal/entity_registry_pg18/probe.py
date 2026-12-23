"""REHEARSAL ONLY. Runs inside one code tree (cwd + PYTHONPATH = that tree) against DATABASE_URL, as whatever role
the URL names. Prints one line `RESULT {json}` last. Works under c6af883 (no entity_registration field) and the
candidate (with it). Stripe is never called: Session.create and the price lookup are patched.

  seed               user + product-input evidence + a ready, paid Entity order with a stored report (old rows)
  render <order>     purchased report, order page and Library as the order's owner
  checkout           a fresh evidence row, then POST /billing/zelda/checkout/ for Entity (Stripe patched)
  insert             a bare ZeldaOrder.objects.create() with no registration (what old code does)
  paused_checkout    (run with ZELDA_ENTITY_PURCHASES_ENABLED=False) fresh evidence, POST Entity checkout: expect the
                     paused refusal, no order row, no Stripe call
  finish             a paid Entity order run through billing.tasks.fulfill_zelda_order (registry lookup patched to a
                     complete report, so no network): expect ready, then the report opens"""
import json
import sys
import uuid
from unittest import mock

import django

django.setup()

from django.contrib.auth import get_user_model  # noqa: E402
from django.db import connection  # noqa: E402
from django.test import Client  # noqa: E402
from django.utils import timezone  # noqa: E402

from billing.models import ZeldaOrder  # noqa: E402
from zelda_api.entity_verification_models import EntityVerificationReport  # noqa: E402
from zelda_api.vector_models import DocumentSource  # noqa: E402

USERNAME = 'rehearsal_founder'
HAS_FIELD = any(f.name == 'entity_registration' for f in ZeldaOrder._meta.fields)
COMPANY = 'Publix Super Markets, Inc.'
LEGACY_ROWS = [
    {'check': 'sec_filer', 'result': 'matches', 'claim': f'Company: {COMPANY}',
     'evidence': 'SEC lists PUBLIX SUPER MARKETS INC (CIK 0000081061).', 'evidence_source': 'SEC EDGAR',
     'source_url': 'https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK=0000081061'},
    {'check': 'sec_capital_raised', 'result': 'not_applicable', 'claim': 'Prior capital raised: not stated',
     'evidence': "No Form D was found in this company's recent SEC filings, so there is no offering to compare.",
     'evidence_source': 'SEC Form D', 'source_url': 'https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK=0000081061'},
]


def out(**kw):
    kw.update(code_has_entity_registration=HAS_FIELD, db_user=_db_user())
    print('RESULT ' + json.dumps(kw, default=str), flush=True)


def _db_user():
    if connection.vendor != 'postgresql':
        return connection.vendor
    try:
        with connection.cursor() as c:
            c.execute('select current_user')
            return c.fetchone()[0]
    except Exception as e:  # noqa: BLE001
        return f'error: {e}'


def stored_registration(order_id):
    """The column as stored, read with SQL so old code (which has no such field) can report it too."""
    with connection.cursor() as c:
        columns = [col.name for col in connection.introspection.get_table_description(c, 'billing_zeldaorder')]
        if 'entity_registration' not in columns:
            return '(column absent)'
        key = uuid.UUID(str(order_id))
        c.execute('select CAST(entity_registration AS TEXT) from billing_zeldaorder where id = %s',
                  [key.hex if connection.vendor == 'sqlite' else str(key)])
        row = c.fetchone()
    return row[0] if row else '(order row not found)'


def user():
    return get_user_model().objects.get(username=USERNAME)


def evidence(u, name='publix.txt'):
    return DocumentSource.objects.create(filename=name, source_entity=COMPANY, uploaded_by=u, is_product_input=True,
                                         raw_text_full=f'{COMPANY} is a Florida corporation.')


def seed():
    u = get_user_model().objects.create_user(USERNAME, email='rehearsal@example.invalid', password=None)
    doc = evidence(u)
    report = EntityVerificationReport.objects.create(document=doc, status='complete', checked_at=timezone.now(),
                                                     findings=LEGACY_ROWS)
    now = timezone.now()
    order = ZeldaOrder.objects.create(user=u, source_document=doc, product='entity', reports=['entity'], amount=999,
                                      status='ready', paid_at=now, finished_at=now, entity_report=report)
    out(ok=True, order=str(order.pk), report=report.pk, document=doc.pk)


def render(order_id):
    c = Client()
    c.force_login(user())
    pages = {}
    for key, path in (('report', f'/billing/zelda/orders/{order_id}/reports/entity/'),
                      ('order_page', f'/billing/zelda/orders/{order_id}/')):
        r = c.get(path, secure=True, follow=False)
        body = r.content.decode('utf-8', 'replace')
        pages[key] = {'status': r.status_code, 'names_company': COMPANY in body or 'PUBLIX' in body,
                      'lists_order': str(order_id) in body or str(order_id).replace('-', '') in body}
    # The Library pages its combined activity (5 entries a page, newest first), so an older order can sit past
    # page 1. Walk every page and record where the order is listed.
    library, page, total_pages = {'status': None, 'names_company': False, 'lists_order': False, 'on_page': None}, 1, 1
    while page <= total_pages and page <= 50:
        r = c.get('/api/v1/zelda/library/', {'page': page}, secure=True, follow=False)
        body = r.content.decode('utf-8', 'replace')
        library['status'] = r.status_code if library['status'] in (None, 200) else library['status']
        if r.status_code != 200:
            break
        total_pages = (r.json().get('pagination') or {}).get('pages') or 1
        if str(order_id) in body and not library['lists_order']:
            library.update(lists_order=True, on_page=page, names_company=COMPANY in body or 'PUBLIX' in body)
        page += 1
    library['pages'] = total_pages
    pages['library'] = library
    ok = (pages['report']['status'] == 200 and pages['report']['names_company']
          and pages['order_page']['status'] == 200 and pages['library']['status'] == 200
          and pages['library']['lists_order'])
    out(ok=ok, pages=pages)


def checkout():
    u = user()
    doc = evidence(u, f'checkout-{uuid.uuid4().hex[:6]}.txt')
    payload = {'product': 'entity', 'reports': ['entity'], 'document_id': doc.pk}
    if HAS_FIELD:
        payload.update(legal_name=COMPANY, jurisdiction='FL', state_file_number='')
    session = {'id': f'cs_test_rehearsal_{uuid.uuid4().hex[:10]}', 'url': 'https://checkout.stripe.com/c/pay/cs_test_rehearsal'}
    c = Client()
    c.force_login(u)
    with mock.patch('billing.zelda_views.stripe_price', return_value='price_rehearsal'), \
            mock.patch('stripe.checkout.Session.create', return_value=session) as create:
        r = c.post('/billing/zelda/checkout/', data=json.dumps(payload), content_type='application/json', secure=True)
    body = r.content.decode('utf-8', 'replace')[:300]
    order = ZeldaOrder.objects.filter(source_document=doc).first()
    ok = r.status_code == 200 and order is not None and order.status == 'awaiting_payment' and create.call_count == 1
    out(ok=ok, status=r.status_code, body=body, stripe_create_calls=create.call_count,
        order=str(order.pk) if order else None, order_status=order.status if order else None,
        stored_entity_registration=stored_registration(order.pk) if order else None)


def paused_checkout():
    from django.conf import settings
    u = user()
    doc = evidence(u, f'paused-{uuid.uuid4().hex[:6]}.txt')
    payload = {'product': 'entity', 'reports': ['entity'], 'document_id': doc.pk}
    if HAS_FIELD:
        payload.update(legal_name=COMPANY, jurisdiction='FL', state_file_number='')
    c = Client()
    c.force_login(u)
    with mock.patch('billing.zelda_views.stripe_price', return_value='price_rehearsal') as price, \
            mock.patch('stripe.checkout.Session.create') as create, \
            mock.patch('stripe.checkout.Session.retrieve') as retrieve:
        r = c.post('/billing/zelda/checkout/', data=json.dumps(payload), content_type='application/json', secure=True)
    body = r.json() if r.headers.get('Content-Type', '').startswith('application/json') else {}
    orders = ZeldaOrder.objects.filter(source_document=doc).count()
    stripe_calls = price.call_count + create.call_count + retrieve.call_count
    ok = (settings.ZELDA_ENTITY_PURCHASES_ENABLED is False and r.status_code == 403 and body.get('coming_soon') is True
          and 'New Entity Integrity Report purchases are paused' in body.get('error', '') and orders == 0 and stripe_calls == 0)
    out(ok=ok, status=r.status_code, error=body.get('error'), orders_for_evidence=orders, stripe_calls=stripe_calls,
        switch=settings.ZELDA_ENTITY_PURCHASES_ENABLED)


def finish():
    from django.conf import settings
    from billing.tasks import fulfill_zelda_order
    u = user()
    doc = evidence(u, f'finish-{uuid.uuid4().hex[:6]}.txt')
    extra = {'entity_registration': {'legal_name': COMPANY, 'jurisdiction': 'FL', 'state_file_number': ''}} if HAS_FIELD else {}
    order = ZeldaOrder.objects.create(user=u, source_document=doc, product='entity', reports=['entity'], amount=999,
                                      status='paid', paid_at=timezone.now(), stripe_session_id=f'cs_rehearsal_{uuid.uuid4().hex[:8]}',
                                      **extra)

    def build(document, *args, **kwargs):
        return EntityVerificationReport.objects.create(document=document, status='complete', checked_at=timezone.now(),
                                                       findings=LEGACY_ROWS)

    with mock.patch('zelda_api.entity_verification.build_document_identity_report', side_effect=build) as built:
        fulfill_zelda_order(str(order.pk))
    order.refresh_from_db()
    c = Client()
    c.force_login(u)
    r = c.get(f'/billing/zelda/orders/{order.pk}/reports/entity/', secure=True)
    ok = order.status == 'ready' and built.call_count == 1 and r.status_code == 200
    out(ok=ok, order=str(order.pk), order_status=order.status, report_status=r.status_code,
        switch=settings.ZELDA_ENTITY_PURCHASES_ENABLED)


def insert():
    u = user()
    try:
        o = ZeldaOrder.objects.create(user=u, source_document=evidence(u, 'insert.txt'), product='entity',
                                      reports=['entity'], amount=999)
        out(ok=True, order=str(o.pk), stored_entity_registration=stored_registration(o.pk))
    except Exception as e:  # noqa: BLE001
        out(ok=False, error=f'{type(e).__name__}: {str(e).strip()[:300]}')


if __name__ == '__main__':
    cmd, args = sys.argv[1], sys.argv[2:]
    try:
        {'seed': seed, 'render': render, 'checkout': checkout, 'insert': insert,
         'paused_checkout': paused_checkout, 'finish': finish}[cmd](*args)
    except Exception as e:  # noqa: BLE001
        out(ok=False, error=f'{type(e).__name__}: {str(e).strip()[:400]}')
