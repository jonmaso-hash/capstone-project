from bs4 import BeautifulSoup
from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from config.browser_policy import google_analytics_measurement_id, policies
from pages.analytics import CONSENT_COOKIE, DENIED, GRANTED

ID = 'G-TEST567890'
HOST = 'interlinkfoundry.com'


class AnalyticsPolicyTests(SimpleTestCase):
    def test_analytics_hosts_are_conditional_in_both_policies(self):
        for without, with_analytics in zip(policies(), policies(google_analytics=True)):
            self.assertNotIn('https://www.googletagmanager.com', without['script-src'])
            self.assertNotIn('https://*.google-analytics.com', without['connect-src'])
            self.assertIn('https://www.googletagmanager.com', with_analytics['script-src'])
            self.assertIn('https://*.google-analytics.com', with_analytics['connect-src'])
            self.assertEqual(with_analytics['form-action'], without['form-action'])

    def test_invalid_and_development_ids_stay_off(self):
        self.assertEqual(google_analytics_measurement_id('not-an-id', False), '')
        self.assertEqual(google_analytics_measurement_id(ID, True), '')
        self.assertEqual(google_analytics_measurement_id(' ' + ID, False), ID)


@override_settings(
    DEBUG=False,
    GA_MEASUREMENT_ID=ID,
    ALLOWED_HOSTS=[HOST, 'stage.interlinkfoundry.com'],
)
class AnalyticsConsentTests(TestCase):
    def get_page(self, path, **headers):
        return self.client.get(path, HTTP_HOST=HOST, secure=True, **headers)

    def choose(self, choice, target=None, **headers):
        if target is None:
            target = reverse('pages:home')
        return self.client.post(reverse('pages:analytics_consent'), {
            'choice': choice, 'next': target,
        }, HTTP_HOST=HOST, secure=True, **headers)

    def test_opt_in_loads_one_tag_on_each_public_route_with_a_clean_url(self):
        self.assertNotContains(self.get_page('/home/?next=private%40example.test'), ID)
        self.assertContains(self.get_page('/home/'), 'Allow analytics')
        consent = self.choose('accept')
        self.assertEqual(consent.cookies[CONSENT_COOKIE].value, GRANTED)
        self.assertTrue(consent.cookies[CONSENT_COOKIE]['secure'])
        self.assertTrue(consent.cookies[CONSENT_COOKIE]['httponly'])
        self.assertEqual(consent.cookies[CONSENT_COOKIE]['samesite'], 'Lax')
        for name in ('pages:home', 'explore', 'billing:pricing', 'accounts:signup'):
            with self.subTest(route=name):
                path = reverse(name)
                response = self.get_page(path + '?next=private%40example.test&v=456')
                tags = BeautifulSoup(response.content, 'html.parser').select('script[data-measurement-id]')
                self.assertEqual(len(tags), 1)
                self.assertEqual(tags[0]['data-page-location'], 'https://' + HOST + path)
                self.assertEqual(tags[0]['data-measurement-id'], ID)
                self.assertNotContains(response, 'Allow analytics')

    def test_decline_persists_and_expires_the_analytics_cookies(self):
        self.choose('accept')
        response = self.choose('decline', reverse('pages:privacy'))
        self.assertEqual(response.cookies[CONSENT_COOKIE].value, DENIED)
        for key in ('_ga', '_ga_' + ID[2:]):
            self.assertEqual(response.cookies[key]['max-age'], 0)
        home = self.get_page(reverse('pages:home'))
        self.assertNotContains(home, ID)
        self.assertNotContains(home, 'Allow analytics')
        self.assertContains(self.get_page(reverse('pages:privacy')), 'Allow analytics')

    def test_browser_privacy_headers_override_an_existing_or_new_consent(self):
        for header in ('HTTP_SEC_GPC', 'HTTP_DNT'):
            with self.subTest(header=header):
                self.client.cookies[CONSENT_COOKIE] = GRANTED
                home = self.get_page(reverse('pages:home'), **{header: '1'})
                self.assertNotContains(home, ID)
                self.assertNotContains(home, 'Allow analytics')
                response = self.choose('accept', **{header: '1'})
                self.assertEqual(response.cookies[CONSENT_COOKIE].value, DENIED)

    def test_signed_in_and_unlisted_pages_never_receive_the_tag(self):
        self.client.cookies[CONSENT_COOKIE] = GRANTED
        self.assertNotContains(self.get_page(reverse('pages:contact')), ID)
        self.assertNotContains(self.get_page(reverse('pages:privacy')), ID)
        self.client.force_login(get_user_model().objects.create_user('analytics-member'))
        self.assertNotContains(self.get_page(reverse('pages:home')), ID)
        self.assertNotContains(self.get_page(reverse('explore')), ID)
        self.assertContains(self.get_page(reverse('pages:privacy')), 'Decline analytics')

    def test_stage_missing_id_and_debug_render_neither_loader_nor_banner(self):
        self.client.cookies[CONSENT_COOKIE] = GRANTED
        stage = self.client.get('/home/', HTTP_HOST='stage.interlinkfoundry.com', secure=True)
        self.assertNotContains(stage, ID)
        self.assertEqual(self.client.post(reverse('pages:analytics_consent'), {'choice': 'accept'},
                                          HTTP_HOST='stage.interlinkfoundry.com', secure=True).status_code, 404)
        for override in ({'GA_MEASUREMENT_ID': ''}, {'DEBUG': True}):
            with self.subTest(override=override), override_settings(**override):
                self.assertNotContains(self.get_page('/home/'), ID)
                self.assertNotContains(self.get_page('/home/'), 'Allow analytics')

    def test_preference_requires_a_valid_csrf_post_and_safe_redirect(self):
        self.client = Client(enforce_csrf_checks=True)
        endpoint = reverse('pages:analytics_consent')
        self.assertEqual(self.get_page(endpoint).status_code, 405)
        self.assertEqual(self.choose('accept').status_code, 403)
        self.get_page('/home/')
        token = self.client.cookies[settings.CSRF_COOKIE_NAME].value
        headers = {'HTTP_X_CSRFTOKEN': token, 'HTTP_REFERER': 'https://' + HOST + '/home/'}
        self.assertEqual(self.choose('unknown', **headers).status_code, 400)
        response = self.choose('accept', '//example.test/', **headers)
        self.assertEqual(response['Location'], reverse('pages:privacy'))
