"""Role-specific service links must agree with the catalog and analytics gate."""
from html.parser import HTMLParser
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.template.loader import render_to_string
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse

from billing.zelda_catalog import role_catalog
from matchmaking.models import (
    Application, BuyerApplication, InvestorApplication, SellerApplication,
)
from matchmaking.tests import _mock_embedding_generation


class ProductShortcuts(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.products = []
        self.upcoming = 0
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == 'button' and 'data-zelda-product' in attributes:
            self.products.append(attributes['data-zelda-product'])
        if tag == 'button' and attributes.get('data-zelda-tab') == 'coming-soon':
            self.upcoming += 1


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class RoleServiceNavigationTests(TestCase):
    def setUp(self):
        _mock_embedding_generation(self)
        self.profiles = {}
        for role in ('founder', 'investor', 'seller', 'buyer'):
            user = get_user_model().objects.create_user('service_' + role, password='x')
            common = dict(user=user, email=role + '@example.invalid',
                          company_name=role.title() + ' Co', is_premium=True)
            if role == 'founder':
                profile = Application.objects.create(
                    **common, founder_name='Founder', description='Software',
                    sector='SaaS', stage='Seed', is_private=False)
            elif role == 'investor':
                profile = InvestorApplication.objects.create(
                    **common, full_name='Investor', investment_focus='SaaS',
                    investment_stage='Seed', is_private=False)
            elif role == 'seller':
                profile = SellerApplication.objects.create(
                    **common, seller_name='Seller', description='Software business')
            else:
                profile = BuyerApplication.objects.create(
                    **common, full_name='Buyer', acquisition_thesis='Software businesses')
            self.profiles[role] = profile

    def navigation(self, role):
        user = self.profiles[role].user
        request = RequestFactory().get('/')
        request.user = user
        return render_to_string('includes/main_navigation.html', {'user': user, 'request': request})

    def test_shortcuts_point_to_each_roles_available_products_and_upcoming_list(self):
        for role, profile in self.profiles.items():
            with self.subTest(role=role):
                shortcuts = ProductShortcuts(self.navigation(role))
                products = role_catalog(profile.user)
                self.assertEqual(shortcuts.products, [p['key'] for p in products if not p['coming_soon']])
                self.assertEqual(shortcuts.upcoming, int(any(p['coming_soon'] for p in products)))

    def test_investor_and_buyer_see_the_upcoming_group_for_diligence(self):
        for role in ('investor', 'buyer'):
            with self.subTest(role=role):
                html = self.navigation(role)
                self.assertEqual(ProductShortcuts(html).products, [])
                self.assertIn('Coming soon', html)
                self.assertNotIn('Entity Integrity Report', html)
                self.assertNotIn('Zelda Complete Intelligence Bundle', html)

    def test_investor_own_profile_opens_investor_discovery(self):
        user = self.profiles['investor'].user
        self.client.force_login(user)
        response = self.client.get(reverse('accounts:profile', args=[user.username]))
        self.assertContains(response, 'Open Investor Dashboard')
        self.assertNotContains(response, 'Open Zelda Dashboard')
        destination = reverse('matchmaking:investor_dashboard')
        self.assertContains(response, 'href="' + destination + '"')
        self.assertEqual(self.client.get(destination).status_code, 200)
        # A corrected link must not relax the wrong-role dashboard boundary.
        self.assertEqual(self.client.get(reverse('matchmaking:founder_dashboard')).status_code, 403)

    def test_investor_dashboard_link_is_not_offered_on_someone_elses_profile(self):
        investor = self.profiles['investor'].user
        self.client.force_login(self.profiles['buyer'].user)
        response = self.client.get(reverse('accounts:profile', args=[investor.username]))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'Open Investor Dashboard')
        self.assertNotContains(response, 'Open Zelda Dashboard')

    def test_paid_investor_and_buyer_see_their_analytics_without_seller_upsell(self):
        for role in ('investor', 'buyer'):
            user = self.profiles[role].user
            self.client.force_login(user)
            with self.subTest(role=role):
                response = self.client.get(reverse('accounts:profile_analysis', args=[user.username]))
                self.assertEqual(response.status_code, 200)
                self.assertFalse(response.context['profile_analysis_locked'])
                self.assertFalse(response.context['is_premium_insights'])
                self.assertContains(response, role.title() + ' Analytics')
                self.assertContains(response, 'Engagement Summary')
                self.assertContains(response, 'Intro Requests Sent')
                self.assertContains(response, 'Last Month')
                self.assertNotContains(response, 'Unlock Seller Insights')
                self.assertNotContains(response, 'None</h3>')
                self.assertNotContains(response, 'Marketplace Score')
                self.assertNotContains(response, 'Profile Funnel')
                self.assertNotIn('funnel_stats', response.context)

    def test_free_investor_and_buyer_keep_their_role_appropriate_paywall(self):
        for role in ('investor', 'buyer'):
            profile = self.profiles[role]
            profile.is_premium = False
            profile.save(update_fields=['is_premium'])
            self.client.force_login(profile.user)
            with self.subTest(role=role):
                response = self.client.get(reverse('accounts:profile_analysis', args=[profile.user.username]))
                self.assertTrue(response.context['profile_analysis_locked'])
                self.assertContains(response, 'Unlock ' + role.title() + ' Analytics')
                self.assertNotContains(response, 'Engagement Summary')
                self.assertNotContains(response, 'Last Month')

    @patch('zelda_api.peer_benchmark.create_monthly_benchmark', return_value=(None, False))
    def test_paid_founder_and_seller_keep_their_own_insights(self, benchmark):
        for role in ('founder', 'seller'):
            user = self.profiles[role].user
            self.client.force_login(user)
            with self.subTest(role=role):
                response = self.client.get(reverse('accounts:profile_analysis', args=[user.username]))
                self.assertTrue(response.context['is_premium_insights'])
                self.assertContains(response, role.title() + ' Insights')
                self.assertContains(response, 'Marketplace Score')
                self.assertNotContains(response, 'Unlock Seller Insights')

    def test_other_accounts_cannot_read_private_analytics(self):
        investor = self.profiles['investor'].user
        self.client.force_login(self.profiles['buyer'].user)
        response = self.client.get(reverse('accounts:profile_analysis', args=[investor.username]))
        self.assertRedirects(response, reverse('accounts:profile', args=[investor.username]),
                             fetch_redirect_response=False)
