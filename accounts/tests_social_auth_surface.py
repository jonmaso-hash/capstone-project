import copy
from urllib.parse import parse_qs, urlsplit

from allauth.socialaccount import app_settings
from django.conf import settings
from django.test import Client, TestCase, override_settings
from django.urls import reverse


class SocialAuthSurfaceTests(TestCase):
    """Login and signup offer password, Google and LinkedIn sign-in.

    Facebook sign-in is hidden for launch: its production app id is not
    configured, so the button led to Facebook's "Invalid App ID" page. Only the
    buttons are gone; the allauth route and callback stay registered.
    """
    PROVIDER_PATHS = (
        '/accounts/google/login/',
        '/accounts/oidc/linkedin/login/',
    )
    HIDDEN_PATH = '/accounts/facebook/login/'

    def assert_social_options(self, body):
        for path in self.PROVIDER_PATHS:
            with self.subTest(path=path):
                self.assertIn(f'href="{path}', body)
        self.assertNotIn(self.HIDDEN_PATH, body)
        self.assertNotIn('Continue with Facebook', body)
        self.assertNotIn('bi-facebook', body)

    def test_login_page_offers_password_google_and_linkedin_but_not_facebook(self):
        response = self.client.get(reverse('accounts:login'))
        self.assertEqual(response.status_code, 200)
        body = response.content.decode()
        self.assertIn('name="username"', body)
        self.assertIn('name="password"', body)
        self.assert_social_options(body)

    def test_signup_page_offers_password_google_and_linkedin_but_not_facebook(self):
        response = self.client.get(reverse('accounts:signup'))
        self.assertEqual(response.status_code, 200)
        body = response.content.decode()
        self.assertIn('name="password1"', body)
        self.assertIn('name="password2"', body)
        self.assert_social_options(body)

    def test_facebook_route_and_callback_stay_registered(self):
        self.assertEqual(reverse('facebook_login'), self.HIDDEN_PATH)
        self.assertEqual(reverse('facebook_callback'), '/accounts/facebook/login/callback/')


@override_settings(ALLOWED_HOSTS=['interlinkfoundry.com', 'testserver'])
class GoogleProductionCallbackTests(TestCase):
    """Google sign-in starts with the production callback (test client id; Google is never contacted)."""
    HOST = 'interlinkfoundry.com'
    LOGIN = '/accounts/google/login/'

    def test_post_redirects_to_google_with_the_production_callback(self):
        providers = copy.deepcopy(settings.SOCIALACCOUNT_PROVIDERS)
        providers['google']['APP'] = {**providers['google']['APP'], 'client_id': 'test-google-client-id', 'secret': 'test'}
        client = Client(enforce_csrf_checks=True)
        with override_settings(SOCIALACCOUNT_PROVIDERS=providers):
            page = client.get(self.LOGIN, HTTP_HOST=self.HOST, secure=True)
            self.assertEqual(page.status_code, 200)
            response = client.post(self.LOGIN, {'csrfmiddlewaretoken': str(page.context['csrf_token'])},
                                   HTTP_HOST=self.HOST, HTTP_REFERER=f'https://{self.HOST}{self.LOGIN}', secure=True)
        self.assertEqual(response.status_code, 302)
        target = urlsplit(response['Location'])
        query = parse_qs(target.query)
        self.assertEqual(f'{target.scheme}://{target.netloc}{target.path}', 'https://accounts.google.com/o/oauth2/v2/auth')
        self.assertEqual(query['client_id'], ['test-google-client-id'])
        self.assertEqual(query['redirect_uri'], [f'https://{self.HOST}/accounts/google/login/callback/'])
        self.assertEqual(query['response_type'], ['code'])
        self.assertEqual(sorted(query['scope'][0].split()), ['email', 'profile'])
        self.assertTrue(query['state'][0])


def _directives(header):
    """Parse a CSP header into {directive: [sources]}, nonce sources removed."""
    parsed = {}
    for part in header.split(';'):
        name, *sources = part.split()
        parsed[name] = [s for s in sources if not s.startswith("'nonce-")]
    return parsed


class GoogleSignInFormPolicyTests(TestCase):
    """The Google confirmation form submits to a redirect ending on Google.

    Chrome applies form-action to that redirect, so this one response must
    permit accounts.google.com; every other page keeps form-action 'self'.
    """
    HEADERS = ('Content-Security-Policy', 'Content-Security-Policy-Report-Only')
    GOOGLE = 'https://accounts.google.com'

    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)

    def test_login_on_get_stays_disabled(self):
        self.assertFalse(app_settings.LOGIN_ON_GET)
        response = self.client.get('/accounts/google/login/')
        # A confirmation form, not a redirect straight to Google.
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'method="post"')
        self.assertContains(response, 'name="csrfmiddlewaretoken"')

    def test_google_form_permits_google_redirect_in_both_policies(self):
        google = self.client.get('/accounts/google/login/')
        regular = self.client.get(reverse('accounts:login'))
        for header in self.HEADERS:
            with self.subTest(header=header):
                google_policy = _directives(google[header])
                regular_policy = _directives(regular[header])
                self.assertEqual(google_policy['form-action'], ["'self'", self.GOOGLE])
                # Every other directive is exactly the site-wide policy.
                google_policy.pop('form-action')
                regular_policy.pop('form-action')
                self.assertEqual(google_policy, regular_policy)

    def test_regular_login_page_keeps_form_action_self(self):
        response = self.client.get(reverse('accounts:login'))
        self.assertEqual(response.status_code, 200)
        for header in self.HEADERS:
            with self.subTest(header=header):
                self.assertEqual(_directives(response[header])['form-action'], ["'self'"])
                self.assertNotIn('google.com', response[header])

    def test_other_providers_keep_form_action_self(self):
        for path in ('/accounts/facebook/login/',):
            response = self.client.get(path)
            for header in self.HEADERS:
                with self.subTest(path=path, header=header):
                    self.assertEqual(_directives(response[header])['form-action'], ["'self'"])

    def test_post_requires_csrf_and_then_redirects_to_google(self):
        refused = self.client.post('/accounts/google/login/')
        self.assertEqual(refused.status_code, 403)

        page = self.client.get('/accounts/google/login/')
        token = page.context['csrf_token']
        response = self.client.post('/accounts/google/login/', {'csrfmiddlewaretoken': str(token)})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response['Location'].startswith(self.GOOGLE + '/'), response['Location'])
