"""
Run Verification queues paid model work -- Truth Delta verification, Entity
Integrity and a fresh Intelligence Memo -- for every accepted POST. The credit
pool (zelda_api/quotas.py) charges verification only once a TruthDeltaReport
row exists, and a run that is still in flight, finds no claims, or fails
writes none. So the credit check kept passing: ten POSTs in a row from a free
account queued ten runs and left its usage at 1 of 3, and a document with no
claims could be re-run indefinitely.

TruthDeltaVerifyView now also counts every accepted run in the fail-closed
database rate limiter: one per document per ten minutes and five per user
per day. Staff stay exempt, as they are from credits.
"""
from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import RateLimitEvent
from matchmaking.tests import _mock_embedding_generation
from zelda_api.vector_models import DocumentSource

User = get_user_model()


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class RunVerificationLimitTests(TestCase):
    def setUp(self):
        _mock_embedding_generation(self)
        self.owner = User.objects.create_user('tdv_owner', password='x')
        self.doc = self._doc(self.owner)
        self.client.force_login(self.owner)

    def _doc(self, user, **extra):
        return DocumentSource.objects.create(filename='deck.pdf', source_entity='VerifyCo', uploaded_by=user,
                                             document_type='pitch_deck', status='analyzed', **extra)

    def _verify(self, doc):
        # Explicit new= with a string task id: see zelda_api/tests.py on why
        # auto-specced or bare mocks of these Celery proxies misbehave here.
        td = mock.Mock(return_value=mock.Mock(id='td-task'))
        ei = mock.Mock(return_value=mock.Mock(id='ei-task'))
        with mock.patch('zelda_api.truth_delta_tasks.verify_document_truth_delta.delay', new=td), \
                mock.patch('zelda_api.entity_verification_tasks.verify_entity_integrity.delay', new=ei):
            response = self.client.post(reverse('zelda_api:truth_delta_verify', args=[doc.id]))
        return response, td.call_count, ei.call_count

    def test_the_first_run_is_queued(self):
        response, queued, entity = self._verify(self.doc)
        self.assertEqual(response.status_code, 202)
        self.assertEqual((queued, entity), (1, 1))

    def test_a_second_run_while_the_first_has_written_no_report_is_refused(self):
        self.assertEqual(self._verify(self.doc)[0].status_code, 202)
        response, queued, entity = self._verify(self.doc)
        self.assertEqual(response.status_code, 429)
        self.assertEqual((queued, entity), (0, 0))
        self.assertIn('already running', response.json()['error'])

    def test_a_burst_queues_one_run_not_ten(self):
        results = [self._verify(self.doc) for _ in range(10)]
        self.assertEqual([r[0].status_code for r in results], [202] + [429] * 9)
        self.assertEqual(sum(r[1] for r in results), 1)

    def test_a_no_claims_document_cannot_be_re_run_back_to_back(self):
        self.doc.verification_no_claims_at = timezone.now()
        self.doc.save(update_fields=['verification_no_claims_at'])
        codes = [self._verify(self.doc)[0].status_code for _ in range(4)]
        self.assertEqual(codes, [202, 429, 429, 429])

    def test_the_document_can_be_re_run_after_the_window(self):
        self.assertEqual(self._verify(self.doc)[0].status_code, 202)
        RateLimitEvent.objects.update(created_at=timezone.now() - timedelta(minutes=11))
        self.assertEqual(self._verify(self.doc)[0].status_code, 202)

    def test_runs_across_documents_stop_at_the_daily_limit(self):
        # Five free-tier credits are not needed for this: runs that write no
        # report never touch the credit pool, which is the gap being closed.
        # A Premium owner has the credits, so the daily limit is what binds.
        from matchmaking.models import Application
        Application.objects.create(user=self.owner, company_name='VerifyCo', founder_name='V', email='v@t.com',
                                   description='t', sector='SaaS', stage='Seed', is_premium=True)
        docs = [self._doc(self.owner) for _ in range(6)]
        codes = [self._verify(d)[0].status_code for d in docs]
        self.assertEqual(codes, [202] * 5 + [429])
        self.assertIn("today's verification limit", self._verify(self._doc(self.owner))[0].json()['error'])

    def test_a_refused_run_counts_against_nothing(self):
        self._verify(self.doc)
        before = RateLimitEvent.objects.count()
        self._verify(self.doc)
        self.assertEqual(RateLimitEvent.objects.count(), before)

    def test_staff_are_not_limited(self):
        staff = User.objects.create_user('tdv_staff', password='x', is_staff=True)
        self.client.force_login(staff)
        codes = [self._verify(self.doc)[0].status_code for _ in range(3)]
        self.assertEqual(codes, [202, 202, 202])

    def test_another_user_is_still_refused_before_any_counting(self):
        self.client.force_login(User.objects.create_user('tdv_other', password='x'))
        response, queued, _ = self._verify(self.doc)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(queued, 0)
        self.assertFalse(RateLimitEvent.objects.exists())

    def test_the_credit_check_still_answers_first(self):
        from zelda_api.truth_delta_models import TruthDeltaReport
        for _ in range(3):
            TruthDeltaReport.objects.create(document=self.doc, overall_truth_score=80.0,
                                            credibility_risk='low', summary='ok')
        response, queued, _ = self._verify(self.doc)
        self.assertEqual(response.status_code, 402)
        self.assertEqual(queued, 0)
        self.assertFalse(RateLimitEvent.objects.exists())

    def test_a_counter_failure_refuses_the_run(self):
        from django.db import DatabaseError
        with mock.patch('accounts.rate_limits.RateLimitEvent.objects.create', side_effect=DatabaseError('down')):
            response, queued, _ = self._verify(self.doc)
        self.assertEqual(response.status_code, 429)
        self.assertEqual(queued, 0)
