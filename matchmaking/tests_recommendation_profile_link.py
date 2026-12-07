"""Recommended Companies: the company name opens the founder's read-only profile."""
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from matchmaking.models import Application, InvestorApplication

User = get_user_model()


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class RecommendationProfileLinkTests(TestCase):
    def setUp(self):
        from matchmaking.tests import _mock_embedding_generation
        _mock_embedding_generation(self)
        self.founder_user = User.objects.create_user('rpl_founder', password='x')
        self.app = Application.objects.create(
            user=self.founder_user, company_name='LinkCo Robotics', founder_name='F', email='f@t.com',
            description='LinkCo builds robots for logistics warehouses and distribution.',
            sector='Robotics', stage='Series A',
        )
        self.inv_user = User.objects.create_user('rpl_investor', password='x')
        inv = InvestorApplication.objects.create(
            user=self.inv_user, full_name='I', company_name='Fund', email='i@t.com',
            investment_focus='Robotics, logistics', investment_stage='Series A',
        )
        inv.focus_vector = [0.2, 0.1]
        inv.save(update_fields=['focus_vector'])
        self.app.description_vector = [0.2, 0.1]
        self.app.save(update_fields=['description_vector'])
        self.inv = inv

    def dashboard(self):
        self.client.force_login(self.inv_user)
        with mock.patch('matchmaking.views.calculate_similarity', return_value=0.6):
            return self.client.get(reverse('matchmaking:investor_dashboard'))

    def test_company_name_links_to_the_founder_profile(self):
        html = self.dashboard().content.decode()
        profile_url = reverse('accounts:profile', args=['rpl_founder'])
        self.assertIn(f'<a href="{profile_url}" class="text-reset text-decoration-none recommendation-profile-link"', html)
        self.assertIn('>LinkCo Robotics</a></h3>', html)
        # The introduction stays a POST on the card, not on the profile.
        self.assertIn(reverse('matchmaking:request_intro', args=[self.app.id, self.inv.id]), html)

    def test_the_link_opens_the_profile_for_the_investor(self):
        self.dashboard()
        response = self.client.get(reverse('accounts:profile', args=['rpl_founder']))
        self.assertContains(response, 'LinkCo Robotics')
