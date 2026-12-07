"""Founder dashboard: the investor name opens the investor's profile, with the match basis stated."""
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from matchmaking.models import Application, InvestorApplication

User = get_user_model()


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class FounderInvestorLinkTests(TestCase):
    def setUp(self):
        from matchmaking.tests import _mock_embedding_generation
        _mock_embedding_generation(self)
        self.founder_user = User.objects.create_user('fil_founder', password='x')
        self.app = Application.objects.create(
            user=self.founder_user, company_name='LinkCo Robotics', founder_name='F', email='f@t.com',
            description='LinkCo builds robots for logistics warehouses and distribution.',
            sector='Robotics', stage='Series A', description_vector=[0.2, 0.1],
        )
        self.inv_user = User.objects.create_user('fil_investor', password='x')
        self.inv = InvestorApplication.objects.create(
            user=self.inv_user, full_name='I', company_name='Northfund', email='i@t.com',
            investment_focus='Robotics, logistics', investment_stage='Series A',
        )
        self.inv.focus_vector = [0.2, 0.1]
        self.inv.save(update_fields=['focus_vector'])

    def dashboard(self):
        self.client.force_login(self.founder_user)
        with mock.patch('matchmaking.views.calculate_similarity', return_value=0.6):
            return self.client.get(reverse('matchmaking:founder_dashboard'))

    def test_investor_name_links_to_profile_and_states_the_basis(self):
        response = self.dashboard()
        html = response.content.decode()
        profile_url = reverse('accounts:profile', args=['fil_investor'])
        self.assertIn(f'<a href="{profile_url}" class="text-reset investor-profile-link"', html)
        self.assertIn('Why this match:', html)
        self.assertIn('Sector — ', html)
        self.assertIn('stage (Series A)', html)
        self.assertNotIn('your stated focus', html)          # investor-facing wording stays on their side
        # The intro request stays a POST on the card.
        self.assertIn(reverse('matchmaking:request_intro_from_founder', args=[self.inv.id]), html)
        # Bands, not scores: the internal number is never rendered.
        match = response.context['matches'][0]['match']
        self.assertNotIn(f'{match.score:.1f}', html.split('Why this match:')[1][:400])

    def test_the_link_opens_the_profile_for_the_founder(self):
        self.dashboard()
        response = self.client.get(reverse('accounts:profile', args=['fil_investor']))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Northfund')
