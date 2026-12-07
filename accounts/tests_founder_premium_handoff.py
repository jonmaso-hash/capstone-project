"""Founder Premium handoff: Membership -> Founder Insights, and the Free gate."""
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from matchmaking.models import Application

User = get_user_model()


class FounderPremiumHandoffTests(TestCase):
    def setUp(self):
        from matchmaking.tests import _mock_embedding_generation
        _mock_embedding_generation(self)

    def founder(self, name, premium):
        user = User.objects.create_user(name, password='x')
        Application.objects.create(user=user, company_name=f'{name} Co', founder_name='F', email=f'{name}@ex.com',
                                   description='A company.', sector='SaaS', stage='Seed', is_premium=premium)
        return user

    def test_free_founder_sees_the_gate_and_no_breakdown(self):
        user = self.founder('free_f', premium=False)
        self.client.force_login(user)
        page = self.client.get(reverse('accounts:profile_analysis', args=[user.username]))
        self.assertContains(page, 'Upgrade to see your private performance analytics')
        self.assertNotContains(page, 'data-profile-views-scope')
        membership = self.client.get(reverse('billing:billing_page')).content.decode()
        self.assertNotIn(reverse('accounts:profile_analysis', args=[user.username]), membership)

    def test_premium_owner_reaches_founder_insights_from_membership(self):
        user = self.founder('pro_f', premium=True)
        self.client.force_login(user)
        membership = self.client.get(reverse('billing:billing_page')).content.decode()
        insights_url = reverse('accounts:profile_analysis', args=[user.username])
        self.assertIn(f'href="{insights_url}"', membership)
        self.assertIn('>Founder Insights<', membership)
        page = self.client.get(insights_url)
        self.assertNotContains(page, 'Upgrade to see your private performance analytics')
        self.assertContains(page, 'Private breakdown by time window, visible only to you.')
        self.assertContains(page, 'Visitors see only your total view count on your public profile.')

    def test_scope_note_follows_the_public_count_setting(self):
        from usersettings.models import UserSettings
        user = self.founder('pro_hidden', premium=True)
        settings = UserSettings.for_user(user)
        settings.show_profile_view_count = False
        settings.save()
        self.client.force_login(user)
        page = self.client.get(reverse('accounts:profile_analysis', args=[user.username]))
        self.assertContains(page, 'Visitors do not see your view count; you turned it off in Settings.')

    def test_insights_stay_owner_only(self):
        owner = self.founder('pro_owner', premium=True)
        other = self.founder('pro_other', premium=True)
        self.client.force_login(other)
        response = self.client.get(reverse('accounts:profile_analysis', args=[owner.username]))
        self.assertEqual(response.status_code, 302)
