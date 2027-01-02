"""Zelda launch availability: Entity Integrity on sale, six products Coming Soon.

Covers the server-side block for every purchase entry point and role, what
stays available to people who already paid, the Zelda 2.0 release opt-in, and
what the panel, navigation, pricing and order pages show.
"""
import json
import re
from contextlib import contextmanager
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import transaction
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from billing.models import (
    TruthDeltaCreditPurchase, TruthDeltaCreditWallet, ZeldaOrder, ZeldaReleaseOptIn,
)
from billing.zelda_catalog import (
    COMING_SOON_PRODUCTS, PRODUCTS, catalog, catalog_with_purchase_state, diligence_catalog, is_coming_soon,
)
from matchmaking.models import Application, BuyerApplication, InvestorApplication, SellerApplication
from zelda_api.vector_models import DocumentSource

User = get_user_model()
SIX = {'valuation', 'intelligence_memo', 'ic_memo', 'truth_delta', 'three_pack', 'complete_bundle'}
FAKE_STRIPE = dict(STRIPE_SECRET_KEY='sk_test_launch_only', STRIPE_WEBHOOK_SECRET='whsec_launch_only',
                   STRIPE_VALUATION_REPORT_PRICE_ID='price_val_report', STRIPE_VALUATION_OVERAGE_PRICE_ID='price_val_over',
                   STRIPE_VALUATION_FIRM_OVERAGE_PRICE_ID='price_val_firm')
# Every class states the release flags it asserts against. The launch configuration keeps all six
# products Coming soon; the release configuration opens the standalone IC Memo only.
LAUNCH_DEFAULTS = dict(ZELDA_IC_MEMO_ENABLED=False, ZELDA_VALUATION_ENABLED=False)
QA_RELEASE = dict(ZELDA_IC_MEMO_ENABLED=True, RELEASE_SHA='a' * 40)


def ready_ic_memo_worker(hostname='celery@qa'):
    """A fresh, passing readiness row for QA_RELEASE's release: the workers side of the IC Memo gate."""
    from zelda_api.readiness_models import IcMemoWorkerReadiness
    now = timezone.now()
    return IcMemoWorkerReadiness.objects.create(
        hostname=hostname, release_sha='a' * 40, renderer_enabled=True, self_test_passed=True,
        consumes_ic_memo_queue=True, census=[hostname], census_ok=True, started_at=now, recorded_at=now)


def make_role(user, role):
    if role == 'founder':
        Application.objects.create(user=user, company_name='LaunchCo', founder_name='F', email=f'{user.username}@ex.com',
                                   description='A company.', sector='SaaS', stage='Seed')
    elif role == 'seller':
        SellerApplication.objects.create(user=user, seller_name='S', company_name='LaunchSell', email=f'{user.username}@ex.com',
                                         description='A business.')
    elif role == 'investor':
        InvestorApplication.objects.create(user=user, full_name='I', company_name='LaunchCap', email=f'{user.username}@ex.com',
                                           investment_focus='SaaS', investment_stage='Seed')
    elif role == 'buyer':
        BuyerApplication.objects.create(user=user, full_name='B', company_name='LaunchAcq', email=f'{user.username}@ex.com')
    return user


class Base(TestCase):
    def setUp(self):
        from matchmaking.tests import _mock_embedding_generation
        _mock_embedding_generation(self)
        cache.clear()
        self.addCleanup(cache.clear)

    def user(self, role, name=None):
        user = User.objects.create_user(name or f'launch_{role}', email=f'{name or role}@example.com', password='x')
        return make_role(user, role)

    def evidence(self, user):
        return DocumentSource.objects.create(
            uploaded_by=user, source_entity='Evidence Example Inc', filename='evidence.txt',
            raw_text_full='Company-provided evidence describing the business and its market. ' * 20,
            is_external_subject=True, is_product_input=True,
        )

    @contextmanager
    def isolated(self, **params):
        """A subtest in its own savepoint: a request that breaks the transaction fails only this subtest."""
        with self.subTest(**params), transaction.atomic():
            yield

    def checkout(self, product, document, reports=()):
        data = {'product': product, 'document_id': document.id, 'reports': list(reports)}
        if product == 'entity':
            data.update(legal_name=document.source_entity, jurisdiction='DE')
        return self.client.post(reverse('billing:zelda_checkout'), json.dumps(data),
                                content_type='application/json')


@override_settings(**LAUNCH_DEFAULTS)
class CatalogFlagsTests(TestCase):
    def test_exactly_the_six_products_and_their_diligence_twins_are_coming_soon(self):
        self.assertEqual({k for k in PRODUCTS if is_coming_soon(k)}, SIX)
        self.assertFalse(is_coming_soon('entity'))
        self.assertEqual(COMING_SOON_PRODUCTS, SIX | {'truth_delta_diligence', 'truth_delta_credit_pack'})
        self.assertEqual({p['key']: p['coming_soon'] for p in catalog()}, {k: k in SIX for k in PRODUCTS})
        self.assertTrue(all(p['coming_soon'] for p in diligence_catalog()))
        # Prices are untouched; only availability changes.
        self.assertEqual({p['key']: p['amount'] for p in catalog()}['entity'], PRODUCTS['entity'][1])


@override_settings(**FAKE_STRIPE, **LAUNCH_DEFAULTS)
class ServerBlockTests(Base):
    def test_founder_and_seller_cannot_start_any_of_the_six_and_nothing_is_written(self):
        for role in ('founder', 'seller'):
            user = self.user(role); self.client.force_login(user); doc = self.evidence(user)
            for product in sorted(SIX):
                reports = ['entity', 'ic_memo', 'intelligence_memo'] if product == 'three_pack' else []
                with self.isolated(role=role, product=product), \
                        mock.patch('stripe.checkout.Session.create') as create, \
                        mock.patch('billing.zelda_views.stripe_price') as price:
                    response = self.checkout(product, doc, reports)
                    self.assertEqual(response.status_code, 403)
                    body = response.json()
                    self.assertTrue(body['coming_soon'])
                    self.assertIn('coming soon with Zelda 2.0', body['error'])
                    self.assertIn('Nothing was charged', body['error'])
                    create.assert_not_called(); price.assert_not_called()
                    # Checked inside the savepoint, before it is rolled back.
                    self.assertFalse(ZeldaOrder.objects.filter(user=user).exists())

    @override_settings(ZELDA_VALUATION_ENABLED=True)
    def test_valuation_release_opens_only_the_standalone_catalog_checkout(self):
        user = self.user('founder')
        self.client.force_login(user)
        doc = self.evidence(user)
        self.assertEqual({key for key in PRODUCTS if is_coming_soon(key)}, SIX - {'valuation'})
        products = self.client.get(reverse('billing:zelda_catalog')).json()['products']
        valuation = next(product for product in products if product['key'] == 'valuation')
        self.assertFalse(valuation['coming_soon'])
        self.assertEqual(valuation['amount'], 99)
        with mock.patch('billing.zelda_views.stripe_price', return_value='price_valuation') as price, \
                mock.patch('stripe.checkout.Session.create', return_value={
                    'id': 'cs_valuation_release', 'url': 'https://checkout.stripe.com/c/valuation',
                }) as create:
            response = self.checkout('valuation', doc)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()['checkout_url'], 'https://checkout.stripe.com/c/valuation')
            price.assert_called_once_with('valuation')
            self.assertEqual(create.call_args.kwargs['line_items'], [{'price': 'price_valuation', 'quantity': 1}])
            order = ZeldaOrder.objects.get(user=user)
            self.assertEqual((order.product, order.reports, order.amount), ('valuation', ['valuation'], 99))
            preview = DocumentSource.objects.create(
                uploaded_by=user, source_entity='Preview Example', filename='preview.txt',
                raw_text_full='Preview evidence. ' * 30, document_type='business_valuation',
            )
            response = self.client.post(
                reverse('billing:create_valuation_purchase_checkout_session'),
                {'document_id': preview.pk}, follow=True,
            )
            self.assertIn('coming soon', ' '.join(str(m) for m in response.context['messages']).lower())
            create.assert_called_once()

    def test_entity_checkout_still_opens_for_founder_and_seller(self):
        for role in ('founder', 'seller'):
            user = self.user(role); self.client.force_login(user); doc = self.evidence(user)
            with self.isolated(role=role), \
                    mock.patch('billing.zelda_views.stripe_price', return_value='price_entity') as price, \
                    mock.patch('stripe.checkout.Session.create', return_value={'id': f'cs_{role}', 'url': f'https://checkout.stripe.com/c/{role}'}) as create:
                response = self.checkout('entity', doc)
                self.assertEqual(response.json(), {'checkout_url': f'https://checkout.stripe.com/c/{role}'})
                price.assert_called_once_with('entity'); create.assert_called_once()
                self.assertEqual(ZeldaOrder.objects.get(user=user).amount, PRODUCTS['entity'][1])

    def test_investor_and_buyer_cannot_buy_truth_delta_or_credit_packs(self):
        for role in ('investor', 'buyer'):
            user = self.user(role); self.client.force_login(user); doc = self.evidence(user)
            with self.isolated(role=role), mock.patch('stripe.checkout.Session.create') as create, \
                    mock.patch('stripe.checkout.Session.retrieve') as retrieve:
                self.assertEqual(self.checkout('truth_delta_diligence', doc).status_code, 403)
                pack = self.client.post(reverse('billing:truth_delta_credit_pack_checkout'))
                self.assertEqual(pack.status_code, 403)
                self.assertTrue(pack.json()['coming_soon'])
                create.assert_not_called(); retrieve.assert_not_called()
                self.assertFalse(ZeldaOrder.objects.filter(user=user).exists())
                self.assertFalse(TruthDeltaCreditPurchase.objects.filter(user=user).exists())

    def test_credit_pack_paid_in_stripe_is_still_recorded_but_an_open_one_is_not_reopened(self):
        user = self.user('investor'); self.client.force_login(user)
        purchase = TruthDeltaCreditPurchase.objects.create(user=user, amount=2500, stripe_session_id='cs_pack_old')
        open_session = {'id': 'cs_pack_old', 'status': 'open', 'payment_status': 'unpaid', 'url': 'https://checkout.stripe.com/c/old'}
        with mock.patch('stripe.checkout.Session.retrieve', return_value=open_session), \
                mock.patch('stripe.checkout.Session.create') as create:
            response = self.client.post(reverse('billing:truth_delta_credit_pack_checkout'))
        self.assertEqual(response.status_code, 403)
        self.assertNotIn('checkout_url', response.json())
        create.assert_not_called()
        paid = {'id': 'cs_pack_old', 'status': 'complete', 'payment_status': 'paid', 'mode': 'payment',
                'currency': 'usd', 'amount_total': 2500,
                'metadata': {'purpose': 'truth_delta_credit_pack', 'credit_purchase_id': str(purchase.id), 'user_id': str(user.id)}}
        with mock.patch('stripe.checkout.Session.retrieve', return_value=paid):
            response = self.client.post(reverse('billing:truth_delta_credit_pack_checkout'))
        self.assertEqual(response.json().get('credit_balance'), 3)

    def test_existing_credits_can_still_be_redeemed(self):
        user = self.user('buyer'); self.client.force_login(user); doc = self.evidence(user)
        TruthDeltaCreditWallet.objects.create(user=user, balance=2)
        with mock.patch('billing.tasks.fulfill_zelda_order.delay') as fulfill:
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post(reverse('billing:truth_delta_credit_redeem'),
                                            json.dumps({'document_id': doc.id}), content_type='application/json')
        self.assertEqual(response.status_code, 200)
        order = ZeldaOrder.objects.get(user=user)
        self.assertEqual((order.product, order.status, order.amount), ('truth_delta_diligence', 'paid', 0))
        fulfill.assert_called_once_with(str(order.id))
        self.assertEqual(order.public_web_context, {})
        self.assertEqual(TruthDeltaCreditWallet.objects.get(user=user).balance, 1)

    def test_credit_redemption_includes_web_sources_for_a_selected_sec_company(self):
        from django.core import signing

        user = self.user('buyer')
        self.client.force_login(user)
        token = signing.dumps({'name': 'Apple Inc.', 'cik': '0000320193'}, salt='zelda-company-selection')
        with mock.patch('zelda_api.sec_identity.company_record', return_value={'name': 'Apple Inc.'}):
            intake = self.client.post(reverse('billing:zelda_intake'), {'subject_token': token})
        self.assertEqual(intake.status_code, 201)
        evidence = intake.json()
        self.assertTrue(evidence['public_web_by_default'])
        TruthDeltaCreditWallet.objects.create(user=user, balance=1)

        with mock.patch('billing.tasks.fulfill_zelda_order.delay') as fulfill:
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post(
                    reverse('billing:truth_delta_credit_redeem'), {'document_id': evidence['document_id']},
                    content_type='application/json',
                )

        self.assertEqual(response.status_code, 200)
        order = ZeldaOrder.objects.get(user=user)
        self.assertEqual(order.public_web_context, {'status': 'requested'})
        fulfill.assert_called_once_with(str(order.id))

    @override_settings(ZELDA_COMPANYENRICH_REPORTS_ENABLED=True, ZELDA_CORESIGNAL_REPORTS_ENABLED=True)
    def test_redeemed_credit_records_provider_notices_and_normalized_domain(self):
        from .company_context import CORESIGNAL_NOTICE_VERSION, TERMS_VERSION

        user = self.user('buyer')
        self.client.force_login(user)
        document = self.evidence(user)
        TruthDeltaCreditWallet.objects.create(user=user, balance=1)
        with mock.patch('billing.tasks.fulfill_zelda_order.delay') as fulfill:
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post(reverse('billing:truth_delta_credit_redeem'), {
                    'document_id': document.pk,
                    'public_web': True,
                    'companyenrich_terms': TERMS_VERSION,
                    'coresignal_notice': CORESIGNAL_NOTICE_VERSION,
                    'company_website': 'https://www.acme.com/company?campaign=x',
                }, content_type='application/json')

        self.assertEqual(response.status_code, 200)
        order = ZeldaOrder.objects.get(user=user)
        self.assertEqual(order.public_web_context['companyenrich'], {
            'status': 'requested', 'domain': 'acme.com', 'terms': TERMS_VERSION,
        })
        self.assertEqual(order.public_web_context['coresignal'], {
            'status': 'requested', 'domain': 'acme.com', 'terms': CORESIGNAL_NOTICE_VERSION,
        })
        fulfill.assert_called_once_with(str(order.id))

    def test_preview_valuation_unlock_checkout_is_blocked(self):
        user = self.user('founder'); self.client.force_login(user)
        doc = DocumentSource.objects.create(uploaded_by=user, source_entity='Unlock Co', filename='v.txt',
                                            raw_text_full='x' * 400, document_type='business_valuation')
        with mock.patch('stripe.checkout.Session.create') as create:
            response = self.client.post(reverse('billing:create_valuation_purchase_checkout_session'),
                                        {'document_id': doc.id}, follow=True)
        create.assert_not_called()
        self.assertIn('coming soon with Zelda 2.0', ' '.join(str(m) for m in response.context['messages']))

    def test_unpaid_order_with_open_session_cannot_continue_to_checkout(self):
        user = self.user('founder'); self.client.force_login(user); doc = self.evidence(user)
        ZeldaOrder.objects.create(user=user, source_document=doc, product='ic_memo', reports=['ic_memo'], amount=499,
                                  stripe_session_id='cs_open_before_launch', checkout_url='https://checkout.stripe.com/c/x')
        with mock.patch('stripe.checkout.Session.retrieve') as retrieve, mock.patch('stripe.checkout.Session.create') as create:
            response = self.checkout('ic_memo', doc)
        self.assertEqual(response.status_code, 403)
        self.assertNotIn('checkout_url', response.json())
        retrieve.assert_not_called(); create.assert_not_called()


@override_settings(**FAKE_STRIPE, **LAUNCH_DEFAULTS)
class PaidAccessPreservedTests(Base):
    def paid_order(self, user, product='complete_bundle', status='ready', **extra):
        doc = self.evidence(user)
        reports = (['intelligence_memo', 'ic_memo', 'truth_delta', 'entity', 'valuation']
                   if product == 'complete_bundle' else [product])
        return ZeldaOrder.objects.create(user=user, source_document=doc, product=product, reports=reports,
                                         amount=PRODUCTS[product][1], status=status, paid_at=timezone.now(),
                                         stripe_session_id=f'cs_paid_{product}_{status}', **extra)

    def test_checkout_on_already_paid_evidence_returns_the_order_not_an_error(self):
        user = self.user('founder'); self.client.force_login(user)
        order = self.paid_order(user)
        with mock.patch('stripe.checkout.Session.create') as create:
            response = self.checkout('complete_bundle', order.source_document)
        self.assertEqual(response.json(), {'order_url': reverse('billing:zelda_order', args=[order.id])})
        create.assert_not_called()

    def test_webhook_still_marks_a_coming_soon_order_paid_and_starts_fulfillment(self):
        from billing.zelda_views import handle_product_event
        user = self.user('founder')
        order = ZeldaOrder.objects.create(user=user, source_document=self.evidence(user), product='valuation',
                                          reports=['valuation'], amount=PRODUCTS['valuation'][1], stripe_session_id='cs_late')
        session = {'id': 'cs_late', 'mode': 'payment', 'status': 'complete', 'payment_status': 'paid', 'currency': 'usd',
                   'amount_total': order.amount, 'metadata': {'purpose': 'zelda_product', 'order_id': str(order.id), 'user_id': str(user.id)}}
        with mock.patch('billing.tasks.fulfill_zelda_order.delay') as fulfill:
            with self.captureOnCommitCallbacks(execute=True):
                handle_product_event('checkout.session.completed', session)
        order.refresh_from_db()
        self.assertEqual(order.status, 'paid')
        fulfill.assert_called_once_with(str(order.id))

    def test_failed_paid_order_can_still_be_retried(self):
        user = self.user('seller'); self.client.force_login(user)
        order = self.paid_order(user, product='truth_delta', status='failed')
        with mock.patch('billing.tasks.fulfill_zelda_order.delay') as fulfill:
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post(reverse('billing:zelda_order_retry', args=[order.id]))
        self.assertEqual(response.json(), {'status': 'paid'})
        fulfill.assert_called_once()

    def test_purchased_report_and_library_listing_still_open(self):
        user = self.user('founder'); self.client.force_login(user)
        order = self.paid_order(user, product='ic_memo')
        with mock.patch('billing.fulfillment.report_sections', return_value=[{'title': 'Executive Summary', 'text': 'Kept.'}]):
            response = self.client.get(reverse('billing:zelda_report', args=[order.id, 'ic_memo']))
        self.assertContains(response, 'Executive Summary')
        page = self.client.get(reverse('billing:zelda_order', args=[order.id]))
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, 'id="order-coming-soon"')
        # The order page lists report links from its status endpoint.
        status = self.client.get(reverse('billing:zelda_order_status', args=[order.id])).json()
        self.assertEqual(status['status'], 'ready')
        self.assertEqual([r['url'] for r in status['reports']], [reverse('billing:zelda_report', args=[order.id, 'ic_memo'])])

    def test_entity_and_ic_memo_reports_are_print_ready(self):
        user = self.user('founder'); self.client.force_login(user)
        entity = self.paid_order(user, product='entity')
        memo = self.paid_order(user, product='ic_memo')
        sections = [{'title': 'SEC filer record', 'text': 'Kept.'}]
        with mock.patch('billing.fulfillment.report_sections', return_value=sections):
            entity_page = self.client.get(reverse('billing:zelda_report', args=[entity.id, 'entity']))
            memo_page = self.client.get(reverse('billing:zelda_report', args=[memo.id, 'ic_memo']))
        self.assertContains(entity_page, 'id="print-saved-report"')
        self.assertContains(entity_page, '@media print')
        self.assertContains(entity_page, f'Order {entity.pk} · Evidence: evidence.txt')
        self.assertNotContains(entity_page, '?download=1')  # HTML download stays bundle-only
        self.assertContains(memo_page, 'SEC filer record')  # positive control
        self.assertContains(memo_page, 'id="print-saved-report"')

    def test_founder_dashboard_keeps_purchased_badge_for_a_coming_soon_product(self):
        user = self.user('founder')
        self.paid_order(user, product='ic_memo')
        cards = {p['key']: p for p in catalog_with_purchase_state(user)}
        self.assertTrue(cards['ic_memo']['purchased'])
        self.assertEqual(cards['ic_memo']['cta_label'], 'Coming soon · get notified')
        self.assertEqual(cards['entity']['cta_label'], 'Create report')
        self.assertEqual(next(iter(cards)), 'entity')  # purchasable first


@override_settings(**LAUNCH_DEFAULTS)
class ReleaseOptInTests(Base):
    def post(self, product, as_json=True):
        if as_json:
            return self.client.post(reverse('billing:zelda_release_opt_in'), json.dumps({'product': product}),
                                    content_type='application/json')
        return self.client.post(reverse('billing:zelda_release_opt_in'), {'product': product})

    def test_opt_in_saves_once_and_repeat_submissions_are_harmless(self):
        user = self.user('founder'); self.client.force_login(user)
        first = self.post('valuation')
        self.assertEqual(first.status_code, 201)
        self.assertEqual(first.json()['status'], 'created')
        for _ in range(3):
            again = self.post('valuation')
            self.assertEqual(again.status_code, 200)
            self.assertEqual(again.json()['status'], 'already_opted_in')
        self.assertEqual(self.post('valuation', as_json=False).json()['status'], 'already_opted_in')
        self.assertEqual(ZeldaReleaseOptIn.objects.filter(user=user, product='valuation').count(), 1)
        self.assertEqual(self.post('ic_memo').status_code, 201)
        self.assertEqual(ZeldaReleaseOptIn.objects.filter(user=user).count(), 2)

    def test_only_coming_soon_products_signed_in_and_post(self):
        user = self.user('buyer'); self.client.force_login(user)
        for product in ('entity', 'nonsense', '', None):
            with self.subTest(product=product):
                self.assertEqual(self.post(product).status_code, 400)
        self.assertEqual(self.post('truth_delta_diligence').status_code, 201)
        self.assertEqual(self.client.get(reverse('billing:zelda_release_opt_in')).status_code, 405)
        bad = self.client.post(reverse('billing:zelda_release_opt_in'), 'not json', content_type='application/json')
        self.assertEqual(bad.status_code, 400)
        self.client.logout()
        self.assertEqual(self.post('valuation').status_code, 302)
        self.assertEqual(ZeldaReleaseOptIn.objects.count(), 1)

    def test_release_notifies_each_opted_in_user_once(self):
        from billing.zelda_release import notify_release
        from notifications.models import Notification
        a, b = self.user('founder', 'opt_a'), self.user('seller', 'opt_b')
        ZeldaReleaseOptIn.objects.create(user=a, product='valuation')
        ZeldaReleaseOptIn.objects.create(user=b, product='valuation')
        ZeldaReleaseOptIn.objects.create(user=b, product='ic_memo')
        self.assertEqual(notify_release('valuation'), 2)
        self.assertEqual(notify_release('valuation'), 0)
        self.assertEqual(Notification.objects.filter(notification_type='zelda_release').count(), 2)
        self.assertEqual(Notification.objects.get(recipient=a).message, 'Business valuation is now available in Zelda.')
        self.assertIsNone(ZeldaReleaseOptIn.objects.get(user=b, product='ic_memo').notified_at)


@override_settings(**LAUNCH_DEFAULTS)
class RenderedSurfacesTests(Base):
    def panel_html(self, user):
        self.client.force_login(user)
        response = self.client.get(reverse('billing:pricing'))  # any page that extends base.html
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def tab(self, html, key):
        match = re.search(rf'<button class="zelda-tab[^"]*" data-tab="product-{key}"[^>]*>', html)
        return match and match.group(0)

    def panel(self, html, key):
        start = html.index(f'id="tab-product-{key}"')
        nxt = html.find('id="tab-product-', start + 10)
        return html[start: nxt if nxt != -1 else start + 20000]

    def test_founder_and_seller_tabs_panels_and_nav(self):
        for role in ('founder', 'seller'):
            html = self.panel_html(self.user(role))
            with self.subTest(role=role):
                entity_tab = self.tab(html, 'entity')
                self.assertIsNotNone(entity_tab, 'positive control: entity tab renders')
                self.assertNotIn('zelda-tab-coming-soon', entity_tab)
                self.assertIn('Purchase Entity Integrity Report · $', self.panel(html, 'entity'))
                for key in SIX:
                    tab = self.tab(html, key)
                    self.assertIn('zelda-tab-coming-soon', tab)
                    self.assertIn('coming soon. Opens details and a release notification.', tab)
                    panel = self.panel(html, key)
                    self.assertIn('data-coming-soon="true"', panel)
                    self.assertIn('Coming soon · Zelda 2.0', panel)
                    self.assertIn("Notify me when it's released", panel)
                    self.assertNotIn('zelda-product-checkout', panel)
                    self.assertNotIn('zelda-product-upload', panel)
                    self.assertNotIn(f'${PRODUCTS[key][1] / 100:.2f}', panel)
                # The strip leads with the product on sale and one route to upcoming reports.
                self.assertLess(html.index('data-tab="product-entity"'), html.index('data-tab="product-intelligence_memo"'))
                self.assertIn('data-zelda-tab="coming-soon"', html)
                self.assertIn('data-zelda-product="entity"', html)
                self.assertNotIn('data-zelda-product="valuation"', html)

    def test_investor_and_buyer_see_coming_soon_and_credit_holders_keep_redeem(self):
        for role in ('investor', 'buyer'):
            user = self.user(role)
            html = self.panel_html(user)
            with self.subTest(role=role, credits=0):
                for key in ('truth_delta_diligence', 'truth_delta_credit_pack'):
                    self.assertIn('zelda-tab-coming-soon', self.tab(html, key))
                    panel = self.panel(html, key)
                    self.assertNotIn('zelda-product-checkout', panel)
                    self.assertNotIn('zelda-credit-pack-checkout', panel)
                    self.assertNotIn('zelda-credit-redeem', panel)
                self.assertIsNone(self.tab(html, 'entity'))  # never offered to these roles
            TruthDeltaCreditWallet.objects.create(user=user, balance=2)
            html = self.panel_html(user)
            with self.subTest(role=role, credits=2):
                panel = self.panel(html, 'truth_delta_diligence')
                self.assertIn('zelda-credit-redeem', panel)
                self.assertIn('zelda-product-upload', panel)
                self.assertNotIn('zelda-product-checkout', panel)
                self.assertIn('Truth Delta credits you already own can still be used below', panel)

    def test_opted_in_user_sees_confirmation_instead_of_the_button(self):
        user = self.user('founder')
        ZeldaReleaseOptIn.objects.create(user=user, product='valuation')
        html = self.panel_html(user)
        self.assertIn("You're on the list.", self.panel(html, 'valuation'))
        self.assertNotIn('zelda-release-opt-in', self.panel(html, 'valuation'))
        self.assertIn('zelda-release-opt-in', self.panel(html, 'ic_memo'))

    def test_pricing_page_quotes_only_entity(self):
        html = self.client.get(reverse('billing:pricing')).content.decode()
        for key in list(SIX) + ['truth_delta_diligence', 'truth_delta_credit_pack', 'entity']:
            row = re.search(rf'<tr data-product="{key}">(.*?)</tr>', html, re.S).group(1)
            with self.subTest(key=key):
                if key == 'entity':
                    self.assertIn(f'${PRODUCTS["entity"][1] / 100:.2f}', row)
                    self.assertNotIn('Coming soon', row)
                else:
                    self.assertIn('Coming soon', row)
                    self.assertIsNone(re.search(r'\$\d', row))

    def test_unpaid_coming_soon_order_page_offers_no_checkout(self):
        user = self.user('founder'); self.client.force_login(user)
        order = ZeldaOrder.objects.create(user=user, source_document=self.evidence(user), product='valuation',
                                          reports=['valuation'], amount=999)
        page = self.client.get(reverse('billing:zelda_order', args=[order.id]))
        self.assertContains(page, 'id="order-coming-soon"')
        self.assertNotContains(page, 'id="order-checkout-form"')
        entity = ZeldaOrder.objects.create(user=user, source_document=self.evidence(user), product='entity',
                                           reports=['entity'], amount=999)
        self.assertContains(self.client.get(reverse('billing:zelda_order', args=[entity.id])), 'id="order-checkout-form"')


@override_settings(**LAUNCH_DEFAULTS)
class EntityReportWordingTests(TestCase):
    def test_labels_and_selected_evidence_wording(self):
        from zelda_api.entity_verification import check_label, display_rows, evidence_wording
        self.assertEqual(check_label('sec_filer'), 'SEC filer record')
        self.assertEqual(check_label('sec_capital_raised'), 'SEC capital raised')
        self.assertEqual(check_label('sec_brand_new_check'), 'SEC brand new check')
        self.assertEqual(check_label('brand_new_check'), 'Brand new check')
        self.assertEqual(evidence_wording('Incorporation: not on the profile'),
                         'Incorporation: not stated in the selected evidence')
        self.assertEqual(evidence_wording('Prior capital raised: not claimed on the profile'),
                         'Prior capital raised: not stated in the selected evidence')
        self.assertEqual(evidence_wording('Shown for reference and not compared with the profile.'),
                         'Shown for reference and not compared with the selected evidence.')
        report = mock.Mock(findings=[{'check': 'sec_incorporation', 'claim': 'Incorporation: not on the profile',
                                      'evidence': 'Incorporated in CA.', 'result': 'public_record'}])
        evidence_row = display_rows(report, evidence_subject=True)[0]
        self.assertEqual((evidence_row['check_label'], evidence_row['claim']),
                         ('SEC state of incorporation', 'Incorporation: not stated in the selected evidence'))
        # Profile-based reports keep their (correct) profile wording.
        self.assertEqual(display_rows(report)[0]['claim'], 'Incorporation: not on the profile')


@override_settings(**LAUNCH_DEFAULTS)
class LaunchCopyTests(Base):
    """Pricing, Membership and the valuation screens agree on what can be bought at launch."""
    STALE = ('paid unlock', 'Preview unlocks beyond your allowance are separate purchases',
             'credit packs are separate purchases', 'Individual Zelda reports are separate purchases',
             'Full reports require a separate purchase', 'A new paid Zelda IC Memo is a separate purchase',
             'The price is the same either way', 'upgrade anytime', 'Zelda reports are separate purchases',
             'full access requires a separate unlock', 'Individual Zelda products are one-time purchases',
             # Entity was never the only report on sale once IC Memo opened; the copy names what is on sale instead.
             'the one Zelda report on sale', 'At launch, the Entity Integrity Report',
             'The Entity Integrity Report is available as a one-time purchase; other')

    def assert_no_stale(self, html, where):
        for phrase in self.STALE:
            with self.subTest(where=where, phrase=phrase):
                self.assertNotIn(phrase, html)

    def test_pricing_page(self):
        html = self.client.get(reverse('billing:pricing')).content.decode()
        self.assertIn('On sale now as one-time purchases: Entity Integrity Report. Reports marked Coming soon arrive '
                      'with Zelda 2.0.', html)  # positive control
        self.assert_no_stale(html, 'pricing')

    def test_membership_for_every_role(self):
        expected = {'founder': 'On sale now as one-time purchases: Entity Integrity Report.',
                    'seller': 'On sale now as one-time purchases: Entity Integrity Report. Other Zelda reports arrive with Zelda 2.0.',
                    'investor': 'Truth Delta reports and credit packs are coming soon with Zelda 2.0',
                    'buyer': 'Truth Delta reports and credit packs are coming soon with Zelda 2.0'}
        for role, marker in expected.items():
            user = self.user(role); self.client.force_login(user)
            html = self.client.get(reverse('billing:billing_page')).content.decode()
            with self.subTest(role=role):
                self.assertIn(marker, html)
                self.assertIn('Free preview (unlocks coming soon)' if role in ('investor', 'buyer') else 'Entity Integrity Report (one-time); others coming soon', html)
            self.assert_no_stale(html, f'membership:{role}')

    def test_valuation_upload_page_and_preview_disclosure(self):
        from zelda_api.disclaimers import VALUATION_RANGE_RULE, valuation_range_copy
        self.client.force_login(self.user('founder'))
        html = self.client.get(reverse('zelda_api:valuation_request')).content.decode()
        self.assertIn('free Lite preview', html)
        self.assertIn(VALUATION_RANGE_RULE, html)
        self.assert_no_stale(html, 'upload')
        self.assertEqual(valuation_range_copy(), VALUATION_RANGE_RULE)
        source = open('templates/zelda_valuation_report.html', encoding='utf-8').read()
        self.assertIn('The full report, arriving with Zelda 2.0, adds:', source)

    def test_included_entitlements_are_still_described(self):
        from billing.benefits import public_benefits
        benefits = public_benefits()
        self.assertTrue(any('IC Memo view' in b for b in benefits['founder']))
        self.assertTrue(any('full valuation requests per rolling' in b for b in benefits['investor']))
        self.assertFalse(any('paid preview unlock' in b for b in benefits['investor'] + benefits['buyer']))


@override_settings(**FAKE_STRIPE, **QA_RELEASE)
class SeparateMemoReleaseTests(Base):
    def setUp(self):
        super().setUp()
        ready_ic_memo_worker()

    def test_qa_release_opens_ic_memo_checkout_and_keeps_the_other_five_blocked(self):
        self.assertEqual({k for k in PRODUCTS if is_coming_soon(k)}, SIX - {'ic_memo'})
        for role in ('founder', 'seller'):
            user = self.user(role); self.client.force_login(user); doc = self.evidence(user)
            with self.isolated(role=role, product='ic_memo'), \
                    mock.patch('billing.zelda_views.stripe_price', return_value='price_ic') as price, \
                    mock.patch('stripe.checkout.Session.create',
                               return_value={'id': f'cs_ic_{role}', 'url': f'https://checkout.stripe.com/c/ic_{role}'}) as create:
                response = self.checkout('ic_memo', doc)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json(), {'checkout_url': f'https://checkout.stripe.com/c/ic_{role}'})
                price.assert_called_once_with('ic_memo'); create.assert_called_once()
                self.assertEqual(create.call_args.kwargs['line_items'], [{'price': 'price_ic', 'quantity': 1}])
                order = ZeldaOrder.objects.get(user=user)
                self.assertEqual((order.product, order.reports, order.amount, order.status, order.stripe_session_id),
                                 ('ic_memo', ['ic_memo'], PRODUCTS['ic_memo'][1], 'awaiting_payment', f'cs_ic_{role}'))
            for product in sorted(SIX - {'ic_memo'}):
                reports = ['entity', 'ic_memo', 'intelligence_memo'] if product == 'three_pack' else []
                with self.isolated(role=role, product=product), \
                        mock.patch('stripe.checkout.Session.create') as create, \
                        mock.patch('billing.zelda_views.stripe_price') as price:
                    response = self.checkout(product, doc, reports)
                    self.assertEqual(response.status_code, 403)
                    self.assertTrue(response.json()['coming_soon'])
                    self.assertIn('Nothing was charged', response.json()['error'])
                    create.assert_not_called(); price.assert_not_called()
                    self.assertFalse(ZeldaOrder.objects.filter(user=user).exclude(product='ic_memo').exists())

    def test_standalone_ic_checkout_requires_no_profile_answers(self):
        user = self.user('founder')
        self.client.force_login(user)
        self.assertFalse(is_coming_soon('ic_memo'))
        self.assertTrue(is_coming_soon('truth_delta'))
        with mock.patch('billing.zelda_views.stripe_price', return_value='price_ic'), mock.patch(
            'stripe.checkout.Session.create', return_value={'id': 'cs_ic_release', 'url': 'https://checkout.stripe.com/c/ic'},
        ):
            response = self.checkout('ic_memo', self.evidence(user))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(ZeldaOrder.objects.get().reports, ['ic_memo'])

    def test_registry_snapshot_is_not_a_pitch_deck(self):
        from billing.zelda_views import SEC_SNAPSHOT_FILENAME
        user = self.user('founder')
        self.client.force_login(user)
        source = self.evidence(user)
        source.external_cik = '0000000001'
        source.filename = SEC_SNAPSHOT_FILENAME
        source.raw_text_full = 'SEC registration snapshot for Example Inc.'
        source.save(update_fields=['external_cik', 'filename', 'raw_text_full'])
        with mock.patch('stripe.checkout.Session.create') as create:
            response = self.checkout('ic_memo', source)
        self.assertEqual(response.status_code, 422)
        create.assert_not_called()


@override_settings(**QA_RELEASE)
class PaidAccessPreservedWhileWorkersUnverifiedTests(PaidAccessPreservedTests):
    """The release switch is on but no worker has reported readiness: new IC Memo checkout is closed, and every
    existing order still confirms payment, fulfills, retries, lists, opens and prints."""

    def setUp(self):
        super().setUp()
        self.assertTrue(is_coming_soon('ic_memo'))  # the gate is closed for every test in this class

    def test_new_ic_memo_checkout_is_refused_without_a_charge(self):
        user = self.user('founder'); self.client.force_login(user)
        with mock.patch('stripe.checkout.Session.create') as create:
            response = self.checkout('ic_memo', self.evidence(user))
        self.assertEqual(response.status_code, 403)
        self.assertTrue(response.json()['coming_soon'])
        create.assert_not_called()
        self.assertFalse(ZeldaOrder.objects.filter(user=user).exists())

    def test_ic_memo_order_page_and_status_still_open(self):
        user = self.user('founder'); self.client.force_login(user)
        order = self.paid_order(user, product='ic_memo', status='processing')
        page = self.client.get(reverse('billing:zelda_order', args=[order.id]))
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, 'id="order-coming-soon"')
        self.assertEqual(self.client.get(reverse('billing:zelda_order_status', args=[order.id])).json()['status'],
                         'processing')

    def test_failed_ic_memo_order_can_still_be_retried(self):
        user = self.user('founder'); self.client.force_login(user)
        order = self.paid_order(user, product='ic_memo', status='failed')
        with mock.patch('billing.tasks.fulfill_zelda_order.delay') as fulfill:
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post(reverse('billing:zelda_order_retry', args=[order.id]))
        self.assertEqual(response.json(), {'status': 'paid'})
        fulfill.assert_called_once_with(str(order.id))


@override_settings(**FAKE_STRIPE, **QA_RELEASE)
class ReadinessGatedCheckoutTests(Base):
    """Positive control for the class above: the same request opens checkout once a worker is verified."""

    def test_checkout_opens_only_after_a_worker_reports_readiness(self):
        user = self.user('founder'); self.client.force_login(user); doc = self.evidence(user)
        with mock.patch('stripe.checkout.Session.create') as create:
            self.assertEqual(self.checkout('ic_memo', doc).status_code, 403)
        create.assert_not_called()
        ready_ic_memo_worker()
        with mock.patch('billing.zelda_views.stripe_price', return_value='price_ic'), mock.patch(
                'stripe.checkout.Session.create', return_value={'id': 'cs_ready', 'url': 'https://checkout.stripe.com/c/r'}):
            response = self.checkout('ic_memo', doc)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(ZeldaOrder.objects.get(user=user).stripe_session_id, 'cs_ready')

    def test_web_without_a_release_keeps_checkout_closed_even_with_a_ready_worker(self):
        ready_ic_memo_worker()
        self.assertFalse(is_coming_soon('ic_memo'))
        with self.settings(RELEASE_SHA=''):
            self.assertTrue(is_coming_soon('ic_memo'))
        with self.settings(ZELDA_IC_MEMO_ENABLED=False):
            self.assertTrue(is_coming_soon('ic_memo'))
