"""Staff feedback category: private responses, truthful denominators and filters."""
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from accounts.mfa_test_support import grant_staff_mfa
from billing.models import ReportFeedback, ZeldaOrder
from zelda_api.vector_models import DocumentSource


class ReportFeedbackAdminTests(TestCase):
    def setUp(self):
        self.staff = get_user_model().objects.create_user('feedback-staff', is_staff=True)
        self.user = get_user_model().objects.create_user('report-reader', email='reader@example.test')
        self.url = reverse('ops:report_feedback')
        self.document = DocumentSource.objects.create(
            uploaded_by=self.user, filename='deck.pdf', source_entity='Example business',
        )
        self.yes = ReportFeedback.objects.create(
            user=self.user, document=self.document, report_key='entity', will_use=True,
            comment='Clear next steps',
        )
        ReportFeedback.objects.create(user=self.staff, document=self.document, report_key='entity', will_use=False, comment='More examples')
        ReportFeedback.objects.create(user=self.user, document=self.document, report_key='ic_memo', will_use=True)
        self.client.force_login(self.staff)
        grant_staff_mfa(self.client, self.staff)

    def test_category_is_staff_only(self):
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)
        self.client.force_login(self.user)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 302)
        self.assertNotContains(response, 'More examples', status_code=302)

    def test_summary_counts_submitted_answers_and_groups_by_report(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['totals'], {'total': 3, 'yes': 2, 'no': 1, 'yes_percent': 66.7})
        entity = next(row for row in response.context['summaries'] if row['report_key'] == 'entity')
        self.assertEqual((entity['total'], entity['yes'], entity['no'], entity['yes_percent']), (2, 1, 1, 50.0))
        self.assertContains(response, 'Closing or skipping feedback does not count as No')
        self.assertContains(response, 'Clear next steps')
        self.assertIn('no-store', response['Cache-Control'])

    def test_report_answer_and_comment_filters(self):
        response = self.client.get(self.url, {'report': 'entity', 'answer': 'no', 'comments': '1'})
        self.assertEqual(response.context['totals']['total'], 1)
        self.assertContains(response, 'More examples')
        self.assertNotContains(response, 'Clear next steps')
        self.assertEqual(response.context['selected_report'], 'entity')
        self.assertEqual(response.context['selected_answer'], 'no')

    def test_search_matches_comments_or_users(self):
        response = self.client.get(self.url, {'q': 'next steps'})
        self.assertEqual(response.context['totals']['total'], 1)
        response = self.client.get(self.url, {'q': 'reader@example.test'})
        self.assertEqual(response.context['totals']['total'], 2)

    def test_empty_filters_are_safe_and_do_not_show_misleading_percentage(self):
        response = self.client.get(self.url, {'q': 'absent-term'})
        self.assertEqual(response.context['totals']['total'], 0)
        self.assertIsNone(response.context['totals']['yes_percent'])
        self.assertContains(response, 'No feedback matches these filters yet.')
        response = self.client.get(self.url, {'report': 'unknown', 'answer': 'maybe', 'page': 'bad'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['totals']['total'], 3)

    def test_comments_are_escaped_and_latest_answer_replaces_old_counts(self):
        self.yes.will_use = False
        self.yes.comment = '<script>alert("feedback")</script>'
        self.yes.save()
        response = self.client.get(self.url)
        self.assertEqual(response.context['totals']['no'], 2)
        self.assertContains(response, '&lt;script&gt;')
        self.assertNotContains(response, '<script>alert("feedback")</script>')

    def test_pagination_preserves_filters_and_shows_order_reference(self):
        for index in range(26):
            order = ZeldaOrder.objects.create(
                user=self.user, source_document=self.document, product='entity', reports=['entity'], amount=999,
            )
            ReportFeedback.objects.create(user=self.user, order=order, report_key='entity', will_use=False, comment=f'Order response {index}')
        response = self.client.get(self.url, {'answer': 'no', 'comments': '1'})
        self.assertEqual(len(response.context['feedback_page']), 25)
        self.assertContains(response, 'answer=no')
        self.assertContains(response, 'page=2')
        response = self.client.get(self.url, {'answer': 'no', 'comments': '1', 'page': 2})
        self.assertEqual(len(response.context['feedback_page']), 2)
        self.assertContains(response, 'Order')

    def test_ops_dashboard_and_navigation_link_to_new_category(self):
        response = self.client.get(reverse('ops:dashboard'))
        self.assertContains(response, self.url)

    def test_review_page_is_read_only(self):
        self.assertEqual(self.client.post(self.url, {'will_use': 'no'}).status_code, 405)
        self.assertEqual(ReportFeedback.objects.count(), 3)
