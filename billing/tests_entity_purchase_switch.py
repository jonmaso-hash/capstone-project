"""Entity Integrity purchase switch (ZELDA_ENTITY_PURCHASES_ENABLED).

On (the default) keeps today's behavior: Entity Integrity is on sale. Off moves Entity onto the existing Coming Soon
path: no new checkout starts (no order is written and Stripe is not called), while paid orders still finish or
retry and saved reports stay available. IC Memo follows only its own release switch either way.
"""
import json
import re
from unittest import mock

from django.conf import settings
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from billing.models import ZeldaOrder, ZeldaReleaseOptIn
from billing.tests_zelda_launch_availability import (
    FAKE_STRIPE, LAUNCH_DEFAULTS, QA_RELEASE, SIX, Base, ready_ic_memo_worker,
)
from billing.zelda_catalog import ALL_STRIPE_PRODUCTS, PRODUCTS, catalog, catalog_with_purchase_state, is_coming_soon

ENTITY_OFF = dict(ZELDA_ENTITY_PURCHASES_ENABLED=False)
ENTITY_ON = dict(ZELDA_ENTITY_PURCHASES_ENABLED=True)
SESSION = {'id': 'cs_entity_on', 'url': 'https://checkout.stripe.com/c/entity_on'}


class StripeTap:
    """Every Stripe Checkout call and price lookup a request could make, patched so none leaves the test."""

    def __enter__(self):
        self._patches = [mock.patch('stripe.checkout.Session.create', return_value=SESSION),
                         mock.patch('stripe.checkout.Session.retrieve'),
                         mock.patch('billing.zelda_views.stripe_price', return_value='price_entity')]
        self.create, self.retrieve, self.price = (p.start() for p in self._patches)
        return self

    def __exit__(self, *exc):
        for p in self._patches:
            p.stop()

    def calls(self):
        return self.create.call_count + self.retrieve.call_count + self.price.call_count


class DefaultTests(TestCase):
    def test_the_switch_defaults_on_and_entity_stays_on_sale(self):
        # No override: whatever config/settings.py resolves with the variable unset.
        self.assertIs(settings.ZELDA_ENTITY_PURCHASES_ENABLED, True)
        self.assertFalse(is_coming_soon('entity'))

    def test_every_other_product_answers_the_same_with_the_switch_on_or_off(self):
        keys = sorted(ALL_STRIPE_PRODUCTS)
        for release in (LAUNCH_DEFAULTS, QA_RELEASE):
            with self.subTest(release=release):
                with override_settings(**release, **ENTITY_ON):
                    on = {k: is_coming_soon(k) for k in keys}
                with override_settings(**release, **ENTITY_OFF):
                    off = {k: is_coming_soon(k) for k in keys}
                self.assertEqual({k for k in keys if on[k] != off[k]}, {'entity'})
                self.assertEqual((on['entity'], off['entity']), (False, True))


@override_settings(**FAKE_STRIPE, **LAUNCH_DEFAULTS, **ENTITY_OFF)
class NewCheckoutBlockedTests(Base):
    def test_founder_and_seller_get_coming_soon_before_any_order_or_stripe_call(self):
        for role in ('founder', 'seller'):
            user = self.user(role); self.client.force_login(user); doc = self.evidence(user)
            with self.isolated(role=role), StripeTap() as stripe_calls:
                response = self.checkout('entity', doc)
                self.assertEqual(response.status_code, 403)
                body = response.json()
                self.assertEqual((body['coming_soon'], body['product']), (True, 'entity'))
                self.assertIn('Entity Integrity Report is coming soon', body['error'])
                self.assertIn('Nothing was charged', body['error'])
                self.assertEqual(stripe_calls.calls(), 0)
                self.assertFalse(ZeldaOrder.objects.filter(user=user).exists())

    def test_unpaid_order_with_a_saved_session_is_not_reopened(self):
        user = self.user('founder'); self.client.force_login(user); doc = self.evidence(user)
        order = ZeldaOrder.objects.create(user=user, source_document=doc, product='entity', reports=['entity'],
                                          amount=PRODUCTS['entity'][1], stripe_session_id='cs_open_before_switch',
                                          checkout_url='https://checkout.stripe.com/c/before')
        with StripeTap() as stripe_calls:
            response = self.checkout('entity', doc)
        self.assertEqual(response.status_code, 403)
        self.assertNotIn('checkout_url', response.json())
        self.assertEqual(stripe_calls.calls(), 0)
        self.assertEqual(list(ZeldaOrder.objects.filter(user=user).values_list('id', 'status')), [(order.id, 'awaiting_payment')])
        page = self.client.get(reverse('billing:zelda_order', args=[order.id]))
        self.assertContains(page, 'id="order-coming-soon"')
        self.assertNotContains(page, 'id="order-checkout-form"')


@override_settings(**FAKE_STRIPE, **LAUNCH_DEFAULTS, **ENTITY_ON)
class NewCheckoutOpenWhenOnTests(Base):
    """Positive control for the class above: the identical request opens Checkout with the switch on."""

    def test_same_request_opens_checkout(self):
        user = self.user('founder'); self.client.force_login(user); doc = self.evidence(user)
        with StripeTap() as stripe_calls:
            response = self.checkout('entity', doc)
        self.assertEqual(response.json(), {'checkout_url': SESSION['url']})
        stripe_calls.price.assert_called_once_with('entity')
        stripe_calls.create.assert_called_once()
        self.assertEqual(ZeldaOrder.objects.get(user=user).amount, PRODUCTS['entity'][1])


@override_settings(**FAKE_STRIPE, **LAUNCH_DEFAULTS, **ENTITY_OFF)
class PaidEntityOrdersCarryOnTests(Base):
    def paid_order(self, user, status='ready'):
        return ZeldaOrder.objects.create(user=user, source_document=self.evidence(user), product='entity',
                                         reports=['entity'], amount=PRODUCTS['entity'][1], status=status,
                                         paid_at=timezone.now(), stripe_session_id=f'cs_paid_entity_{status}')

    def test_checkout_on_paid_evidence_returns_the_order(self):
        user = self.user('founder'); self.client.force_login(user)
        for status in ('paid', 'processing', 'ready', 'failed'):
            order = self.paid_order(user, status)
            with self.subTest(status=status), StripeTap() as stripe_calls:
                response = self.checkout('entity', order.source_document)
                self.assertEqual(response.json(), {'order_url': reverse('billing:zelda_order', args=[order.id])})
                self.assertEqual(stripe_calls.calls(), 0)

    def test_payment_completed_after_the_switch_still_marks_paid_and_starts_fulfillment(self):
        from billing.zelda_views import handle_product_event
        user = self.user('founder')
        order = ZeldaOrder.objects.create(user=user, source_document=self.evidence(user), product='entity',
                                          reports=['entity'], amount=PRODUCTS['entity'][1], stripe_session_id='cs_late_entity')
        session = {'id': 'cs_late_entity', 'mode': 'payment', 'status': 'complete', 'payment_status': 'paid',
                   'currency': 'usd', 'amount_total': order.amount,
                   'metadata': {'purpose': 'zelda_product', 'order_id': str(order.id), 'user_id': str(user.id)}}
        with mock.patch('billing.tasks.fulfill_zelda_order.delay') as fulfill:
            with self.captureOnCommitCallbacks(execute=True):
                handle_product_event('checkout.session.completed', session)
        order.refresh_from_db()
        self.assertEqual(order.status, 'paid')
        fulfill.assert_called_once_with(str(order.id))

    def test_fulfillment_finishes_a_paid_order(self):
        from billing.tasks import fulfill_zelda_order
        from zelda_api.entity_verification_models import EntityVerificationReport
        user = self.user('founder')
        order = self.paid_order(user, status='paid')

        def build(document):
            return EntityVerificationReport.objects.create(
                document=document, status=EntityVerificationReport.COMPLETE, checked_at=timezone.now(),
                findings=[{'check': 'sec_filer', 'result': 'public_record', 'claim': 'c', 'evidence': 'e'}])

        with mock.patch('zelda_api.entity_verification.build_document_identity_report', side_effect=build) as run:
            fulfill_zelda_order(str(order.id))
        order.refresh_from_db()
        run.assert_called_once()
        self.assertEqual(order.status, 'ready')

    def test_failed_paid_order_can_still_be_retried(self):
        user = self.user('seller'); self.client.force_login(user)
        order = self.paid_order(user, status='failed')
        with mock.patch('billing.tasks.fulfill_zelda_order.delay') as fulfill:
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post(reverse('billing:zelda_order_retry', args=[order.id]))
        self.assertEqual(response.json(), {'status': 'paid'})
        fulfill.assert_called_once_with(str(order.id))

    def test_saved_report_order_page_status_and_library_stay_available(self):
        user = self.user('founder'); self.client.force_login(user)
        order = self.paid_order(user)
        with mock.patch('billing.fulfillment.report_sections', return_value=[{'title': 'SEC filer record', 'text': 'Kept.'}]):
            report = self.client.get(reverse('billing:zelda_report', args=[order.id, 'entity']))
        self.assertContains(report, 'SEC filer record')
        self.assertContains(report, 'id="print-saved-report"')
        page = self.client.get(reverse('billing:zelda_order', args=[order.id]))
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, 'id="order-coming-soon"')
        status = self.client.get(reverse('billing:zelda_order_status', args=[order.id])).json()
        self.assertEqual((status['status'], [r['url'] for r in status['reports']]),
                         ('ready', [reverse('billing:zelda_report', args=[order.id, 'entity'])]))
        library = json.dumps(self.client.get(reverse('zelda_api:library')).json())
        self.assertIn(reverse('billing:zelda_report', args=[order.id, 'entity']), library)

    def test_dashboard_keeps_purchased_badge_and_offers_no_new_run(self):
        user = self.user('founder')
        self.paid_order(user)
        cards = {p['key']: p for p in catalog_with_purchase_state(user)}
        self.assertTrue(cards['entity']['purchased'])
        self.assertTrue(cards['entity']['coming_soon'])
        self.assertEqual(cards['entity']['cta_label'], 'Coming soon · get notified')


@override_settings(**LAUNCH_DEFAULTS, **ENTITY_OFF)
class SurfacesWhenOffTests(Base):
    def test_catalog_lists_entity_as_coming_soon_without_a_price(self):
        entry = {p['key']: p for p in catalog()}['entity']
        self.assertTrue(entry['coming_soon'])
        self.assertEqual(entry['amount'], PRODUCTS['entity'][1])  # price kept; only availability changes
        self.assertEqual({k for k in PRODUCTS if is_coming_soon(k)}, SIX | {'entity'})

    def test_panel_nav_and_pricing_show_coming_soon(self):
        self.client.force_login(self.user('founder'))
        html = self.client.get(reverse('billing:pricing')).content.decode()
        tab = re.search(r'<button class="zelda-tab[^"]*" data-tab="product-entity"[^>]*>', html).group(0)
        self.assertIn('zelda-tab-coming-soon', tab)
        start = html.index('id="tab-product-entity"')
        panel = html[start: html.find('id="tab-product-', start + 10)]
        self.assertIn('data-coming-soon="true"', panel)
        self.assertIn("Notify me when it's released", panel)
        self.assertNotIn('zelda-product-checkout', panel)
        self.assertNotIn('Purchase Entity Integrity Report · $', panel)
        # The account menu lists Entity only for an account with no marketplace role yet.
        self.client.force_login(self.user('none', name='launch_no_role'))
        menu = self.client.get(reverse('billing:pricing')).content.decode()
        self.assertIn('data-zelda-product="entity"><i class="bi bi-building-check me-2" aria-hidden="true"></i>'
                      'Entity Integrity Report<span class="badge bg-secondary-subtle text-secondary border ms-2">Soon</span>', menu)
        row = re.search(r'<tr data-product="entity">(.*?)</tr>', html, re.S).group(1)
        self.assertIn('Coming soon', row)
        self.assertIsNone(re.search(r'\$\d', row))

    def test_launch_copy_no_longer_says_entity_is_on_sale(self):
        on_sale = ('the one Zelda report on sale', 'Entity Integrity Report is available as a one-time purchase',
                   'Entity Integrity Report (one-time)', 'Entity Integrity Report available as a one-time purchase')
        pages = {'pricing': self.client.get(reverse('billing:pricing')).content.decode()}
        for role in ('founder', 'seller'):
            self.client.force_login(self.user(role))
            pages[role] = self.client.get(reverse('billing:billing_page')).content.decode()
        markers = {'pricing': 'including the Entity Integrity Report, are not on sale now',
                   'founder': 'The Entity Integrity Report is coming soon, and these full reports arrive with Zelda 2.0',
                   'seller': 'The Entity Integrity Report is coming soon, and other Zelda reports arrive with Zelda 2.0'}
        for where, html in pages.items():
            with self.subTest(where=where):
                self.assertIn(markers[where], html)  # positive control: the paused wording renders
                for phrase in on_sale:
                    self.assertNotIn(phrase, html)
        from billing.benefits import public_benefits
        seller = ' '.join(public_benefits()['seller'])
        self.assertIn('Entity Integrity Report coming soon', seller)
        self.assertNotIn('available as a one-time purchase', seller)

    def test_release_opt_in_is_offered_for_entity(self):
        user = self.user('founder'); self.client.force_login(user)
        response = self.client.post(reverse('billing:zelda_release_opt_in'), json.dumps({'product': 'entity'}),
                                    content_type='application/json')
        self.assertEqual(response.status_code, 201)
        self.assertTrue(ZeldaReleaseOptIn.objects.filter(user=user, product='entity').exists())
        with override_settings(**ENTITY_ON):
            refused = self.client.post(reverse('billing:zelda_release_opt_in'), json.dumps({'product': 'entity'}),
                                       content_type='application/json')
        self.assertEqual(refused.status_code, 400)


@override_settings(**LAUNCH_DEFAULTS, **ENTITY_ON)
class LaunchCopyUnchangedWhenOnTests(Base):
    """With the switch on, the launch copy is exactly today's."""

    def test_existing_wording(self):
        html = self.client.get(reverse('billing:pricing')).content.decode()
        self.assertIn('At launch, the Entity Integrity Report is the one Zelda report on sale', html)
        self.assertNotIn('are not on sale now', html)
        for role, marker in (('founder', 'At launch, the Entity Integrity Report is the one Zelda report on sale'),
                             ('seller', 'The Entity Integrity Report is available as a one-time purchase')):
            self.client.force_login(self.user(role))
            page = self.client.get(reverse('billing:billing_page')).content.decode()
            with self.subTest(role=role):
                self.assertIn(marker, page)
                self.assertIn('Entity Integrity Report (one-time); others coming soon', page)
                self.assertNotIn('Entity Integrity Report is coming soon', page)


@override_settings(**FAKE_STRIPE, **QA_RELEASE, **ENTITY_OFF)
class IcMemoUnaffectedTests(Base):
    def test_ic_memo_checkout_opens_while_entity_is_off(self):
        ready_ic_memo_worker()
        user = self.user('founder'); self.client.force_login(user); doc = self.evidence(user)
        with StripeTap() as stripe_calls:
            blocked = self.checkout('entity', doc)
            self.assertEqual(blocked.status_code, 403)
            self.assertEqual(stripe_calls.calls(), 0)
            stripe_calls.create.return_value = {'id': 'cs_ic', 'url': 'https://checkout.stripe.com/c/ic'}
            opened = self.checkout('ic_memo', doc)
        self.assertEqual(opened.json(), {'checkout_url': 'https://checkout.stripe.com/c/ic'})
        stripe_calls.price.assert_called_once_with('ic_memo')
        self.assertEqual(list(ZeldaOrder.objects.filter(user=user).values_list('product', flat=True)), ['ic_memo'])

    def test_ic_memo_stays_closed_without_its_own_release(self):
        user = self.user('founder'); self.client.force_login(user); doc = self.evidence(user)
        with override_settings(ZELDA_IC_MEMO_ENABLED=False), StripeTap() as stripe_calls:
            response = self.checkout('ic_memo', doc)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(stripe_calls.calls(), 0)
