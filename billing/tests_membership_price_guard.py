"""
Launch membership prices: $25 Founder/Seller, $50 Investor/Buyer, 50% off the first month by promo code.

Checkout must charge only what the page quotes, so the configured Stripe price is confirmed
(active, recurring, monthly, USD, exact amount) before a checkout session or consent row exists.
On 2026-12-12 production pointed at price ids that did not resolve in its live Stripe account.
"""
import io
from unittest import mock

import stripe
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from billing import pricing
from billing.membership_prices import MembershipPriceMismatch, price_problems, verify_membership_price
from billing.models import SubscriptionConsent
from matchmaking.models import Application, BuyerApplication, InvestorApplication, SellerApplication
from matchmaking.tests import _mock_embedding_generation

from .tests import FAKE_STRIPE_SETTINGS

User = get_user_model()

AMOUNTS = {'FOUNDER_PREMIUM': 2500, 'SELLER_PREMIUM': 2500, 'INVESTOR_PREMIUM': 5000, 'BUYER_PREMIUM': 5000}
PRICE_IDS = {'FOUNDER_PREMIUM': 'price_founder_fake', 'SELLER_PREMIUM': 'price_seller_fake',
             'INVESTOR_PREMIUM': 'price_investor_fake', 'BUYER_PREMIUM': 'price_buyer_fake'}


def stripe_price(amount, **overrides):
    price = {'id': 'price_x', 'object': 'price', 'active': True, 'type': 'recurring', 'currency': 'usd',
             'unit_amount': amount, 'billing_scheme': 'per_unit', 'product': 'prod_x',
             'recurring': {'interval': 'month', 'interval_count': 1, 'usage_type': 'licensed'}}
    recurring = overrides.pop('recurring', None)
    price.update(overrides)
    if recurring:
        price['recurring'] = dict(price['recurring'], **recurring)
    return price


class PromoMathTests(SimpleTestCase):
    def test_first_invoice_is_half_of_the_monthly_price(self):
        self.assertEqual(pricing.promo_price_usd(25), '12.50')
        self.assertEqual(pricing.promo_price_usd(50), '25')

    def test_no_promotion_means_no_promo_price(self):
        with mock.patch('billing.pricing.FIRST_MONTH_PROMO_PERCENT_OFF', None):
            self.assertIsNone(pricing.promo_price_usd(25))
            self.assertIsNone(pricing.subscription_prices()['founder_promo_price'])


class PriceProblemsTests(SimpleTestCase):
    def test_the_exact_monthly_usd_price_matches_every_plan(self):
        for plan, amount in AMOUNTS.items():
            with self.subTest(plan=plan):
                self.assertEqual(price_problems(plan, stripe_price(amount)), [])

    def test_every_kind_of_mismatch_is_named(self):
        cases = {
            'inactive': stripe_price(2500, active=False),
            'one_time': stripe_price(2500, type='one_time'),
            'currency': stripe_price(2500, currency='mxn'),
            'yearly': stripe_price(2500, recurring={'interval': 'year'}),
            'every 3 months': stripe_price(2500, recurring={'interval_count': 3}),
            'metered': stripe_price(2500, recurring={'usage_type': 'metered'}),
            'tiered': stripe_price(2500, billing_scheme='tiered'),
            'old $99 price': stripe_price(9900),
            'investor amount on founder': stripe_price(5000),
        }
        for label, price in cases.items():
            with self.subTest(label):
                self.assertTrue(price_problems('FOUNDER_PREMIUM', price))


@override_settings(**FAKE_STRIPE_SETTINGS)
class VerifyMembershipPriceTests(SimpleTestCase):
    @mock.patch('stripe.Price.retrieve')
    def test_a_matching_price_returns_its_id(self, retrieve):
        retrieve.return_value = stripe_price(5000)
        self.assertEqual(verify_membership_price('INVESTOR_PREMIUM'), 'price_investor_fake')
        retrieve.assert_called_once_with('price_investor_fake')

    @mock.patch('stripe.Price.retrieve')
    def test_an_id_that_does_not_resolve_is_refused(self, retrieve):
        retrieve.side_effect = stripe.error.InvalidRequestError("No such price: 'price_founder_fake'", 'id')
        with self.assertRaisesRegex(MembershipPriceMismatch, 'does not resolve'):
            verify_membership_price('FOUNDER_PREMIUM')

    @override_settings(STRIPE_BUYER_PRICE_ID='')
    def test_an_unset_id_is_refused_without_calling_stripe(self):
        with mock.patch('stripe.Price.retrieve') as retrieve:
            with self.assertRaisesRegex(MembershipPriceMismatch, 'STRIPE_BUYER_PRICE_ID is not set'):
                verify_membership_price('BUYER_PREMIUM')
        retrieve.assert_not_called()

    def test_firm_is_not_an_individual_plan(self):
        with self.assertRaises(MembershipPriceMismatch):
            verify_membership_price('INVESTOR_FIRM')


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'], **FAKE_STRIPE_SETTINGS)
class CheckoutChargesTheQuotedPriceTests(TestCase):
    def setUp(self):
        _mock_embedding_generation(self)
        self.users = {}
        u = self.users['FOUNDER_PREMIUM'] = User.objects.create_user('g_founder', password='x')
        Application.objects.create(user=u, founder_name='F', email='f@t.test', company_name='FCo', sector='SaaS',
                                   stage='Seed', description='d', is_private=False)
        u = self.users['INVESTOR_PREMIUM'] = User.objects.create_user('g_investor', password='x')
        InvestorApplication.objects.create(user=u, full_name='I', email='i@t.test', company_name='ICo',
                                           investment_focus='SaaS', investment_stage='Seed', is_private=False)
        u = self.users['SELLER_PREMIUM'] = User.objects.create_user('g_seller', password='x')
        SellerApplication.objects.create(user=u, seller_name='S', email='s@t.test', company_name='SCo', description='d')
        u = self.users['BUYER_PREMIUM'] = User.objects.create_user('g_buyer', password='x')
        BuyerApplication.objects.create(user=u, full_name='B', email='b@t.test', company_name='BCo', acquisition_thesis='t')

    def _post(self, plan):
        self.client.force_login(self.users[plan])
        return self.client.post(reverse('billing:create_checkout_session'), {'agree_to_renewal': 'on'})

    @mock.patch('billing.views.stripe.checkout.Session.create')
    @mock.patch('stripe.Price.retrieve')
    def test_each_role_checks_out_at_its_launch_price_with_promo_codes_allowed(self, retrieve, create):
        create.return_value = mock.Mock(id='cs_test_x', url='https://checkout.stripe.com/c/x')
        for plan, amount in AMOUNTS.items():
            with self.subTest(plan=plan):
                retrieve.reset_mock(); create.reset_mock()
                retrieve.return_value = stripe_price(amount)
                response = self._post(plan)
                self.assertRedirects(response, 'https://checkout.stripe.com/c/x', fetch_redirect_response=False)
                retrieve.assert_called_once_with(PRICE_IDS[plan])
                kwargs = create.call_args.kwargs
                self.assertEqual(kwargs['line_items'], [{'price': PRICE_IDS[plan], 'quantity': 1}])
                self.assertTrue(kwargs['allow_promotion_codes'])
                self.assertEqual(kwargs['adaptive_pricing'], {'enabled': False})
                self.assertEqual(kwargs['mode'], 'subscription')
                consent = SubscriptionConsent.objects.filter(user=self.users[plan]).get()
                self.assertEqual(consent.price_usd * 100, amount)
                self.assertIn(f'${amount // 100} per month', consent.terms_text)

    @mock.patch('billing.views.stripe.checkout.Session.create')
    @mock.patch('stripe.Price.retrieve')
    def test_a_stale_price_is_refused_before_anything_is_recorded(self, retrieve, create):
        retrieve.return_value = stripe_price(9900)  # the old $99 price
        response = self._post('FOUNDER_PREMIUM')
        self.assertRedirects(response, reverse('billing:billing_page'), fetch_redirect_response=False)
        create.assert_not_called()
        self.assertFalse(SubscriptionConsent.objects.exists())

    @mock.patch('billing.views.stripe.checkout.Session.create')
    @mock.patch('stripe.Price.retrieve')
    def test_an_unresolvable_price_is_refused(self, retrieve, create):
        retrieve.side_effect = stripe.error.InvalidRequestError("No such price: 'price_investor_fake'", 'id')
        response = self._post('INVESTOR_PREMIUM')
        self.assertRedirects(response, reverse('billing:billing_page'), fetch_redirect_response=False)
        create.assert_not_called()
        self.assertFalse(SubscriptionConsent.objects.exists())

    @mock.patch('billing.views.stripe.checkout.Session.create')
    @mock.patch('stripe.Price.retrieve')
    def test_stripe_being_unreachable_is_refused_not_a_500(self, retrieve, create):
        retrieve.side_effect = stripe.error.APIConnectionError('down')
        response = self._post('BUYER_PREMIUM')
        self.assertEqual(response.status_code, 302)
        create.assert_not_called()


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'], **FAKE_STRIPE_SETTINGS)
class LaunchCopyTests(TestCase):
    def test_public_pricing_quotes_launch_prices_and_offer(self):
        html = self.client.get(reverse('billing:pricing')).content.decode()
        for role, price, first in (('founder', 25, '12.50'), ('seller', 25, '12.50'), ('investor', 50, '25'), ('buyer', 50, '25')):
            with self.subTest(role=role):
                self.assertIn(f'data-plan="{role}"', html)
                self.assertIn(f'(${first}, then ${price}/mo)', html)
        self.assertNotIn('$99/mo', html)
        self.assertNotIn('$250/mo', html)

    def test_signed_in_upgrade_copy_states_first_invoice_and_renewal(self):
        _mock_embedding_generation(self)
        user = User.objects.create_user('copy_founder', password='x')
        Application.objects.create(user=user, founder_name='F', email='c@t.test', company_name='CCo', sector='SaaS',
                                   stage='Seed', description='d', is_private=False)
        self.client.force_login(user)
        html = self.client.get(reverse('billing:billing_page')).content.decode()
        self.assertIn('$12.50 for the first month before tax, then $25/month', html)
        self.assertIn('Renews automatically at $25 per month', html)


def _command(*args):
    out = io.StringIO()
    try:
        call_command('check_membership_prices', *args, stdout=out)
        code = 0
    except SystemExit as exc:
        code = exc.code
    return code, out.getvalue()


@override_settings(**FAKE_STRIPE_SETTINGS)
class CheckMembershipPricesCommandTests(SimpleTestCase):
    def _prices(self, price_id):
        plan = {v: k for k, v in PRICE_IDS.items()}.get(price_id)
        if not plan:
            raise stripe.error.InvalidRequestError(f'No such price: {price_id!r}', 'id')
        return stripe_price(AMOUNTS[plan], id=price_id, product=f'prod_{plan}')

    @mock.patch('stripe.Product.retrieve', side_effect=lambda pid: {'id': pid, 'name': pid, 'active': True})
    def test_all_four_matching_prices_pass(self, _product):
        with mock.patch('stripe.Price.retrieve', side_effect=self._prices):
            code, out = _command()
        self.assertEqual(code, 0, out)
        self.assertEqual(sum(line.startswith('PASS ') for line in out.splitlines()), 4)
        self.assertIn('RESULT PASS', out)
        self.assertIn('Stripe mode: TEST', out)

    @override_settings(STRIPE_INVESTOR_PRICE_ID='price_1UF6M7stale')
    @mock.patch('stripe.Product.retrieve', side_effect=lambda pid: {'id': pid, 'name': pid, 'active': True})
    def test_an_unresolvable_id_fails_the_check(self, _product):
        with mock.patch('stripe.Price.retrieve', side_effect=self._prices):
            code, out = _command()
        self.assertEqual(code, 1)
        self.assertIn('FAIL INVESTOR_PREMIUM', out)
        self.assertIn('RESULT FAIL', out)

    def _promo(self, coupon):
        promo = {'id': 'promo_1', 'code': 'LAUNCH50', 'active': True, 'coupon': coupon, 'restrictions': {}}
        listing = mock.Mock(); listing.auto_paging_iter.return_value = [promo]
        return listing

    @mock.patch('stripe.Product.retrieve', side_effect=lambda pid: {'id': pid, 'name': pid, 'active': True})
    def test_a_once_only_half_off_promo_passes_and_states_first_invoices(self, _product):
        coupon = {'id': 'co_1', 'valid': True, 'percent_off': 50, 'duration': 'once'}
        with mock.patch('stripe.Price.retrieve', side_effect=self._prices), \
                mock.patch('stripe.PromotionCode.list', return_value=self._promo(coupon)), \
                mock.patch('stripe.Coupon.retrieve', return_value=coupon):
            code, out = _command('--promo-code', 'LAUNCH50')
        self.assertEqual(code, 0, out)
        self.assertIn('Founder $12.50', out)
        self.assertIn('Investor $25', out)

    @mock.patch('stripe.Product.retrieve', side_effect=lambda pid: {'id': pid, 'name': pid, 'active': True})
    def test_a_promo_that_discounts_every_renewal_fails(self, _product):
        coupon = {'id': 'co_1', 'valid': True, 'percent_off': 50, 'duration': 'forever'}
        with mock.patch('stripe.Price.retrieve', side_effect=self._prices), \
                mock.patch('stripe.PromotionCode.list', return_value=self._promo(coupon)), \
                mock.patch('stripe.Coupon.retrieve', return_value=coupon):
            code, out = _command('--promo-code', 'LAUNCH50')
        self.assertEqual(code, 1)
        self.assertIn("duration is 'forever'", out)


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'], **FAKE_STRIPE_SETTINGS)
class SubscribeFormMayReachStripeTests(TestCase):
    """
    The Subscribe form POSTs to our checkout view, which redirects to Stripe Checkout. Browsers apply
    form-action to that redirect, so with the site-wide form-action 'self' the button silently did
    nothing (found 2026-12-12 in a real Chrome walk). Only the membership page gets the exception.
    """

    @staticmethod
    def _form_action(response):
        header = response.headers.get('Content-Security-Policy', '')
        return next((d.strip() for d in header.split(';') if d.strip().startswith('form-action')), '')

    def test_membership_page_allows_stripe_checkout_and_portal(self):
        _mock_embedding_generation(self)
        user = User.objects.create_user('csp_founder', password='x')
        Application.objects.create(user=user, founder_name='F', email='csp@t.test', company_name='CspCo',
                                   sector='SaaS', stage='Seed', description='d', is_private=False)
        self.client.force_login(user)
        response = self.client.get(reverse('billing:billing_page'))
        self.assertEqual(response.status_code, 200)
        directive = self._form_action(response)
        self.assertIn("'self'", directive)
        self.assertIn('https://checkout.stripe.com', directive)
        self.assertIn('https://billing.stripe.com', directive)
        report_only = response.headers.get('Content-Security-Policy-Report-Only', '')
        self.assertIn('https://checkout.stripe.com', report_only)

    def test_other_pages_keep_form_action_self(self):
        response = self.client.get(reverse('billing:pricing'))
        self.assertEqual(self._form_action(response), "form-action 'self'")
