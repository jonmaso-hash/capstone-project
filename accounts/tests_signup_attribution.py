"""First-party signup attribution: landing source -> signup_completed, one row per account.

The social tests drive allauth's real login and callback views; only the
provider's HTTP endpoints (token, userinfo, OIDC discovery) are simulated by a
fake requests session. No real provider is contacted.
"""
import json
from unittest import mock
from urllib.parse import parse_qs, urlparse

from allauth.socialaccount.adapter import DefaultSocialAccountAdapter
from django.contrib.auth import get_user_model
from django.contrib.sessions.backends.db import SessionStore
from django.db import connection
from django.test import RequestFactory, TestCase, TransactionTestCase, override_settings, skipUnlessDBFeature
from django.urls import reverse

from matchmaking.growth_metrics import get_acquisition_metrics
from matchmaking.models import CAMPAIGN_SOURCE_SESSION_KEY, PageEvent, log_page_event, record_signup_completed

User = get_user_model()
PASSWORD = 'Attr-Test-Only-7c2e!'

TEST_PROVIDERS = {
    'google': {'APP': {'client_id': 'test-google-client', 'secret': 'test-google-secret', 'key': ''},
               'SCOPE': ['profile', 'email']},
    'facebook': {'APP': {'client_id': 'test-facebook-client', 'secret': 'test-facebook-secret', 'key': ''},
                 'FIELDS': ['id', 'first_name', 'last_name', 'name', 'email']},
    'openid_connect': {'APPS': [{
        'provider_id': 'linkedin', 'name': 'LinkedIn',
        'client_id': 'test-linkedin-client', 'secret': 'test-linkedin-secret',
        'settings': {'server_url': 'https://linkedin.test/oauth', 'token_auth_method': 'client_secret_post'},
    }]},
}


class FakeResponse:
    def __init__(self, data, status=200):
        self.status_code = status
        self._data = data
        self.text = json.dumps(data)
        self.content = self.text.encode()
        self.headers = {'content-type': 'application/json'}
        self.ok = status < 400

    def json(self):
        return self._data

    def raise_for_status(self):
        if not self.ok:
            raise RuntimeError(f'HTTP {self.status_code}')


class FakeProviderSession:
    """Stands in for requests.Session inside allauth; answers by URL fragment."""

    def __init__(self, profiles):
        self.profiles = profiles   # provider -> profile dict returned by userinfo / Graph /me

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def request(self, method, url, **kwargs):
        if 'linkedin.test' in url and 'well-known' in url:
            return FakeResponse({
                'issuer': 'https://linkedin.test/oauth',
                'authorization_endpoint': 'https://linkedin.test/oauth/authorize',
                'token_endpoint': 'https://linkedin.test/oauth/token',
                'userinfo_endpoint': 'https://linkedin.test/oauth/userinfo',
                'jwks_uri': 'https://linkedin.test/oauth/jwks',
            })
        if 'token' in url:
            return FakeResponse({'access_token': 'test-access-token', 'token_type': 'Bearer', 'expires_in': 3600})
        if 'googleapis' in url:
            return FakeResponse(self.profiles['google'])
        if 'graph.facebook.com' in url:
            return FakeResponse(self.profiles['facebook'])
        if 'linkedin.test/oauth/userinfo' in url:
            return FakeResponse(self.profiles['linkedin'])
        raise AssertionError(f'unexpected provider request {method} {url}')

    def get(self, url, **kwargs):
        return self.request('GET', url, **kwargs)

    def post(self, url, **kwargs):
        return self.request('POST', url, **kwargs)


PROVIDER_PATHS = {
    'google': ('/accounts/google/login/', '/accounts/google/login/callback/'),
    'facebook': ('/accounts/facebook/login/', '/accounts/facebook/login/callback/'),
    'linkedin': ('/accounts/oidc/linkedin/login/', '/accounts/oidc/linkedin/login/callback/'),
}


def profile_for(provider, n):
    email = f'attr-{provider}-{n}@example.test'
    return {
        'google': {'id': f'g-{n}', 'sub': f'g-{n}', 'email': email, 'verified_email': True, 'email_verified': True,
                   'name': f'Google Person {n}', 'given_name': 'Google', 'family_name': f'Person{n}'},
        'facebook': {'id': f'fb-{n}', 'email': email, 'name': f'Facebook Person {n}',
                     'first_name': 'Facebook', 'last_name': f'Person{n}'},
        'linkedin': {'sub': f'li-{n}', 'email': email, 'email_verified': True, 'name': f'LinkedIn Person {n}',
                     'given_name': 'LinkedIn', 'family_name': f'Person{n}'},
    }[provider]


def signups():
    return PageEvent.objects.filter(event_type='signup_completed')


class PasswordSignupAttributionTests(TestCase):

    def password_signup(self, username, landing='/', role='investor'):
        self.client.get(landing)
        self.client.get(reverse('accounts:signup'))
        before = self.client.session.session_key
        response = self.client.post(reverse('accounts:signup'), {
            'role': role, 'username': username, 'email': f'{username}@example.test',
            'password1': PASSWORD, 'password2': PASSWORD,
        })
        self.assertEqual(response.status_code, 302, 'signup should succeed and redirect to the role form')
        return User.objects.get(username=username), before

    def test_tagged_landing_survives_login_session_change(self):
        user, landing_key = self.password_signup('attr_video', '/?utm_source=investor_video&utm_medium=video')
        self.assertNotEqual(landing_key, self.client.session.session_key, 'login rotates the session key')
        row = signups().get(user=user)
        self.assertEqual(row.utm_source, 'investor_video')
        self.assertEqual(row.role, 'investor')
        self.assertEqual(PageEvent.objects.get(session_key=landing_key, event_type='landing_view').utm_source,
                         'investor_video')

    def test_untagged_control_has_no_source(self):
        user, _ = self.password_signup('attr_control', '/')
        self.assertEqual(signups().get(user=user).utm_source, '')

    def test_untagged_and_second_tagged_visits_do_not_replace_first_source(self):
        self.client.get('/?utm_source=business_card&utm_medium=qr')
        self.client.get('/')                              # untagged return visit
        self.client.get('/?utm_source=paid_ads')          # a later, different campaign
        user, _ = self.password_signup('attr_card', '/accounts/signup/')
        self.assertEqual(signups().get(user=user).utm_source, 'business_card')

    def test_first_valid_source_wins_over_earlier_invalid_one(self):
        self.client.get('/?utm_source=%3Cscript%3E')       # rejected, not stored
        self.client.get('/?utm_source=Paid_Ads')           # first valid, normalised
        self.assertEqual(self.client.session[CAMPAIGN_SOURCE_SESSION_KEY], 'paid_ads')
        user, _ = self.password_signup('attr_ads', '/')
        self.assertEqual(signups().get(user=user).utm_source, 'paid_ads')

    def test_overlong_source_is_rejected_not_truncated(self):
        self.client.get('/?utm_source=' + 'a' * 101)
        self.assertNotIn(CAMPAIGN_SOURCE_SESSION_KEY, self.client.session)

    def test_tagged_deep_link_to_signup_is_captured(self):
        user, _ = self.password_signup('attr_deeplink', '/accounts/signup/?utm_source=paid_ads&utm_medium=cpc')
        self.assertEqual(signups().get(user=user).utm_source, 'paid_ads')

    def test_exactly_one_signup_completed_per_account(self):
        user, _ = self.password_signup('attr_once', '/?utm_source=investor_video')
        for writer in (lambda r: record_signup_completed(r, user),
                       lambda r: log_page_event(r, 'signup_completed', user=user)):   # delegates to the same writer
            request = RequestFactory().get('/?utm_source=paid_ads')
            request.session = SessionStore()                    # another session, another source
            self.assertFalse(writer(request))
        self.assertEqual(list(signups().filter(user=user).values_list('utm_source', flat=True)), ['investor_video'])

    def test_writer_never_raises_into_the_view(self):
        request = RequestFactory().get('/'); request.session = SessionStore()
        self.assertFalse(record_signup_completed(request, None))
        self.assertFalse(record_signup_completed(request, User(username='unsaved')))
        with mock.patch.object(PageEvent.objects, 'create', side_effect=RuntimeError('db down')):
            self.assertFalse(record_signup_completed(request, User.objects.create_user('attr_err', password=PASSWORD)))
        self.assertEqual(signups().count(), 0)


@override_settings(SOCIALACCOUNT_PROVIDERS=TEST_PROVIDERS)
class SimulatedSocialSignupAttributionTests(TestCase):
    """Real allauth login + callback views; provider HTTP simulated (no real OAuth)."""

    def run_social(self, provider, profile):
        login_path, callback_path = PROVIDER_PATHS[provider]
        fake = FakeProviderSession({provider: profile})
        with mock.patch.object(DefaultSocialAccountAdapter, 'get_requests_session', lambda self: fake):
            start = self.client.post(login_path)
            self.assertEqual(start.status_code, 302, f'{provider} login should redirect to the provider')
            state = parse_qs(urlparse(start['Location']).query)['state'][0]
            params = {'code': 'test-code', 'state': state}
            done = self.client.get(callback_path, params)
        return done, callback_path, params, fake

    def callback_again(self, provider, callback_path, params, fake):
        with mock.patch.object(DefaultSocialAccountAdapter, 'get_requests_session', lambda self: fake):
            return self.client.get(callback_path, params)

    def check_provider(self, provider, source):
        profile = profile_for(provider, 1)
        self.client.get(f'/?utm_source={source}')
        self.client.get('/')                                          # untagged visit before the button
        done, callback_path, params, fake = self.run_social(provider, profile)
        self.assertEqual(done.status_code, 302, f'{provider} callback should log the new user in')
        user = User.objects.get(email=profile['email'])
        self.assertEqual(list(signups().filter(user=user).values_list('utm_source', flat=True)), [source])

        # Callback retry (same code + state, e.g. a double-submitted redirect): no second row.
        self.callback_again(provider, callback_path, params, fake)
        self.assertEqual(signups().filter(user=user).count(), 1)

        # Returning sign-in later, arriving on a different campaign: no new row, source unchanged.
        self.client.logout()
        self.client.get('/?utm_source=business_card')
        again, *_ = self.run_social(provider, profile)
        self.assertEqual(again.status_code, 302)
        self.assertEqual(User.objects.filter(email=profile['email']).count(), 1)
        self.assertEqual(list(signups().filter(user=user).values_list('utm_source', flat=True)), [source])
        return user

    def test_google_new_account_retry_and_return(self):
        self.check_provider('google', 'paid_ads')

    def test_facebook_new_account_retry_and_return(self):
        self.check_provider('facebook', 'investor_video')

    def test_linkedin_oidc_new_account_retry_and_return(self):
        self.check_provider('linkedin', 'business_card')

    def test_untagged_social_signup_has_no_source(self):
        profile = profile_for('google', 2)
        self.client.get('/')
        done, *_ = self.run_social('google', profile)
        self.assertEqual(done.status_code, 302)
        self.assertEqual(signups().get(user__email=profile['email']).utm_source, '')

    def test_second_new_social_account_gets_its_own_row(self):
        self.client.get('/?utm_source=paid_ads')
        self.run_social('google', profile_for('google', 3))
        self.client.logout()
        self.client.get('/?utm_source=investor_video')
        self.run_social('linkedin', profile_for('linkedin', 3))
        self.assertEqual(
            sorted(signups().filter(user__email__startswith='attr-').values_list('utm_source', flat=True)),
            ['investor_video', 'paid_ads'])


class GrowthReportSignupsBySourceTests(TestCase):

    def signup(self, username, source):
        c = self.client_class()
        c.get(f'/?utm_source={source}' if source else '/')
        c.post(reverse('accounts:signup'), {'role': 'founder', 'username': username, 'email': f'{username}@example.test',
                                            'password1': PASSWORD, 'password2': PASSWORD})

    def test_report_counts_visitors_and_signups_per_source(self):
        self.signup('rep_v1', 'investor_video')
        self.signup('rep_v2', 'investor_video')
        self.signup('rep_c1', 'business_card')
        self.signup('rep_u1', '')
        visitor = self.client_class()
        visitor.get('/?utm_source=paid_ads')                         # tagged visit, no signup
        m = get_acquisition_metrics()
        rows = {r['utm_source']: (r['count'], r['signups']) for r in m['referral_source_breakdown']}
        self.assertEqual(rows, {'investor_video': (2, 2), 'business_card': (1, 1), 'paid_ads': (1, 0)})
        self.assertEqual(m['untagged_signups'], 1)

        staff = User.objects.create_user('rep_staff', password=PASSWORD, is_staff=True)
        self.client.force_login(staff)
        html = self.client.get(reverse('matchmaking:platform_metrics')).content.decode()
        self.assertIn('Signups with no source: 1', html)
        self.assertInHTML('<tr><td>investor_video</td><td class="text-end">2</td>'
                          '<td class="text-end fw-bold">2</td></tr>', html)

    def test_untagged_signups_show_even_without_tagged_traffic(self):
        self.signup('rep_only_untagged', '')
        staff = User.objects.create_user('rep_staff2', password=PASSWORD, is_staff=True)
        self.client.force_login(staff)
        html = self.client.get(reverse('matchmaking:platform_metrics')).content.decode()
        self.assertIn('No tagged traffic yet.', html)
        self.assertIn('Signups with no source: 1', html)


@skipUnlessDBFeature('has_select_for_update')      # PostgreSQL; SQLite has no row locks to exercise
class ConcurrentSignupWriterTests(TransactionTestCase):
    """Two attempts at once for the same account: the row lock lets exactly one write."""

    def race(self, user, sources):
        import threading
        import time
        from django.db import connections
        original = PageEvent.objects.create
        barrier, results = threading.Barrier(len(sources)), []

        def slow_create(**kw):                    # widen the check-then-create window
            time.sleep(0.5)
            return original(**kw)

        def attempt(source):
            try:
                request = RequestFactory().get(f'/?utm_source={source}')
                request.session = SessionStore()
                barrier.wait()
                t = time.monotonic()
                results.append((record_signup_completed(request, user), time.monotonic() - t))
            finally:
                connections.close_all()

        with mock.patch.object(PageEvent.objects, 'create', side_effect=slow_create):
            threads = [threading.Thread(target=attempt, args=(s,)) for s in sources]
            [t.start() for t in threads]; [t.join(30) for t in threads]
        return sorted(results)

    def test_two_concurrent_attempts_store_exactly_one_event(self):
        for n in range(3):
            user = User.objects.create_user(f'attr_race_{n}', password=PASSWORD)
            results = self.race(user, ['paid_ads', 'paid_ads'])
            self.assertEqual([wrote for wrote, _ in results], [False, True])
            self.assertEqual(list(signups().filter(user=user).values_list('utm_source', flat=True)), ['paid_ads'])
            self.assertGreater(results[0][1], 0.4, 'the losing attempt should have waited on the row lock')
        self.assertEqual(connection.vendor, 'postgresql')
