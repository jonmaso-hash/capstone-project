"""Entity Integrity purchase switch (ZELDA_ENTITY_PURCHASES_ENABLED).

On (the default) keeps today's behavior: Entity Integrity is on sale. Off pauses Entity on the existing Coming Soon
path: no new checkout starts (no order is written and Stripe is not called), while paid orders still finish or
retry and saved reports stay available. A paused product is worded as paused, never as a Zelda 2.0 release. Launch
copy names what is actually on sale, so Entity and IC Memo can both be on sale without an exclusivity claim. IC Memo
follows only its own release switch either way.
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
from billing.zelda_catalog import (
    ALL_STRIPE_PRODUCTS, PRODUCTS, catalog, catalog_with_purchase_state, is_coming_soon, is_paused, join_names,
    launch_reports,
)

ENTITY_OFF = dict(ZELDA_ENTITY_PURCHASES_ENABLED=False)
ENTITY_ON = dict(ZELDA_ENTITY_PURCHASES_ENABLED=True)
SESSION = {'id': 'cs_entity_on', 'url': 'https://checkout.stripe.com/c/entity_on'}
PAUSED_ERROR = ('New Entity Integrity Report purchases are paused. Nothing was charged. Reports you already bought stay '
                'in your Library, and you can ask to be notified when purchases reopen.')
# Claims that Entity is the only Zelda report on sale. False whenever IC Memo is open, so never rendered.
EXCLUSIVITY = ('the one Zelda report on sale', 'At launch, the Entity Integrity Report',
               'The Entity Integrity Report is available as a one-time purchase; other',
               'Entity Integrity Report available as a one-time purchase, other')


def panel_of(html, key):
    start = html.index(f'id="tab-product-{key}"')
    end = html.find('id="tab-product-', start + 10)
    return html[start: end if end != -1 else start + 20000]


def tab_of(html, key):
    match = re.search(rf'<button class="zelda-tab[^"]*" data-tab="product-{key}"[^>]*>(.*?)</button>', html, re.S)
    return match and match.group(0)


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
                self.assertEqual(body['error'], PAUSED_ERROR)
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
        self.assertContains(page, 'id="order-coming-soon">New Entity Integrity Report purchases are paused, so this '
                                  'checkout can no longer be started. Nothing was charged for it.')
        note = re.search(r'id="order-coming-soon">(.*?)</p>', page.content.decode(), re.S).group(1)
        self.assertNotIn('Zelda 2.0', note)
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

        def build(document, registration=None):
            return EntityVerificationReport.objects.create(
                document=document, status=EntityVerificationReport.COMPLETE, checked_at=timezone.now(),
                findings=[{'check': 'sec_filer', 'result': 'public_record', 'claim': 'c', 'evidence': 'e'}])

        with mock.patch('zelda_api.entity_verification.build_document_identity_report', side_effect=build) as run:
            fulfill_zelda_order(str(order.id))
        order.refresh_from_db()
        run.assert_called_once()
        self.assertEqual(run.call_args.kwargs.get('registration'), order.entity_registration)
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
        self.assertEqual(cards['entity']['cta_label'], 'Paused · get notified')
        self.assertEqual((cards['entity']['paused'], cards['entity']['availability']), (True, 'Paused'))
        self.assertEqual(cards['ic_memo']['cta_label'], 'Coming soon · get notified')  # other products keep theirs


@override_settings(**LAUNCH_DEFAULTS, **ENTITY_OFF)
class SurfacesWhenOffTests(Base):
    def test_catalog_lists_entity_as_coming_soon_without_a_price(self):
        entry = {p['key']: p for p in catalog()}['entity']
        self.assertTrue(entry['coming_soon'])
        self.assertEqual(entry['amount'], PRODUCTS['entity'][1])  # price kept; only availability changes
        self.assertEqual({k for k in PRODUCTS if is_coming_soon(k)}, SIX | {'entity'})

    def test_panel_tab_nav_and_pricing_say_paused_not_zelda_2(self):
        self.client.force_login(self.user('founder'))
        html = self.client.get(reverse('billing:pricing')).content.decode()
        tab = tab_of(html, 'entity')
        self.assertIn('zelda-tab-coming-soon', tab)
        self.assertIn('aria-label="About Entity Integrity Report, new purchases paused.', tab)
        self.assertIn('<i class="bi bi-pause-circle me-1"></i>Paused</span>', tab)
        panel = panel_of(html, 'entity')
        self.assertIn('data-coming-soon="true"', panel)
        self.assertIn('</i>Paused</span>', panel)
        self.assertIn('New purchases are paused</h3>', panel)
        self.assertIn('Reports you already bought stay in your Library, and orders you already paid for still finish.',
                      ' '.join(panel.split()))
        self.assertIn('Notify me when purchases reopen', panel)
        for absent in ('Zelda 2.0', 'Coming soon', 'goes on sale', "when it's released", 'zelda-product-checkout',
                       'Purchase Entity Integrity Report · $'):
            self.assertNotIn(absent, panel)
        # The other Coming Soon products keep their Zelda 2.0 wording.
        self.assertIn('Coming soon · Zelda 2.0', panel_of(html, 'ic_memo'))
        self.assertIn("Notify me when it's released", panel_of(html, 'ic_memo'))
        row = re.search(r'<tr data-product="entity">(.*?)</tr>', html, re.S).group(1)
        self.assertIn('>Paused</span>', row)
        self.assertIsNone(re.search(r'\$\d', row))
        ic_row = re.search(r'<tr data-product="ic_memo">(.*?)</tr>', html, re.S).group(1)
        self.assertIn('>Coming soon</span>', ic_row)
        self.assertIn('New Entity Integrity Report purchases are paused; reports you already bought stay in your Library.', html)
        # The account menu lists Entity only for an account with no marketplace role yet.
        self.client.force_login(self.user('none', name='launch_no_role'))
        menu = self.client.get(reverse('billing:pricing')).content.decode()
        self.assertIn('data-zelda-product="entity"><i class="bi bi-building-check me-2" aria-hidden="true"></i>'
                      'Entity Integrity Report<span class="badge bg-secondary-subtle text-secondary border ms-2">Paused</span>', menu)

    def test_launch_copy_says_entity_is_paused_and_claims_nothing_else(self):
        summary = 'No Zelda reports are on sale right now. New Entity Integrity Report purchases are paused.'
        self.assertEqual(launch_reports()['summary'], summary)
        pages = {'pricing': self.client.get(reverse('billing:pricing')).content.decode()}
        for role in ('founder', 'seller'):
            self.client.force_login(self.user(role))
            pages[role] = self.client.get(reverse('billing:billing_page')).content.decode()
        markers = {'pricing': f'Zelda reports for founders and sellers are one-time purchases. {summary} Reports marked Coming soon arrive with Zelda 2.0.',
                   'founder': f'{summary} These full reports arrive with Zelda 2.0:',
                   'seller': f'{summary} Other Zelda reports arrive with Zelda 2.0.'}
        for where, html in pages.items():
            with self.subTest(where=where):
                self.assertIn(markers[where], html)  # positive control: the paused wording renders
                if where != 'pricing':
                    self.assertIn('<td>Full Zelda reports</td><td>Paused or coming soon</td>', html)
                for phrase in EXCLUSIVITY + ('Entity Integrity Report (one-time)', 'Entity Integrity Report is coming soon'):
                    self.assertNotIn(phrase, html)
        from billing.benefits import public_benefits
        seller = ' '.join(public_benefits()['seller'])
        self.assertIn(summary, seller)
        self.assertNotIn('available as a one-time purchase', seller)

    def test_release_opt_in_is_offered_for_entity_as_reopening(self):
        user = self.user('founder'); self.client.force_login(user)
        response = self.client.post(reverse('billing:zelda_release_opt_in'), json.dumps({'product': 'entity'}),
                                    content_type='application/json')
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()['message'],
                         "You're on the list. We'll notify you in Zelda when Entity Integrity Report purchases reopen.")
        self.assertTrue(ZeldaReleaseOptIn.objects.filter(user=user, product='entity').exists())
        html = self.client.get(reverse('billing:pricing')).content.decode()
        self.assertIn("You're on the list. We'll notify you in Zelda when purchases reopen.", panel_of(html, 'entity'))
        with override_settings(**ENTITY_ON):
            refused = self.client.post(reverse('billing:zelda_release_opt_in'), json.dumps({'product': 'entity'}),
                                       content_type='application/json')
        self.assertEqual(refused.status_code, 400)


@override_settings(**LAUNCH_DEFAULTS, **ENTITY_ON)
class LaunchCopyUnchangedWhenOnTests(Base):
    """With the switch on, the launch copy names Entity as on sale, and only claims what checkout allows."""

    def test_entity_named_as_on_sale_without_an_exclusivity_claim(self):
        summary = 'On sale now as one-time purchases: Entity Integrity Report.'
        html = self.client.get(reverse('billing:pricing')).content.decode()
        self.assertIn(summary, html)
        for role, marker in (('founder', f'{summary} These full reports arrive with Zelda 2.0:'),
                             ('seller', f'{summary} Other Zelda reports arrive with Zelda 2.0.')):
            self.client.force_login(self.user(role))
            page = self.client.get(reverse('billing:billing_page')).content.decode()
            with self.subTest(role=role):
                self.assertIn(marker, page)
                self.assertIn('<td>Full Zelda reports</td><td>Entity Integrity Report (one-time); others coming soon</td>', page)
                for phrase in EXCLUSIVITY + ('Entity Integrity Report purchases are paused', '>Paused<'):
                    self.assertNotIn(phrase, page)
        for phrase in EXCLUSIVITY + ('Entity Integrity Report purchases are paused',):
            self.assertNotIn(phrase, html)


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


@override_settings(**FAKE_STRIPE, **QA_RELEASE, **ENTITY_ON)
class EntityAndIcMemoBothOnSaleTests(Base):
    """The released IC Memo and Entity Integrity are on sale at the same time: both checkouts open, and the copy names
    both without calling either the only report on sale."""

    def setUp(self):
        super().setUp()
        ready_ic_memo_worker()

    def test_both_checkouts_open_for_the_same_founder(self):
        user = self.user('founder'); self.client.force_login(user); doc = self.evidence(user)
        with StripeTap() as stripe_calls:
            stripe_calls.create.side_effect = [{'id': 'cs_entity', 'url': 'https://checkout.stripe.com/c/entity'},
                                               {'id': 'cs_ic', 'url': 'https://checkout.stripe.com/c/ic'}]
            entity = self.checkout('entity', doc)
            memo = self.checkout('ic_memo', doc)
        self.assertEqual(entity.json(), {'checkout_url': 'https://checkout.stripe.com/c/entity'})
        self.assertEqual(memo.json(), {'checkout_url': 'https://checkout.stripe.com/c/ic'})
        self.assertEqual([c.args for c in stripe_calls.price.call_args_list], [('entity',), ('ic_memo',)])
        self.assertEqual(sorted(ZeldaOrder.objects.filter(user=user).values_list('product', flat=True)), ['entity', 'ic_memo'])

    def test_catalog_panel_and_pricing_offer_both(self):
        self.assertEqual({k for k in PRODUCTS if not is_coming_soon(k)}, {'entity', 'ic_memo'})
        self.client.force_login(self.user('founder'))
        html = self.client.get(reverse('billing:pricing')).content.decode()
        for key, name in (('entity', 'Entity Integrity Report'), ('ic_memo', 'Zelda IC Memo')):
            with self.subTest(key=key):
                self.assertNotIn('zelda-tab-coming-soon', tab_of(html, key))
                self.assertIn('zelda-product-checkout', panel_of(html, key))
                row = re.search(rf'<tr data-product="{key}">(.*?)</tr>', html, re.S).group(1)
                self.assertIn(f'${PRODUCTS[key][1] / 100:.2f}', row)

    def test_copy_names_both_and_claims_no_exclusivity(self):
        summary = 'On sale now as one-time purchases: Zelda IC Memo and Entity Integrity Report.'
        row = '<td>Full Zelda reports</td><td>Zelda IC Memo and Entity Integrity Report (one-time); others coming soon</td>'
        pages = {'pricing': self.client.get(reverse('billing:pricing')).content.decode()}
        for role in ('founder', 'seller'):
            self.client.force_login(self.user(role))
            pages[role] = self.client.get(reverse('billing:billing_page')).content.decode()
        for where, html in pages.items():
            with self.subTest(where=where):
                self.assertIn(summary, html)
                if where != 'pricing':
                    self.assertIn(row, html)
                for phrase in EXCLUSIVITY + ('Entity Integrity Report purchases are paused', 'No Zelda reports are on sale'):
                    self.assertNotIn(phrase, html)
        from billing.benefits import public_benefits
        self.assertIn(summary, ' '.join(public_benefits()['seller']))


@override_settings(**FAKE_STRIPE, **QA_RELEASE, **ENTITY_OFF)
class IcMemoOpenWhileEntityPausedCopyTests(Base):
    def test_copy_names_ic_memo_and_says_entity_is_paused(self):
        ready_ic_memo_worker()
        self.assertEqual(launch_reports(), {
            'on_sale': 'Zelda IC Memo', 'paused': ['Entity Integrity Report'],
            'summary': 'On sale now as one-time purchases: Zelda IC Memo. New Entity Integrity Report purchases are paused.',
            'row': 'Zelda IC Memo (one-time); others paused or coming soon'})
        self.client.force_login(self.user('seller'))
        html = self.client.get(reverse('billing:billing_page')).content.decode()
        self.assertIn('On sale now as one-time purchases: Zelda IC Memo. New Entity Integrity Report purchases are paused. '
                      'Other Zelda reports arrive with Zelda 2.0.', html)
        self.assertIn('<td>Full Zelda reports</td><td>Zelda IC Memo (one-time); others paused or coming soon</td>', html)
        for phrase in EXCLUSIVITY:
            self.assertNotIn(phrase, html)


class WordingHelperTests(TestCase):
    def test_join_names(self):
        self.assertEqual(join_names([]), '')
        self.assertEqual(join_names(['A']), 'A')
        self.assertEqual(join_names(['A', 'B']), 'A and B')
        self.assertEqual(join_names(['A', 'B', 'C']), 'A, B and C')

    def test_only_entity_can_be_paused_and_a_paused_product_is_also_coming_soon(self):
        with override_settings(**QA_RELEASE, **ENTITY_OFF):
            self.assertEqual({k for k in ALL_STRIPE_PRODUCTS if is_paused(k)}, {'entity'})
            self.assertTrue(is_coming_soon('entity'))
        with override_settings(**ENTITY_ON):
            self.assertFalse(any(is_paused(k) for k in ALL_STRIPE_PRODUCTS))
