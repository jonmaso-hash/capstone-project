import tempfile

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from .models import JobApplication, JobListing

User = get_user_model()


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class JobListingClickCountTests(TestCase):
    """
    click_count feeds the Job Postings section of Profile Analysis — it
    should only count genuine outside interest, not the poster checking
    their own listing, mirroring the self-view skip used for pitch deck
    and pitch video telemetry.
    """

    def setUp(self):
        self.poster = User.objects.create_user('job_poster', password='x')
        self.viewer = User.objects.create_user('job_viewer', password='x')
        self.job = JobListing.objects.create(
            poster=self.poster, company_name='Co', title='Engineer', description='desc',
        )

    def test_click_count_increments_for_non_poster_viewer(self):
        self.client.force_login(self.viewer)
        self.client.get(reverse('jobs:detail', args=[self.job.pk]))
        self.job.refresh_from_db()
        self.assertEqual(self.job.click_count, 1)

    def test_click_count_does_not_increment_for_poster_self_view(self):
        self.client.force_login(self.poster)
        self.client.get(reverse('jobs:detail', args=[self.job.pk]))
        self.job.refresh_from_db()
        self.assertEqual(self.job.click_count, 0)

    def test_click_count_increments_for_anonymous_viewer(self):
        self.client.get(reverse('jobs:detail', args=[self.job.pk]))
        self.job.refresh_from_db()
        self.assertEqual(self.job.click_count, 1)

    def test_click_count_accumulates_across_multiple_viewers(self):
        other_viewer = User.objects.create_user('job_viewer_2', password='x')
        self.client.force_login(self.viewer)
        self.client.get(reverse('jobs:detail', args=[self.job.pk]))
        self.client.force_login(other_viewer)
        self.client.get(reverse('jobs:detail', args=[self.job.pk]))
        self.job.refresh_from_db()
        self.assertEqual(self.job.click_count, 2)


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class JobHighlightSortTests(TestCase):
    """
    Founder Premium's monthly highlight (matchmaking.models.Application.
    is_highlighted) sorts a highlighted poster's job above the model's
    default -is_featured/-created_at ordering — see JobListView.get_queryset's
    poster_is_highlighted annotate.
    """

    def _founder_user(self, username, **kwargs):
        from unittest import mock
        from matchmaking.models import Application
        with mock.patch('matchmaking.signals.generate_profile_embedding', return_value=[]):
            u = User.objects.create_user(username, password='x')
            defaults = dict(
                company_name=f'{username}Co', founder_name='F', email=f'{username}@t.com',
                description='test', sector='SaaS', stage='Seed',
            )
            defaults.update(kwargs)
            Application.objects.create(user=u, **defaults)
        return u

    def test_highlighted_posters_job_ranks_above_featured(self):
        from django.utils import timezone
        featured_poster = self._founder_user('jobhlfeatured')
        highlighted_poster = self._founder_user(
            'jobhlhighlighted', is_premium=True, last_highlight_at=timezone.now(),
        )
        JobListing.objects.create(poster=featured_poster, company_name='FeaturedCo', title='Featured Job', description='d', is_featured=True)
        JobListing.objects.create(poster=highlighted_poster, company_name='HighlightedCo', title='Highlighted Job', description='d')

        response = self.client.get(reverse('jobs:index'))
        titles = [j.title for j in response.context['jobs']]
        self.assertEqual(titles[0], 'Highlighted Job')


@override_settings(MEDIA_ROOT=tempfile.mkdtemp())
class ResumeAttachmentStorageCleanupTests(TestCase):
    """
    jobs/signals.py::delete_resume_attachment_from_storage — same orphaned-
    file-on-delete gap found and fixed for DataRoomDocument also existed
    for JobApplication.resume_attachment; this is the mirrored fix for the
    jobs app.
    """

    def test_deleting_job_application_removes_resume_from_storage(self):
        poster = User.objects.create_user('resume_cleanup_poster', password='x')
        applicant = User.objects.create_user('resume_cleanup_applicant', password='x')
        job = JobListing.objects.create(
            poster=poster, company_name='Co', title='Engineer', description='desc',
        )
        application = JobApplication.objects.create(
            job=job, applicant=applicant,
            resume_attachment=SimpleUploadedFile('resume.pdf', b'x' * 10, content_type='application/pdf'),
        )
        storage, path = application.resume_attachment.storage, application.resume_attachment.name
        self.assertTrue(storage.exists(path))

        # Stored files are removed once the deletion commits (shared_utils/file_cleanup.py).
        with self.captureOnCommitCallbacks(execute=True):
            application.delete()

        self.assertFalse(storage.exists(path))


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class JobShareButtonTests(TestCase):
    """The internal-sharing Share button on the job detail page (sharing app)."""

    def setUp(self):
        self.poster = User.objects.create_user('jsb_poster', password='x')
        self.viewer = User.objects.create_user('jsb_viewer', password='x')
        self.job = JobListing.objects.create(
            poster=self.poster, company_name='ShareCo', title='Engineer', description='desc',
        )

    def test_share_button_renders_for_authenticated_user(self):
        self.client.force_login(self.viewer)
        response = self.client.get(reverse('jobs:detail', args=[self.job.pk]))
        self.assertContains(response, f"openContentShare('JOB', {self.job.pk}")

    def test_share_button_hidden_for_anonymous_visitor(self):
        response = self.client.get(reverse('jobs:detail', args=[self.job.pk]))
        self.assertNotContains(response, "openContentShare('JOB'")


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class ClosedListingAccessTests(TestCase):
    """A deactivated listing is gone for everyone but its poster and staff, and a
    listing that is deactivated or expired takes no applications (same rule as
    the job list and shared links)."""

    def setUp(self):
        from datetime import timedelta
        from django.utils import timezone
        self._media = tempfile.TemporaryDirectory()
        self.addCleanup(self._media.cleanup)
        media = override_settings(MEDIA_ROOT=self._media.name)
        media.enable()
        self.addCleanup(media.disable)
        self.poster = User.objects.create_user('closed_poster', password='x')
        self.other = User.objects.create_user('closed_other', password='x')
        self.staff = User.objects.create_user('closed_staff', password='x', is_staff=True)
        self.inactive = JobListing.objects.create(
            poster=self.poster, company_name='Co', title='Taken down', description='d', is_active=False,
        )
        self.expired = JobListing.objects.create(
            poster=self.poster, company_name='Co', title='Closed', description='d',
            expires_at=timezone.now() - timedelta(days=1),
        )
        self.open = JobListing.objects.create(poster=self.poster, company_name='Co', title='Open', description='d')

    def _detail(self, job):
        return self.client.get(reverse('jobs:detail', args=[job.pk]))

    def _apply(self, job):
        resume = SimpleUploadedFile('cv.pdf', b'%PDF-1.4 test', content_type='application/pdf')
        return self.client.post(reverse('jobs:apply', args=[job.pk]),
                                {'cover_letter': 'hi', 'resume_attachment': resume})

    def test_inactive_listing_is_not_found_for_anonymous_and_other_users(self):
        self.assertEqual(self._detail(self.inactive).status_code, 404)
        self.client.force_login(self.other)
        self.assertEqual(self._detail(self.inactive).status_code, 404)

    def test_inactive_listing_stays_visible_to_poster_and_staff(self):
        for user in (self.poster, self.staff):
            self.client.force_login(user)
            response = self._detail(self.inactive)
            self.assertEqual(response.status_code, 200)
            self.assertNotContains(response, reverse('jobs:apply', args=[self.inactive.pk]))

    def test_open_listing_still_visible_and_applicable(self):
        self.assertEqual(self._detail(self.open).status_code, 200)
        self.client.force_login(self.other)
        self.assertContains(self._detail(self.open), reverse('jobs:apply', args=[self.open.pk]))
        self._apply(self.open)
        self.assertTrue(JobApplication.objects.filter(job=self.open, applicant=self.other).exists())

    def test_expired_listing_refuses_applications(self):
        self.client.force_login(self.other)
        response = self._apply(self.expired)
        self.assertRedirects(response, reverse('jobs:detail', args=[self.expired.pk]))
        self.assertFalse(JobApplication.objects.filter(job=self.expired).exists())

    def test_expired_listing_hides_the_apply_form(self):
        self.client.force_login(self.other)
        response = self._detail(self.expired)
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, reverse('jobs:apply', args=[self.expired.pk]))
        self.assertContains(response, 'no longer accepting applications')
