"""Feedback is saved once, private to its viewer, and only for completed reports."""
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from billing.models import ReportFeedback, ZeldaOrder
from billing.report_feedback import feedback_url
from zelda_api.vector_models import BusinessValuationReport, DocumentSource


class ReportFeedbackTests(TestCase):
    def setUp(self):
        patcher = patch('matchmaking.signals.generate_profile_embedding', return_value=[])
        patcher.start()
        self.addCleanup(patcher.stop)
        self.user = get_user_model().objects.create_user('feedback-owner')
        self.other = get_user_model().objects.create_user('feedback-other')
        self.document = DocumentSource.objects.create(
            uploaded_by=self.user, filename='evidence.pdf', source_entity='Example',
            is_external_subject=True, is_product_input=True,
        )
        self.order = ZeldaOrder.objects.create(
            user=self.user, source_document=self.document, product='complete_bundle',
            reports=['entity', 'ic_memo', 'truth_delta', 'valuation', 'intelligence_memo'],
            amount=4999, status='ready', paid_at=timezone.now(), finished_at=timezone.now(),
        )
        self.url = feedback_url(order=self.order, report_key='entity')
        self.client.force_login(self.user)

    def test_vote_is_saved_without_requiring_comment_and_reload_restores_it(self):
        response = self.client.post(self.url, {'will_use': 'yes'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'ready': True, 'will_use': 'yes', 'comment': ''})
        self.assertEqual(self.client.get(self.url).json(), response.json())
        self.assertIn('no-store', response['Cache-Control'])

    def test_no_follow_up_and_changed_vote_update_one_answer(self):
        self.client.post(self.url, {'will_use': 'yes'})
        for _ in range(2):
            response = self.client.post(self.url, {'will_use': 'no', 'comment': '  More examples  '})
            self.assertEqual(response.status_code, 200)
        feedback = ReportFeedback.objects.get()
        self.assertFalse(feedback.will_use)
        self.assertEqual(feedback.comment, 'More examples')
        self.assertEqual(feedback.user, self.user)

    def test_each_report_and_purchase_has_its_own_answer(self):
        for key in self.order.reports:
            self.assertEqual(self.client.post(feedback_url(order=self.order, report_key=key), {'will_use': 'yes'}).status_code, 200)
        self.order.pk = None
        self.order.save()
        self.client.post(feedback_url(order=self.order, report_key='entity'), {'will_use': 'no'})
        self.assertEqual(ReportFeedback.objects.count(), 6)

    def test_another_user_cannot_read_or_change_order_feedback(self):
        self.client.post(self.url, {'will_use': 'yes', 'comment': 'Private'})
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.assertEqual(self.client.post(self.url, {'will_use': 'no'}).status_code, 404)
        self.assertEqual(ReportFeedback.objects.get().comment, 'Private')

    def test_not_ready_or_unpaid_orders_cannot_be_rated(self):
        for status, paid_at in [('processing', timezone.now()), ('failed', timezone.now()), ('ready', None)]:
            ZeldaOrder.objects.filter(pk=self.order.pk).update(status=status, paid_at=paid_at)
            self.assertFalse(self.client.get(self.url).json()['ready'])
            self.assertEqual(self.client.post(self.url, {'will_use': 'yes'}).status_code, 409)
        self.assertFalse(ReportFeedback.objects.exists())

    def test_missing_or_unpurchased_report_is_not_a_feedback_target(self):
        ZeldaOrder.objects.filter(pk=self.order.pk).update(reports=['entity'])
        for key in ['ic_memo', 'arbitrary']:
            url = feedback_url(order=self.order, report_key=key)
            self.assertEqual(self.client.post(url, {'will_use': 'yes'}).status_code, 404)

    def test_invalid_answers_never_overwrite_saved_feedback(self):
        self.client.post(self.url, {'will_use': 'yes', 'comment': 'Keep'})
        for data in [{}, {'will_use': 'maybe'}, {'will_use': 'no', 'comment': 'x' * 2001}]:
            self.assertEqual(self.client.post(self.url, data).status_code, 400)
        self.assertEqual(ReportFeedback.objects.get().comment, 'Keep')

    def test_authentication_and_csrf_are_required(self):
        self.client.logout()
        self.assertEqual(self.client.post(self.url, {'will_use': 'yes'}).status_code, 302)
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.user)
        self.assertEqual(csrf_client.post(self.url, {'will_use': 'yes'}).status_code, 403)
        self.assertFalse(ReportFeedback.objects.exists())

    def test_purchased_report_renders_exact_copy_and_csrf_token(self):
        url = reverse('billing:zelda_report', args=[self.order.pk, 'entity'])
        with patch('billing.fulfillment.report_sections', return_value=[]):
            response = self.client.get(url)
        self.assertContains(response, 'Will you use this report?')
        self.assertContains(response, '👍 Yes')
        self.assertContains(response, '👎 No')
        self.assertContains(response, 'aria-label="Close feedback"')
        self.assertContains(response, 'Skip feedback')
        self.assertContains(response, 'csrfmiddlewaretoken')
        self.assertContains(response, self.url)

    def test_download_never_contains_feedback(self):
        url = reverse('billing:zelda_report', args=[self.order.pk, 'truth_delta'])
        with patch('billing.fulfillment.report_sections', return_value=[]):
            response = self.client.get(url, {'download': '1'})
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'data-report-feedback')
        self.assertNotContains(response, 'report_feedback.js')

    def valuation(self, **kwargs):
        document = DocumentSource.objects.create(
            uploaded_by=self.user, filename='valuation.pdf', source_entity='Example',
            document_type='business_valuation', **kwargs,
        )
        return document, feedback_url(document=document, report_key='valuation')

    def test_document_feedback_waits_for_completed_full_valuation(self):
        document, url = self.valuation()
        self.assertFalse(self.client.get(url).json()['ready'])
        self.assertEqual(self.client.post(url, {'will_use': 'yes'}).status_code, 409)
        BusinessValuationReport.objects.create(document=document)
        self.assertEqual(self.client.post(url, {'will_use': 'yes'}).status_code, 200)
        DocumentSource.objects.filter(pk=document.pk).update(valuation_tier='preview')
        self.assertFalse(self.client.get(url).json()['ready'])
        self.assertEqual(self.client.post(url, {'will_use': 'no'}).status_code, 409)

    def test_document_feedback_is_scoped_to_each_authorized_viewer(self):
        document, url = self.valuation()
        BusinessValuationReport.objects.create(document=document)
        self.client.post(url, {'will_use': 'yes', 'comment': 'Owner only'})
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.other.is_staff = True
        self.other.save(update_fields=['is_staff'])
        from accounts.mfa_test_support import grant_staff_mfa
        grant_staff_mfa(self.client, self.other)
        self.assertIsNone(self.client.get(url).json()['will_use'])
        self.client.post(url, {'will_use': 'no'})
        self.assertEqual(ReportFeedback.objects.count(), 2)

    def test_truth_delta_completion_failure_and_hidden_document_gates(self):
        from zelda_api.truth_delta_models import TruthDeltaReport
        document = DocumentSource.objects.create(uploaded_by=self.user, filename='deck.pdf', source_entity='Example')
        url = feedback_url(document=document, report_key='truth_delta')
        self.assertFalse(self.client.get(url).json()['ready'])
        TruthDeltaReport.objects.create(document=document)
        self.assertTrue(self.client.get(url).json()['ready'])
        self.client.post(url, {'will_use': 'yes'})
        DocumentSource.objects.filter(pk=document.pk).update(verification_failed_at=timezone.now())
        self.assertFalse(self.client.get(url).json()['ready'])
        self.assertEqual(self.client.post(url, {'will_use': 'no'}).status_code, 409)
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_ic_memo_gate_requires_a_generated_memo_and_an_authorized_reader(self):
        from matchmaking.models import Application
        from zelda_api.vector_models import IntelligenceMemo
        Application.objects.create(user=self.user, company_name='Example')
        document = DocumentSource.objects.create(
            uploaded_by=self.user, filename='deck.pdf', source_entity='Example', status='analyzed',
        )
        url = feedback_url(document=document, report_key='ic_memo')
        self.assertFalse(self.client.get(url).json()['ready'])
        IntelligenceMemo.objects.create(document=document, executive_summary='Generated analysis')
        self.assertEqual(self.client.post(url, {'will_use': 'yes'}).status_code, 200)
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_company_overview_feedback_requires_investor_or_staff_and_visibility(self):
        from matchmaking.models import Application, InvestorApplication
        from zelda_api.vector_models import IntelligenceMemo
        Application.objects.create(user=self.user, company_name='Example', is_private=False)
        InvestorApplication.objects.create(user=self.other)
        document = DocumentSource.objects.create(
            uploaded_by=self.user, filename='deck.pdf', source_entity='Example', status='analyzed',
        )
        IntelligenceMemo.objects.create(document=document, executive_summary='Generated analysis')
        url = feedback_url(document=document, report_key='intelligence_memo')
        self.assertEqual(self.client.get(url).status_code, 404)
        self.client.force_login(self.other)
        self.assertEqual(self.client.post(url, {'will_use': 'no'}).status_code, 200)
        Application.objects.filter(user=self.user).update(is_private=True)
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_external_subjects_cannot_bypass_order_or_unknown_report_gate(self):
        for key in ['valuation', 'ic_memo', 'truth_delta', 'intelligence_memo', 'arbitrary']:
            url = feedback_url(document=self.document, report_key=key)
            self.assertEqual(self.client.post(url, {'will_use': 'yes'}).status_code, 404)

    def test_database_rejects_duplicate_or_ambiguous_targets(self):
        self.client.post(self.url, {'will_use': 'yes'})
        for kwargs in [
            {'order': self.order}, {}, {'order': self.order, 'document': self.document},
        ]:
            with self.assertRaises(IntegrityError), transaction.atomic():
                ReportFeedback.objects.create(user=self.user, report_key='entity', will_use=True, **kwargs)
