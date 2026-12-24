"""Metric 12 counts every upload the current schema stores for founders and sellers."""
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone

from matchmaking.models import Application, ProfileVideo, SellerApplication
from .cohort_metrics import build_dashboard
from .cohort_tracking import enroll
from .models import LaunchCohort

User = get_user_model()


@override_settings(MIXPANEL_TOKEN='', SECURE_SSL_REDIRECT=False)
class PitchDealUploadRateTests(TestCase):
    def setUp(self):
        self.now = timezone.now()
        self.cohort = LaunchCohort.objects.create(starts_at=self.now - timedelta(days=40), enabled=True)

    def users(self, *names):
        made = User.objects.bulk_create([User(username=n, date_joined=self.now - timedelta(days=1)) for n in names])
        return {u.username: u for u in made}

    def rate(self):
        enroll(self.cohort.pk)
        dashboard = build_dashboard(self.cohort, now=self.now)
        return next(c['value'] for g in dashboard['groups'] for c in g['cards'] if c['id'] == 12)

    def test_seller_cim_and_explore_pitch_count_as_uploads(self):
        u = self.users('deck', 'cim', 'explore', 'removed', 'nothing')
        # bulk_create avoids profile generation signals; these are database fixtures.
        Application.objects.bulk_create([
            Application(user=u['deck'], pitch_deck='pitch_decks/deck.pdf'),
            Application(user=u['explore']),
            Application(user=u['removed']),
        ])
        SellerApplication.objects.bulk_create([
            SellerApplication(user=u['cim'], cim_document='cims/cim.pdf'),
            SellerApplication(user=u['nothing']),
        ])
        ProfileVideo.objects.bulk_create([
            ProfileVideo(founder=Application.objects.get(user=u['explore']), video='profile_videos/a.mp4'),
            ProfileVideo(founder=Application.objects.get(user=u['removed']), video='profile_videos/b.mp4',
                         status=ProfileVideo.STATUS_REMOVED),
        ])
        # deck, CIM and the published Explore pitch count; the staff-removed video and the empty seller do not.
        self.assertEqual(self.rate(), '3/5 (60.0%)')

    def test_quarantined_explore_pitch_still_counts_as_an_upload(self):
        u = self.users('quarantined')
        Application.objects.bulk_create([Application(user=u['quarantined'])])
        ProfileVideo.objects.bulk_create([ProfileVideo(
            founder=Application.objects.get(user=u['quarantined']), video='profile_videos/q.mp4',
            status=ProfileVideo.STATUS_QUARANTINED)])
        self.assertEqual(self.rate(), '1/1 (100.0%)')
