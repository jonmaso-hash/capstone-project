from bs4 import BeautifulSoup
from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse

from matchmaking.models import Application, InvestorApplication


class ZeldaSearchWorkspaceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.viewer = users.create_user('workspace-reader')
        Application.objects.bulk_create([
            Application(user=users.create_user('aerospace-founder'), company_name='Aerospace Systems'),
            Application(user=users.create_user('aerospace-hidden'), company_name='Aerospace Private', is_private=True),
        ])
        InvestorApplication.objects.bulk_create([
            InvestorApplication(user=users.create_user('fund-analyst'), company_name='Orbit Capital',
                                investment_focus='Aerospace'),
        ])

    def test_workspace_can_post_to_the_real_api_with_csrf(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.viewer)
        page = client.get(reverse('accounts:ai_search_page'), {'scope': 'investors'})
        self.assertEqual(page.status_code, 200)
        form = BeautifulSoup(page.content, 'html.parser').select_one('#zelda-search-form')
        self.assertEqual(form['action'], reverse('accounts:search_api'))
        self.assertEqual(form['method'], 'post')
        self.assertEqual([element['name'] for element in form.select('input:checked')], ['investors'])
        self.assertContains(page, 'Use Smart Filter')
        csrf = form.select_one('[name="csrfmiddlewaretoken"]')['value']
        response = client.post(form['action'], {
            'q': 'aerospace', 'founders': False, 'investors': True, 'bulletins': False,
        }, content_type='application/json', headers={'X-CSRFToken': csrf})
        self.assertEqual(response.status_code, 200)
        self.assertEqual([item['title'] for item in response.json()['results']], ['Investor: Orbit Capital'])

        response = client.post(form['action'], {
            'q': 'aerospace', 'founders': True, 'investors': False, 'bulletins': False,
        }, content_type='application/json', headers={'X-CSRFToken': csrf})
        self.assertEqual(response.status_code, 200)
        urls = [item['url'] for item in response.json()['results']]
        self.assertEqual(urls, [reverse('accounts:profile', args=['aerospace-founder'])])
