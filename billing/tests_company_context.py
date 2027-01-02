from types import SimpleNamespace
from unittest import mock

from django.test import SimpleTestCase, override_settings

from .company_context import TERMS_VERSION, collect_snapshot, public_domain, report_section, requested_snapshot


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
