from types import SimpleNamespace
from unittest import mock

import requests
from django.core.cache import cache
from django.test import SimpleTestCase, override_settings

from zelda_api import coresignal
from .company_context import (
    CORESIGNAL_NOTICE_VERSION, TERMS_VERSION, collect_snapshot, collect_workforce_snapshot,
    public_domain, report_section, requested_snapshot, requested_workforce_snapshot, workforce_report_section,
)


@override_settings(ZELDA_COMPANYENRICH_REPORTS_ENABLED=True)
class CompanyContextTests(SimpleTestCase):
    def test_domain_lookup_drops_private_address_and_url_parts(self):
        self.assertEqual(public_domain('https://www.acme.com/q/secret?user=private'), 'acme.com')
        for value in ('http://172.16.0.1/', '10.0.0.3', 'alice@example.com',
                      'https://user:secret@example.com', 'app.local', 'app.internal', 'foo.com\\other'):
            with self.subTest(value=value):
                self.assertEqual(public_domain(value), '')

    def test_only_requests_enrichment_after_disclosed_terms_and_when_domain_is_available(self):
        private = SimpleNamespace(external_cik='')
        public = SimpleNamespace(external_cik='0000320193')
        data = {'companyenrich_terms': TERMS_VERSION, 'company_website': 'https://www.acme.com/pricing'}
        self.assertEqual(requested_snapshot(private, data), {
            'status': 'requested', 'domain': 'acme.com', 'terms': TERMS_VERSION,
        })
        self.assertEqual(requested_snapshot(public, {'companyenrich_terms': TERMS_VERSION})['domain'], '')
        self.assertIsNone(requested_snapshot(private, {'companyenrich_terms': TERMS_VERSION}))
        self.assertIsNone(requested_snapshot(public, {'companyenrich_terms': 'old'}))
        with override_settings(ZELDA_COMPANYENRICH_REPORTS_ENABLED=False):
            self.assertIsNone(requested_snapshot(public, data))

    @mock.patch('billing.company_context.companyenrich.company_footprint')
    @mock.patch('billing.company_context.sec_identity.company_record', return_value={'website': 'https://www.acme.com'})
    def test_prefers_sec_domain_and_reports_only_the_allowed_footprint(self, record, lookup):
        lookup.return_value = {
            'domain': 'acme.com', 'website': 'https://www.acme.com', 'industry': 'Industrial tooling',
            'founded_year': 2017, 'legalName': 'Wrong LLC', 'revenue': '500M', 'employees': '8000',
        }
        public = SimpleNamespace(external_cik='0000000001')
        snapshot = collect_snapshot(public, {'status': 'requested', 'domain': 'other.com', 'terms': TERMS_VERSION})
        record.assert_called_once_with('0000000001')
        lookup.assert_called_once_with('acme.com')
        self.assertEqual(snapshot['status'], 'found')
        self.assertEqual(snapshot['domain_source'], 'Website listed in the SEC company record')
        rendered = report_section(snapshot)
        self.assertIn('Reported founding year: 2017', rendered['text'])
        self.assertIn('Industry: Industrial tooling', rendered['text'])
        for value in ('Wrong LLC', '500M', '8000', 'other.com'):
            self.assertNotIn(value, rendered['text'])

    @mock.patch('billing.company_context.companyenrich.company_footprint')
    def test_unmatched_domain_outage_and_disabled_provider_do_not_create_report_fields(self, lookup):
        document = SimpleNamespace(external_cik='')
        request = {'status': 'requested', 'domain': 'acme.com', 'terms': TERMS_VERSION}
        lookup.return_value = {'domain': 'different.com', 'industry': 'Something else'}
        self.assertIsNone(report_section(collect_snapshot(document, request)))
        lookup.side_effect = RuntimeError('provider unavailable')
        with self.assertLogs('billing.company_context', 'WARNING'):
            result = collect_snapshot(document, request)
        self.assertEqual(result['status'], 'unavailable')
        self.assertIsNone(report_section(result))
        with override_settings(ZELDA_COMPANYENRICH_REPORTS_ENABLED=False):
            self.assertIsNone(report_section({'status': 'found'}))


@override_settings(ZELDA_CORESIGNAL_REPORTS_ENABLED=True, CORESIGNAL_API_KEY='test-key')
class WorkforceContextTests(SimpleTestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.document = SimpleNamespace(external_cik='', source_entity='Acme Tools, Inc.')
        self.request = {'status': 'requested', 'domain': 'acme.com', 'terms': CORESIGNAL_NOTICE_VERSION}
        self.record = {
            'company_name': 'Acme Tools', 'website_domain': 'acme.com', 'is_deleted': 0,
            'employees_count': 348, 'active_job_postings_count': 0, 'key_executives': ['Private data'],
        }

    def test_requires_disclosure_and_a_valid_website_or_sec_selection(self):
        data = {'coresignal_notice': CORESIGNAL_NOTICE_VERSION, 'company_website': 'https://www.acme.com/path?secret=x'}
        self.assertEqual(requested_workforce_snapshot(self.document, data), self.request)
        self.assertIsNone(requested_workforce_snapshot(self.document, {'company_website': 'acme.com'}))
        self.assertIsNone(requested_workforce_snapshot(self.document, {**data, 'company_website': 'http://127.0.0.1/'}))
        with override_settings(ZELDA_CORESIGNAL_REPORTS_ENABLED=False):
            self.assertIsNone(requested_workforce_snapshot(self.document, data))

    @mock.patch('zelda_api.coresignal.requests.get')
    def test_aggregate_only_request_and_cache_preserve_zero_postings(self, get):
        get.return_value = mock.Mock(status_code=200, **{'json.return_value': self.record})
        for _ in range(2):
            snapshot = collect_workforce_snapshot(self.document, self.request)
            self.assertEqual(snapshot['status'], 'found')
        get.assert_called_once()
        self.assertEqual(get.call_args.args, (coresignal.ENDPOINT,))
        self.assertEqual(get.call_args.kwargs['params']['website'], 'acme.com')
        self.assertEqual(get.call_args.kwargs['params']['bundle'], 'company_intelligence')
        self.assertNotIn('key_executives', get.call_args.kwargs['params']['fields'])
        self.assertEqual(get.call_args.kwargs['headers']['apikey'], 'test-key')
        self.assertFalse(get.call_args.kwargs['allow_redirects'])
        self.assertNotIn('key_executives', snapshot)
        section = workforce_report_section(snapshot)
        self.assertIn('Professional profiles linked to the company: 348', section['text'])
        self.assertIn('Active job postings tracked by Coresignal: 0', section['text'])
        self.assertTrue(section['screen_only'])

    @mock.patch('billing.company_context.coresignal.company_workforce')
    @mock.patch('billing.company_context.sec_identity.company_record', return_value={'website': 'https://acme.com'})
    def test_sec_domain_takes_precedence_and_unrelated_deleted_or_invalid_rows_are_skipped(self, sec, lookup):
        self.document.external_cik = '0000000001'
        for fields in (
            {'website_domain': 'other.com'},
            {'company_name': 'Other Tools'},
            {'is_deleted': 1},
            {'employees_count': True, 'active_job_postings_count': None},
        ):
            with self.subTest(fields=fields):
                lookup.return_value = ('found', {**self.record, **fields})
                snapshot = collect_workforce_snapshot(self.document, {**self.request, 'domain': 'also-other.com'})
                lookup.assert_called_with('acme.com')
                self.assertIsNone(workforce_report_section(snapshot))
        sec.assert_called_with('0000000001')

    @mock.patch('zelda_api.coresignal.requests.get')
    def test_outage_preserves_domain_for_retry_and_missing_record_is_cached(self, get):
        get.side_effect = [requests.Timeout(), mock.Mock(status_code=404)]
        with self.assertLogs('zelda_api.coresignal', 'WARNING'):
            outage = collect_workforce_snapshot(self.document, self.request)
        self.assertEqual(outage, {**self.request, 'status': 'unavailable'})
        self.assertIsNone(workforce_report_section(outage))
        missing = collect_workforce_snapshot(self.document, outage)
        self.assertEqual(missing['status'], 'no_data')
        self.assertIsNone(workforce_report_section(missing))
        self.assertEqual(collect_workforce_snapshot(self.document, self.request), missing)
        self.assertEqual(get.call_count, 2)
