"""Real read-only views: entitlement copy must follow gates and recorded acquisition."""
from datetime import timedelta
from unittest import mock

from bs4 import BeautifulSoup
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from matchmaking.models import Application, InvestorApplication, SellerApplication, BuyerApplication, Firm, FirmMembership, BusinessEmailVerification
from matchmaking.tests import _mock_embedding_generation
from zelda_api import quotas
from zelda_api.models import ValuationPurchase
from zelda_api.vector_models import DocumentSource, IntelligenceMemo

from .models import Subscription, ZeldaOrder, TruthDeltaCreditWallet
from .zelda_catalog import PRODUCTS


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class MembershipClarityTests(TestCase):
    def setUp(self):
        _mock_embedding_generation(self)

    def user(self, role, premium=False):
        user = get_user_model().objects.create_user(f'w02_{role}_{get_user_model().objects.count()}', password='x')
        model = {'founder': Application, 'investor': InvestorApplication,
                 'seller': SellerApplication, 'buyer': BuyerApplication}[role]
        model.objects.create(user=user, company_name=f'{user.username} Co', is_premium=premium)
        return user

    def page(self, name, user):
        self.client.force_login(user)
        response = self.client.get(reverse(name))
        self.assertEqual(response.status_code, 200)
        return response

    def subscription(self, user, role):
        return Subscription.objects.create(user=user, plan=role.upper() + '_PREMIUM', status='active',
            stripe_customer_id='cus_fixture', stripe_subscription_id=f'sub_fixture_{user.pk}')

    def doc(self, user, tier='full', status='analyzed'):
        return DocumentSource.objects.create(uploaded_by=user, filename='qa.txt', source_entity='QA Co',
            document_type='business_valuation', valuation_tier=tier, status=status)

    def test_free_and_premium_role_matrix_agrees_with_actual_tier_without_writes(self):
        for role in ('founder', 'investor', 'seller', 'buyer'):
            for premium in (False, True):
                with self.subTest(role=role, premium=premium):
                    user = self.user(role, premium)
                    if premium:
                        self.subscription(user, role)
                    before = (DocumentSource.objects.count(), ZeldaOrder.objects.count(), ValuationPurchase.objects.count())
                    response = self.page('billing:billing_page', user)
                    summary = response.context['membership']
                    self.assertContains(response, 'id="current-membership-access"')
                    self.assertEqual(summary['is_premium'], premium)
                    self.assertEqual(summary['ai_limit'], quotas.PREMIUM_CREDITS if premium else quotas.FREE_CREDITS)
                    expected = premium and role in ('investor', 'buyer')
                    self.assertEqual(summary['valuation']['is_plan_premium'], expected)
                    intake = self.page('zelda_api:valuation_request', user)
                    self.assertEqual(intake.context['valuation_access'], summary['valuation'])
                    self.assertContains(intake, 'id="valuation-upload-form"')
                    if expected:
                        self.assertContains(response, '30 of 30 full valuation requests remaining')
                        self.assertContains(intake, 'rolling 30-day allowance')
                    elif role in ('founder', 'seller'):
                        self.assertContains(intake, 'Founder and Seller Premium do not include')
                        self.assertNotContains(intake, '>upgrade to Premium<')
                    else:
                        self.assertContains(intake, '>upgrade to Premium<')
                    if premium:
                        self.assertContains(response, reverse('accounts:profile_analysis', args=[user.username]))
                    self.assertEqual(before, (DocumentSource.objects.count(), ZeldaOrder.objects.count(), ValuationPurchase.objects.count()))

    def test_public_cards_and_views_follow_the_enforced_limit_definitions(self):
        user = self.user('buyer', True)
        with mock.patch.object(quotas, 'VALUATION_INVESTOR_BUYER_MONTHLY_LIMIT', 31), mock.patch.object(quotas, 'CREDIT_WINDOW_DAYS', 35):
            pricing = self.page('billing:pricing', user)
            soup = BeautifulSoup(pricing.content, 'html.parser')
            for role in ('investor', 'buyer'):
                self.assertIn('31 full valuation requests per rolling 35 days', soup.select_one(f'[data-plan={role}]').get_text())
            for name in ('billing:billing_page', 'zelda_api:valuation_request'):
                response = self.page(name, user)
                self.assertContains(response, '31 of 31 full valuation requests remaining')
                self.assertContains(response, 'rolling 35-day allowance')
            self.assertNotIn('5,000', soup.select_one('[data-plan=firm]').get_text())

    def test_exhausted_allowance_recovers_on_the_rolling_boundary_not_invoice_date(self):
        user = self.user('investor', True)
        sub = self.subscription(user, 'investor')
        sub.current_period_end = timezone.now() + timedelta(days=2)
        sub.save(update_fields=['current_period_end'])
        now = timezone.now()
        docs = [self.doc(user) for _ in range(30)]
        old = self.doc(user)
        DocumentSource.objects.filter(pk=old.pk).update(created_at=now - timedelta(days=31))
        self.doc(user, status='error')
        self.doc(user, tier='preview')
        ValuationPurchase.objects.create(user=user, redeemed_document=docs[0], purchase_type='overage')
        with mock.patch('zelda_api.quotas.timezone.now', return_value=now):
            response = self.page('zelda_api:valuation_request', user)
            self.assertEqual(response.context['valuation_access']['remaining'], 0)
            self.assertContains(response, 'This one will be a free preview')
            self.assertContains(response, 'not a calendar-month or invoice-date reset')
            DocumentSource.objects.filter(pk=docs[1].pk).update(created_at=now - timedelta(days=31))
            response = self.page('billing:billing_page', user)
            self.assertEqual(response.context['membership']['valuation']['remaining'], 1)
            self.assertEqual(response.context['membership']['valuation']['tier'], 'full')

    def test_ai_windows_and_purchased_credits_are_reported_separately(self):
        user = self.user('buyer', True)
        old = DocumentSource.objects.create(uploaded_by=user, document_type='pitch_deck', filename='old.txt')
        DocumentSource.objects.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(days=8))
        DocumentSource.objects.create(uploaded_by=user, document_type='pitch_deck', filename='new.txt')
        self.doc(user)  # Valuation document is not a memo-analysis charge.
        TruthDeltaCreditWallet.objects.create(user=user, balance=2)
        response = self.page('billing:billing_page', user)
        summary = response.context['membership']
        self.assertEqual((summary['ai_remaining'], summary['ai_limit']), (98, 100))
        self.assertEqual((summary['weekly_remaining'], summary['weekly_limit']), (39, 40))
        self.assertEqual(summary['truth_delta_credits'], 2)
        self.assertEqual(summary['valuation']['remaining'], 29)

    def test_firm_seat_without_individual_subscription_shows_existing_access_not_checkout(self):
        user = self.user('investor', True)
        BusinessEmailVerification.objects.create(user=user, business_email='qa@w02.example', status='VERIFIED', verified_at=timezone.now())
        firm = Firm.objects.create(name='QA Firm', owner=user, verified_domain='w02.example')
        FirmMembership.objects.create(user=user, firm=firm)
        response = self.page('billing:billing_page', user)
        summary = response.context['membership']
        self.assertEqual(summary['valuation']['limit'], 250)
        self.assertEqual(summary['weekly_limit'], 70)
        self.assertContains(response, '250 full valuation requests per seat per rolling 30 days')
        self.assertNotContains(response, reverse('billing:create_checkout_session'))
        self.assertNotContains(response, 'Renews automatically')
        self.assertNotContains(response, '5,000')
        self.assertFalse(Subscription.objects.filter(user=user).exists())

    def test_billing_status_does_not_silently_grant_profile_entitlements(self):
        user = self.user('founder', False)
        self.subscription(user, 'founder')
        response = self.page('billing:billing_page', user)
        self.assertFalse(response.context['membership']['is_premium'])
        self.assertContains(response, 'Premium tool access is not enabled on your profile')
        self.assertEqual(quotas.valuation_tier_for_new_upload(user), 'preview')
        user.match_founder_profile.refresh_from_db()
        self.assertFalse(user.match_founder_profile.is_premium)

    def test_own_company_memo_link_does_not_select_a_paid_external_company_document(self):
        user = self.user('founder', True)
        own = DocumentSource.objects.create(uploaded_by=user, filename='own.txt', document_type='pitch_deck', status='analyzed')
        IntelligenceMemo.objects.create(document=own, executive_summary='Own saved evidence')
        external = DocumentSource.objects.create(uploaded_by=user, filename='external.txt', document_type='pitch_deck', status='analyzed', is_external_subject=True)
        IntelligenceMemo.objects.create(document=external, executive_summary='Other company')
        response = self.page('billing:billing_page', user)
        self.assertContains(response, reverse('zelda_api:ic_memo', args=[own.pk]))
        self.assertNotContains(response, reverse('zelda_api:ic_memo', args=[external.pk]))
        self.assertContains(response, 'A new Zelda IC Memo bought in the intelligence catalog is a separate analysis and purchase')

    def test_roleless_and_staff_intake_do_not_invent_a_premium_allowance(self):
        user = get_user_model().objects.create_user('w02_roleless', password='x')
        response = self.page('billing:billing_page', user)
        self.assertContains(response, 'Complete your profile')
        self.assertNotContains(response, 'id="current-membership-access"')
        user.is_staff = True
        user.save(update_fields=['is_staff'])
        response = self.page('zelda_api:valuation_request', user)
        self.assertContains(response, 'Staff full-valuation access is enabled')
        self.assertNotContains(response, '>upgrade to Premium<')

    def test_history_does_not_infer_acquisition_from_current_or_changed_plan(self):
        for role in ('founder', 'seller', 'investor', 'buyer'):
            with self.subTest(role=role):
                user = self.user(role, True)
                document = self.doc(user)
                response = self.page('zelda_api:valuation_history', user)
                self.assertEqual(response.context['reports'][0]['provenance_label'], 'Full report — original acquisition not recorded')
                profile = getattr(user, dict(founder='match_founder_profile', seller='match_seller_profile', investor='match_investor_profile', buyer='match_buyer_profile')[role])
                profile.is_premium = False
                profile.save(update_fields=['is_premium'])
                self.assertEqual(self.page('zelda_api:valuation_history', user).context['reports'][0]['provenance_label'], response.context['reports'][0]['provenance_label'])
                document.refresh_from_db()
                self.assertEqual(document.valuation_tier, 'full')

    def test_history_uses_owned_paid_order_or_unlock_records_without_granting_access(self):
        user = self.user('seller')
        other = self.user('buyer')
        for product in ('valuation', 'three_pack', 'complete_bundle'):
            document = self.doc(user)
            order = ZeldaOrder.objects.create(user=user, source_document=document, valuation_document=document,
                product=product, reports=['valuation'], amount=PRODUCTS[product][1], status='ready', paid_at=timezone.now())
            response = self.page('zelda_api:valuation_history', user)
            row = next(r for r in response.context['reports'] if r['document'].pk == document.pk)
            self.assertEqual(row['provenance_label'], 'Purchased via ' + PRODUCTS[product][0])
            self.assertContains(response, reverse('billing:zelda_order', args=[order.pk]))
        for changes in ({'paid_at': None}, {'status': 'canceled'}, {'status': 'awaiting_payment'}, {'user': other}, {'reports': ['ic_memo']}):
            document = self.doc(user)
            attrs = dict(user=user, source_document=document, valuation_document=document, product='valuation',
                         reports=['valuation'], amount=99, status='ready', paid_at=timezone.now())
            attrs.update(changes)
            invalid = ZeldaOrder.objects.create(**attrs)
            response = self.page('zelda_api:valuation_history', user)
            row = next(r for r in response.context['reports'] if r['document'].pk == document.pk)
            self.assertIsNone(row['paid_order'])
            self.assertNotContains(response, reverse('billing:zelda_order', args=[invalid.pk]))
        unrecorded = self.doc(user)
        ValuationPurchase.objects.create(user=other, redeemed_document=unrecorded, purchase_type='report')
        response = self.page('zelda_api:valuation_history', user)
        row = next(r for r in response.context['reports'] if r['document'].pk == unrecorded.pk)
        self.assertIsNone(row['purchase'])
        preview = self.doc(user, tier='preview')
        ValuationPurchase.objects.create(user=user, redeemed_document=preview, purchase_type='report')
        response = self.page('zelda_api:valuation_history', user)
        row = next(r for r in response.context['reports'] if r['document'].pk == preview.pk)
        self.assertEqual(row['provenance_label'], 'Purchased')
        preview.refresh_from_db()
        self.assertEqual(preview.valuation_tier, 'preview')

    def test_buyer_dashboard_exposes_the_existing_valuation_intake(self):
        user = self.user('buyer', True)
        response = self.page('matchmaking:buyer_dashboard', user)
        soup = BeautifulSoup(response.content, 'html.parser')
        self.assertIsNotNone(soup.select_one(f'.dashboard-header a[href="{reverse("zelda_api:valuation_request")}"]'))
