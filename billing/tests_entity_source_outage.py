"""Entity Integrity when public sources are temporarily unreachable (WO1 release behavior).

- Total outage (no completed check): the paid order fails, keeps its payment,
  and offers the existing free retry. Retrying fulfils the SAME order once.
- Partial outage: completed findings are kept; the report names the sources
  that could not be reached and labels those rows as a source outage.
- A completed check that found no record ("Not found") never reads like a
  timeout, and a non-outage "Couldn't check" (an ambiguous name) is still a report.
"""
import json
from unittest import mock

from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from billing.models import ZeldaOrder
from billing.tasks import fulfill_zelda_order
from billing.zelda_catalog import PRODUCTS
from notifications.models import Notification
from zelda_api import sec_identity
from zelda_api.entity_verification_models import EntityVerificationReport as R
from zelda_api.vector_models import DocumentSource

from .tests_zelda_launch_availability import make_role

TIMEOUT = sec_identity.SecUnavailable(sec_identity.UNREACHABLE, reason='timeout')
NIKE = sec_identity.FilerLookup('found', cik='0000320187', name='NIKE, Inc.')


class EntitySourceOutageTests(TestCase):
    def setUp(self):
        from matchmaking.tests import _mock_embedding_generation
        from django.contrib.auth import get_user_model
        _mock_embedding_generation(self)
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = make_role(get_user_model().objects.create_user('outage_founder', password='x'), 'founder')
        self.client.force_login(self.user)
        doc = DocumentSource.objects.create(
            uploaded_by=self.user, source_entity='NIKE, Inc.', filename='evidence.txt',
            raw_text_full='Company-provided evidence describing the business and its market. ' * 20,
            is_external_subject=True, is_product_input=True,
        )
        self.order = ZeldaOrder.objects.create(
            user=self.user, source_document=doc, product='entity', reports=['entity'],
            amount=PRODUCTS['entity'][1], status='paid', paid_at=timezone.now(), stripe_session_id='cs_paid_entity_outage',
        )
        # Nothing here may reach Stripe: a retry is never another charge.
        self.stripe_calls = []
        for target in ('stripe.checkout.Session.create', 'stripe.checkout.Session.retrieve', 'stripe.PaymentIntent.create'):
            patcher = mock.patch(target)
            self.stripe_calls.append(patcher.start())
            self.addCleanup(patcher.stop)

    def fulfil(self, **sec):
        with mock.patch.multiple(sec_identity, **sec), mock.patch('billing.tasks.monitor_zelda_order.delay'):
            fulfill_zelda_order(str(self.order.id))
        self.order.refresh_from_db()
        return self.order

    def sections(self):
        response = self.client.get(reverse('billing:zelda_report', args=[self.order.id, 'entity']))
        self.assertEqual(response.status_code, 200)
        return response.context['sections']

    def status_json(self):
        with mock.patch('billing.zelda_views.recover_order_payment', return_value={}):
            return self.client.get(reverse('billing:zelda_order_status', args=[self.order.id])).json()

    def test_total_outage_fails_the_paid_order_and_offers_the_free_retry(self):
        order = self.fulfil(find_sec_filer=mock.Mock(side_effect=TIMEOUT))
        self.assertEqual(order.status, 'failed')
        self.assertIsNotNone(order.paid_at)                       # the payment is kept
        self.assertEqual(order.entity_report.status, R.FAILED)
        self.assertEqual([(r['result'], r.get('reason')) for r in order.entity_report.findings],
                         [(R.COULDNT_CHECK, R.SOURCE_UNAVAILABLE)])
        self.assertTrue(Notification.objects.filter(recipient=self.user, notification_type='ZELDA_ANALYSIS_FAILED').exists())
        status = self.status_json()
        self.assertEqual((status['status'], status['failure_reason'], status['reports']), ('failed', 'source_unavailable', []))
        # A failed order has no readable report page.
        self.assertEqual(self.client.get(reverse('billing:zelda_report', args=[order.id, 'entity'])).status_code, 404)

    def test_retry_fulfils_the_same_order_once_with_no_second_charge(self):
        self.fulfil(find_sec_filer=mock.Mock(side_effect=TIMEOUT))
        failed_report = self.order.entity_report_id
        with mock.patch('billing.tasks.fulfill_zelda_order.delay') as queued:
            with self.captureOnCommitCallbacks(execute=True):
                first = self.client.post(reverse('billing:zelda_order_retry', args=[self.order.id]))
            with self.captureOnCommitCallbacks(execute=True):
                second = self.client.post(reverse('billing:zelda_order_retry', args=[self.order.id]))
        self.assertEqual(first.json(), {'status': 'paid'})
        self.assertEqual(second.status_code, 409)                 # a double click queues nothing more
        queued.assert_called_once_with(str(self.order.id))

        order = self.fulfil(find_sec_filer=mock.Mock(return_value=NIKE), company_record=mock.Mock(return_value={
            'stateOfIncorporation': 'OR'}), form_d_filings=mock.Mock(return_value=[]),
            files_annual_reports=mock.Mock(return_value=False))
        self.assertEqual(order.status, 'ready')
        self.assertNotEqual(order.entity_report_id, failed_report)
        self.assertEqual(order.entity_report.status, R.COMPLETE)
        # A stray second delivery of the queued task changes nothing.
        before = (order.entity_report_id, order.finished_at)
        self.fulfil(find_sec_filer=mock.Mock(side_effect=AssertionError('must not run again')))
        self.assertEqual((self.order.entity_report_id, self.order.finished_at), before)

        self.assertEqual(ZeldaOrder.objects.filter(user=self.user).count(), 1)
        self.assertEqual(ZeldaOrder.objects.get(pk=order.pk).amount, PRODUCTS['entity'][1])
        for stripe_call in self.stripe_calls:
            stripe_call.assert_not_called()
        titles = [section['title'] for section in self.sections()]
        self.assertNotIn('Sources not reached', titles)
        self.assertIn('SEC filer record', titles)

    def test_a_status_poll_during_the_retried_run_does_not_reopen_the_retry(self):
        """Reproduces WO1 QA: the order page polled status while the retried
        build was running. The order still pointed at the old FAILED report, so
        reconciliation flipped it back to failed, a second Retry click was
        accepted, and the report was built twice."""
        self.fulfil(find_sec_filer=mock.Mock(side_effect=TIMEOUT))
        with mock.patch('billing.tasks.fulfill_zelda_order.delay'):
            with self.captureOnCommitCallbacks(execute=True):
                self.client.post(reverse('billing:zelda_order_retry', args=[self.order.id]))
        seen = {}

        def sec_answers_while_the_page_polls(*args, **kwargs):
            seen['poll'] = self.status_json()['status']
            with mock.patch('billing.tasks.fulfill_zelda_order.delay') as queued:
                with self.captureOnCommitCallbacks(execute=True):
                    seen['second_retry'] = self.client.post(
                        reverse('billing:zelda_order_retry', args=[self.order.id])).status_code
            seen['queued_again'] = queued.called
            return sec_identity.FilerLookup('not_found')

        built_before = R.objects.count()
        order = self.fulfil(find_sec_filer=mock.Mock(side_effect=sec_answers_while_the_page_polls))
        self.assertEqual(seen, {'poll': 'processing', 'second_retry': 409, 'queued_again': False})
        self.assertEqual(order.status, 'ready')
        self.assertEqual(R.objects.count(), built_before + 1)     # exactly one new report for the retry

    def test_partial_outage_keeps_completed_findings_and_names_the_unreached_source(self):
        order = self.fulfil(find_sec_filer=mock.Mock(return_value=NIKE), company_record=mock.Mock(side_effect=TIMEOUT))
        self.assertEqual((order.status, order.entity_report.status), ('ready', R.COMPLETE))
        sections = self.sections()
        self.assertEqual(sections[0]['title'], 'Sources not reached')
        self.assertIn('could not be reached when this report was generated: SEC EDGAR.', sections[0]['text'])
        self.assertIn('does not mean a record was not found', sections[0]['text'])
        by_title = {section['title']: section['text'] for section in sections[1:]}
        self.assertIn('SEC lists NIKE, Inc. (CIK 0000320187).', by_title['SEC filer record'])
        self.assertIn('Result: Matches', by_title['SEC filer record'])
        self.assertIn("Result: Couldn't check (source unavailable)", by_title['SEC state of incorporation'])
        self.assertEqual(self.status_json()['failure_reason'], None)

    def test_a_completed_not_found_is_not_a_timeout(self):
        order = self.fulfil(find_sec_filer=mock.Mock(return_value=sec_identity.FilerLookup('not_found')))
        self.assertEqual((order.status, order.entity_report.status), ('ready', R.COMPLETE))
        [row] = order.entity_report.findings
        self.assertEqual((row['result'], 'reason' in row), (R.NOT_FOUND, False))
        [section] = self.sections()
        self.assertIn('Result: Not found', section['text'])
        self.assertNotIn('source unavailable', section['text'])

    def test_an_ambiguous_name_is_a_completed_check_not_an_outage(self):
        order = self.fulfil(find_sec_filer=mock.Mock(return_value=sec_identity.FilerLookup('ambiguous')))
        self.assertEqual((order.status, order.entity_report.status), ('ready', R.COMPLETE))
        [section] = self.sections()
        self.assertIn("Result: Couldn't check\n", section['text'] + '\n')
        self.assertNotIn('source unavailable', section['text'])
