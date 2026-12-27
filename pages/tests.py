from unittest import mock

from bs4 import BeautifulSoup
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from matchmaking.models import Application, ProfileVideo

User = get_user_model()


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class ThankYouPageTests(TestCase):
    """
    thank_you.html now extends base.html (brings in the persistent Zelda
    widget) and only celebrates when the founder's profile is 100% complete
    per Application.completion_percentage.
    """

    def setUp(self):
        patcher = mock.patch('matchmaking.signals.generate_profile_embedding', return_value=[])
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_extends_base_and_includes_zelda_widget(self):
        user = User.objects.create_user('thank_you_base_user', password='x')
        self.client.force_login(user)

        response = self.client.get(reverse('pages:thank_you'))

        self.assertContains(response, 'ai-agent-toggle')

    def test_what_happens_next_section_removed(self):
        user = User.objects.create_user('thank_you_copy_user', password='x')
        self.client.force_login(user)

        response = self.client.get(reverse('pages:thank_you'))

        self.assertNotContains(response, 'What happens next')
        # Not "Our team will review your profile shortly" — nothing ever
        # auto-reviews or manually approves a profile (review_status
        # defaults to APPROVED, see matchmaking.models), so that copy was
        # inaccurate the same way the intro-request admin email was.
        self.assertContains(response, 'live and visible in the marketplace')
        self.assertNotContains(response, 'team will review')

    def test_celebration_fires_for_fully_complete_profile(self):
        user = User.objects.create_user('thank_you_complete_user', password='x')
        Application.objects.create(
            user=user, company_name='FullCo', company_website='https://full.co', founder_name='F',
            email='full@t.com', phone_number='555-1234', description='desc', sector='SaaS', stage='Seed',
            raising_amount=500000, current_revenue=1000, pitch_deck='decks/x.pdf',
        )
        self.client.force_login(user)

        response = self.client.get(reverse('pages:thank_you'))

        self.assertContains(response, 'zelda-complete-toast')

    def test_celebration_now_fires_for_partial_profile_too(self):
        """
        Reversed on purpose: celebration used to require
        completion_percentage == 100 (counts optional fields like phone/
        website/current_revenue), so it essentially never fired for a
        founder who filled only the required fields. Reaching this page
        at all means required onboarding is done, so it now celebrates
        unconditionally whenever a profile exists.
        """
        user = User.objects.create_user('thank_you_partial_user', password='x')
        Application.objects.create(
            user=user, company_name='PartialCo', founder_name='F2', email='partial@t.com',
            description='desc', sector='SaaS', stage='Seed', raising_amount=500000,
        )
        self.client.force_login(user)

        response = self.client.get(reverse('pages:thank_you'))

        self.assertContains(response, 'zelda-complete-toast')
        self.assertContains(response, 'Upload a pitch deck to give investors more to review.')

    def test_no_celebration_when_no_application_exists(self):
        user = User.objects.create_user('thank_you_no_app_user', password='x')
        self.client.force_login(user)

        response = self.client.get(reverse('pages:thank_you'))

        self.assertNotContains(response, 'zelda-complete-toast')

    def test_back_to_dashboard_links_to_founder_dashboard_not_home(self):
        """Regression test: this used to be a hardcoded href="/" for every role."""
        user = User.objects.create_user('thank_you_redirect_user', password='x')
        Application.objects.create(
            user=user, company_name='RedirectCo', founder_name='F3', email='redirect@t.com',
            description='desc', sector='SaaS', stage='Seed', raising_amount=500000,
        )
        self.client.force_login(user)

        response = self.client.get(reverse('pages:thank_you'))

        self.assertContains(response, reverse('matchmaking:founder_dashboard'))

    def test_back_to_dashboard_links_to_investor_dashboard_for_investors(self):
        from matchmaking.models import InvestorApplication
        user = User.objects.create_user('thank_you_investor_user', password='x')
        InvestorApplication.objects.create(user=user)
        self.client.force_login(user)

        response = self.client.get(reverse('pages:thank_you'))

        self.assertContains(response, reverse('matchmaking:investor_dashboard'))


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class ZeldaStageChangeToastTests(TestCase):
    """
    The globally-included Zelda widget shows a fading toast explaining why
    the icon's color changed, sourced from journey-status's headline text
    and only fired when the color actually differs from the last one the
    user saw (tracked in localStorage), not on every page load.
    """

    def setUp(self):
        self.user = User.objects.create_user('stage_toast_user', password='x')
        self.client.force_login(self.user)

    def test_toast_element_and_wiring_present_for_authenticated_user(self):
        response = self.client.get(reverse('pages:thank_you'))

        self.assertContains(response, 'zelda-stage-toast')
        self.assertContains(response, 'showStageChangeToast')
        self.assertContains(response, 'zeldaLastSeenStageColor')

    def test_toast_only_fires_on_color_change_not_every_load(self):
        response = self.client.get(reverse('pages:thank_you'))

        self.assertContains(response, 'data.stage_color !== lastSeenColor')


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class ZeldaNotificationDeleteButtonTests(TestCase):
    """
    Each notification card in the Zelda widget's Notifications tab renders a
    small "X" (zelda-notif-delete) so the user can dismiss one they've
    already read. Click handling is delegated on #notifications-list so it
    keeps working after loadNotifications() re-renders the list's innerHTML.
    """

    def setUp(self):
        self.user = User.objects.create_user('notif_delete_button_user', password='x')
        self.client.force_login(self.user)

    def test_delete_button_wiring_present_for_authenticated_user(self):
        response = self.client.get(reverse('pages:thank_you'))

        self.assertContains(response, 'zelda-notif-delete')
        self.assertContains(response, "/notifications/api/${delBtn.dataset.id}/delete/")
        self.assertContains(response, "notifications-list').addEventListener('click'")


class HomepageMembershipCopyTests(TestCase):
    """Detailed plans and prices belong on the billing surface."""

    def test_homepage_links_to_billing_without_subscription_prices(self):
        response = self.client.get(reverse('pages:home'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, reverse('billing:billing_page'))
        self.assertContains(response, 'View plans and report pricing')
        self.assertNotContains(response, '$99/mo')
        self.assertNotContains(response, '$250/mo')


class HomepagePositioningCopyTests(TestCase):
    """Public positioning stays neutral: discovery, evidence and workflow
    are distinct from advice, transaction execution and outcome promises."""

    @staticmethod
    def _squeeze(text):
        return ' '.join(text.lower().split())

    def _home(self):
        response = self.client.get(reverse('pages:home'))
        self.assertEqual(response.status_code, 200)
        return response

    def test_homepage_exposes_the_three_main_paths(self):
        response = self._home()
        soup = BeautifulSoup(response.content, 'html.parser')
        hero = soup.select_one('.home-hero')
        self.assertEqual(hero.h1.get_text(strip=True), 'Meet the people behind the business.')
        self.assertEqual(
            [link['href'] for link in hero.select('.home-hero-actions a')],
            [reverse('explore'), reverse('accounts:signup')],
        )
        self.assertEqual(hero.select_one('#home-pitches-heading').get_text(strip=True), 'Pitch videos')
        self.assertEqual(soup.select_one('#home-role-heading').get_text(strip=True), 'Matchmaking')
        self.assertEqual(soup.select_one('.home-zelda-intro a')['href'], reverse('billing:pricing'))
        demo = hero.select_one('.home-pitch-preview video')
        self.assertTrue(demo['src'].endswith('interlink-demo-pitch.mp4'))
        self.assertTrue(demo.has_attr('controls'))
        self.assertEqual(demo.track['srclang'], 'en')
        self.assertTrue(demo.track['src'].endswith('interlink-demo-pitch.en.vtt'))
        self.assertContains(response, 'Read the demo transcript')
        self.assertFalse(demo.has_attr('autoplay'))
        self.assertIn('Interlink product demo', hero.select_one('figcaption').get_text())
        self.assertNotContains(response, 'without telling you what decision to make')

    def test_homepage_only_previews_a_public_published_pitch(self):
        public, private, quarantined = Application.objects.bulk_create([
            Application(user=User.objects.create_user('home-pitch-public'), company_name='Public Company'),
            Application(user=User.objects.create_user('home-pitch-private'), company_name='Private Company', is_private=True),
            Application(user=User.objects.create_user('home-pitch-quarantine'), company_name='Quarantined Company'),
        ])
        visible = ProfileVideo.objects.create(founder=public, video='elevator_pitches/public.mp4')
        ProfileVideo.objects.create(founder=private, video='elevator_pitches/private.mp4')
        ProfileVideo.objects.create(
            founder=quarantined, video='elevator_pitches/quarantined.mp4', status=ProfileVideo.STATUS_QUARANTINED,
        )
        response = self._home()
        preview = BeautifulSoup(response.content, 'html.parser').select_one('.home-pitch-preview')
        video = preview.select_one('video')
        self.assertEqual(video['src'], visible.video.url)
        self.assertEqual(video['preload'], 'none')
        self.assertFalse(video.has_attr('autoplay'))
        self.assertEqual(preview.select_one('figcaption a')['href'], f'{reverse("explore")}?v={visible.pk}')
        self.assertIsNotNone(preview.select_one(f'a[href="{reverse("explore")}?demo=1"]'))
        self.assertNotContains(response, 'elevator_pitches/private.mp4')
        self.assertNotContains(response, 'elevator_pitches/quarantined.mp4')

    def test_regulatory_boundary_is_visible_and_linked(self):
        response = self._home()
        self.assertContains(response, 'No investment recommendations or guaranteed outcomes.')
        self.assertContains(response, 'investment recommendations')
        self.assertContains(response, 'does not negotiate or execute securities transactions')
        self.assertContains(response, reverse('pages:regulatory_positioning'))

    def test_standalone_zelda_advantage_marketing_block_is_removed(self):
        response = self._home()
        self.assertNotContains(response, 'The Zelda Advantage')
        self.assertNotContains(response, 'Personalized guidance, grounded in your activity.')
        self.assertNotContains(response, 'Keep the decision with the user.')

    def test_four_roles_use_discovery_and_relationship_language(self):
        response = self._home()
        for phrase in (
            'Select your role',
            'Publish your pitch and connect with investors.',
            'Discover companies and manage your pipeline.',
            'Present your business and connect with buyers.',
            'Explore businesses and connect with sellers.',
        ):
            with self.subTest(phrase=phrase):
                self.assertContains(response, phrase)
        self.assertContains(response, 'Alignment reflects similarity between stated criteria.')
        self.assertContains(response, 'It is not investment advice')

    def test_featured_placement_is_not_presented_as_alignment(self):
        # The section only renders when staff-featured profiles exist, so pin
        # the template contract rather than manufacturing a featured company
        # just to make conditional marketing copy visible in this test.
        from pathlib import Path
        from django.conf import settings
        content = (Path(settings.BASE_DIR) / 'templates' / 'pages' / 'home.html').read_text(encoding='utf-8')
        self.assertIn('Featured placement is promotional visibility only.', content)
        self.assertIn('not a recommendation, endorsement', content)
        self.assertIn('or indication of stronger alignment', content)

    def test_zelda_section_leads_with_strengths_and_keeps_truth_delta_states(self):
        response = self._home()
        content = response.content.decode('utf-8')
        self.assertIn('Research businesses with Zelda.', content)
        self.assertIn('See an evidence example', content)
        self.assertIn('Zelda works best with the documents closest to the business', content)
        self.assertIn('Search public companies with richer filing coverage', content)
        self.assertIn('funding raised', content)
        self.assertIn('revenue', content)
        self.assertIn('headcount', content)
        self.assertIn(
            'labels each one verified, contradicted, or not established — with the reason',
            content,
        )
        self.assertNotIn('For most private companies, public sources report little', content)

    def test_evidence_example_is_explicitly_illustrative(self):
        response = self._home()
        self.assertContains(response, 'fictional company')
        self.assertContains(response, 'not a real report or live verification')
        self.assertContains(response, 'Insufficient evidence. This does not mean the claim is false.')
        self.assertNotContains(response, 'Stated-criteria band:')
        self.assertNotContains(response, '94.2% MATCH')
        self.assertContains(response, 'Alignment reflects similarity between stated criteria.')

    def test_confirmed_outcomes_are_mutual_confirmation_not_verification_claims(self):
        response = self._home()
        content = response.content.decode('utf-8')
        self.assertIn('Record confirmed outcomes', content)
        self.assertIn('both counterparties confirm a funding or sale outcome', content)
        for retired in ('Verified Track Record', 'Verified Funded', 'Verified Sold', 'verified deal outcomes'):
            with self.subTest(retired=retired):
                self.assertNotIn(retired, content)

    def test_business_valuation_states_its_limits(self):
        response = self._home()
        self.assertContains(response, 'A model-based estimate using available inputs and stated assumptions.')
        self.assertContains(response, 'not an appraisal, fairness opinion, or transaction price')
        self.assertContains(response, 'aria-label="About Business Valuation"')

    def test_no_transaction_or_advisory_marketing_claims(self):
        content = self._squeeze(self._home().content.decode('utf-8'))
        for phrase in (
            'find the right opportunities',
            'raise capital. source deals.',
            'verified deal outcomes',
            'build a verified track record',
            'best-fit founders',
            'best opportunities',
            'investment analyst',
            'diligence associate',
            'like a deal team',
            'true fit',
            'true-fit',
            'scored by fit',
            'due-diligence-ready',
            'bank-grade',
            'military-grade',
            'fully secure',
        ):
            with self.subTest(phrase=phrase):
                self.assertNotIn(phrase, content)

    def test_no_unshipped_capabilities_advertised(self):
        content = self._home().content.decode('utf-8').lower()
        for phrase in ('competitor', 'benchmark', 'expert review', 'percentile'):
            with self.subTest(phrase=phrase):
                self.assertNotIn(phrase, content)

    def test_authenticated_home_has_personalized_progress_hook(self):
        from django.contrib.auth import get_user_model
        user = get_user_model().objects.create_user('homepage_progress', password='x')
        self.client.force_login(user)
        response = self.client.get(reverse('pages:home'))
        self.assertContains(response, 'Welcome back')
        self.assertNotContains(response, 'home-journey-loading')
        progress = BeautifulSoup(response.content, 'html.parser').select_one('#home-next-action')
        self.assertEqual(progress['href'], reverse('accounts:choose_role'))
        hero = BeautifulSoup(response.content, 'html.parser').select_one('.home-hero')
        self.assertEqual(
            [link['href'] for link in hero.select('.home-hero-actions a')],
            [reverse('explore'), reverse('accounts:post_login_router')],
        )

    def test_password_signup_sets_the_home_next_step_for_each_role(self):
        for role in ('founder', 'investor', 'seller', 'buyer'):
            with self.subTest(role=role):
                signup = self.client.post(reverse('accounts:signup'), {
                    'role': role,
                    'username': f'walkthrough-{role}',
                    'email': f'walkthrough-{role}@example.test',
                    'password1': 'Orbit!Rivets72_GildedFerns',
                    'password2': 'Orbit!Rivets72_GildedFerns',
                })
                destination = reverse(f'usersettings:edit_{role}_profile')
                self.assertEqual(signup.status_code, 302, getattr(signup, 'context', None) and signup.context['form'].errors)
                self.assertRedirects(signup, destination)
                home = self.client.get(reverse('pages:home'))
                step = BeautifulSoup(home.content, 'html.parser').select_one('#home-next-action')
                self.assertEqual(step['href'], destination)
                self.client.logout()

    def test_no_role_specific_landing_pages_introduced(self):
        content = self._home().content.decode('utf-8')
        for path in ('href="/founders', 'href="/investors', 'href="/buyers', 'href="/sellers'):
            self.assertNotIn(path, content)

