from bs4 import BeautifulSoup
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from .models import Application


class DiscoveryEmptyStateTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.owner = users.create_user('discovery-owner')
        cls.profile, *_ = Application.objects.bulk_create([
            Application(user=cls.owner, company_name='Seed Example', description='Work on robotics',
                        geography='San Diego'),
            Application(user=users.create_user('discovery-extra'), company_name='Extra Example',
                        description='Test description', extra_info='Robotics', geography='San Diego'),
            Application(user=users.create_user('discovery-location'), company_name='Location Example',
                        geography='Robotics, San Diego'),
            Application(user=users.create_user('discovery-other'), company_name='Other Example',
                        description='Robotics', geography='Austin'),
        ])

    def test_archived_dashboard_links_to_reactivation_settings(self):
        self.profile.archive()
        self.client.force_login(self.owner)
        page = self.client.get(reverse('matchmaking:founder_dashboard'))
        self.assertContains(page, 'Your founder profile is archived.')
        alert = BeautifulSoup(page.content, 'html.parser').select_one('.alert-warning')
        self.assertEqual(alert.a['href'], reverse('usersettings:home') + '#archive-delete')
        self.assertNotContains(page, 'Review profile criteria')
        self.profile.refresh_from_db()
        self.assertTrue(self.profile.is_archived)

    def test_zero_recommendations_links_to_investor_search_instead_of_blank_list(self):
        self.client.force_login(self.owner)
        page = self.client.get(reverse('matchmaking:founder_dashboard'))
        self.assertContains(page, 'No recommended investors yet')
        self.assertNotContains(page, 'Your founder profile is archived.')
        soup = BeautifulSoup(page.content, 'html.parser')
        self.assertIsNotNone(soup.select_one(f'a[href="{reverse("accounts:ai_search_page")}?scope=investors"]'))
        self.assertIsNone(soup.select_one('a[href="#recommendations"]'))

    def test_keywords_apply_to_description_and_additional_info_independently_of_location(self):
        page = self.client.get(reverse('matchmaking:global_search'), {'state': 'robotics', 'location': 'San Diego'})
        self.assertEqual({profile.company_name for profile in page.context['results']}, {'Seed Example', 'Extra Example'})
        self.assertContains(page, 'Keywords: <strong>"robotics"</strong>', html=False)
        self.assertContains(page, 'Location: <strong>San Diego</strong>', html=False)
        soup = BeautifulSoup(page.content, 'html.parser')
        self.assertEqual(soup.select_one('#smart-filter-keywords')['value'], 'robotics')
        self.assertEqual(soup.select_one('#smart-filter-location')['value'], 'San Diego')
