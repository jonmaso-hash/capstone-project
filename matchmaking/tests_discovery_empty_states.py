from datetime import timedelta

from bs4 import BeautifulSoup
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from jobs.models import JobListing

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
        step = BeautifulSoup(page.content, 'html.parser').select_one('#dashboard-next-action')
        self.assertEqual(step['href'], reverse('usersettings:home') + '#archive-delete')
        home = self.client.get(reverse('pages:home'))
        self.assertContains(home, 'Your founder profile is archived.')
        home_step = BeautifulSoup(home.content, 'html.parser').select_one('#home-next-action')
        self.assertEqual(home_step['href'], step['href'])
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


class DiscoveryNavigationInventoryTests(TestCase):
    def test_empty_bulletin_and_job_links_return_when_listings_become_visible(self):
        user = get_user_model().objects.create_user('inventory-owner')
        self.client.force_login(user)
        profile, = Application.objects.bulk_create([
            Application(user=user, company_name='Hidden startup', archived_at=timezone.now()),
        ])
        job = JobListing.objects.create(poster=user, title='Designer', company_name='Startup',
                                        expires_at=timezone.now() - timedelta(days=1))
        bulletin_url = reverse('matchmaking:bulletin_board')
        jobs_url = reverse('jobs:index')

        def navigation_links():
            response = self.client.get(reverse('pages:home'))
            soup = BeautifulSoup(response.content, 'html.parser')
            return {link['href'] for link in soup.select('nav[aria-label="Main Navigation"] a[href]')}

        self.assertNotIn(bulletin_url, navigation_links())
        self.assertNotIn(jobs_url, navigation_links())
        Application.objects.filter(pk=profile.pk).update(archived_at=None)
        JobListing.objects.filter(pk=job.pk).update(expires_at=timezone.now() + timedelta(days=1))
        self.assertTrue({bulletin_url, jobs_url} <= navigation_links())
