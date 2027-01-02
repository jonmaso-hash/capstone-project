from datetime import date, datetime, timezone
from types import SimpleNamespace
from unittest import mock

from django.test import SimpleTestCase, override_settings

from zelda_api.rdap import DomainRegistration
from . import domain_context


@override_settings(ZELDA_RDAP_ENABLED=True)
class DomainContextTests(SimpleTestCase):
    def test_website_explicitly_named_in_the_admitted_document_is_enough(self):
        document = SimpleNamespace(raw_text_full='Company website: https://example.com/hidden-path\n', external_cik='')
        request = domain_context.requested_snapshot(document, {'public_web': False})
        self.assertEqual(request['website'], 'example.com')
        self.assertEqual(request['website_source'], 'Website named in the submitted document')
        document.raw_text_full += 'Website: https://other.com\n'
        self.assertIsNone(domain_context.requested_snapshot(document, {}))

    @mock.patch('billing.domain_context.rdap.lookup_registration')
    @mock.patch('billing.domain_context.sec_identity.company_record', return_value={'website': 'https://example.com'})
    def test_gathers_only_the_selected_public_domain_and_cites_retrieval(self, sec, lookup):
        document = SimpleNamespace(raw_text_full='', external_cik='0000000001')
        record = DomainRegistration(
            domain='example.com', registered=date(2024, 3, 7), protocol='RDAP',
            source_url='https://registry.example.com/domain/example.com',
            retrieved_at=datetime(2026, 8, 3, 11, 15, tzinfo=timezone.utc),
            history=(('Domain registered (RDAP)', date(2024, 3, 7)),),
        )
        lookup.return_value = record
        requested = domain_context.requested_snapshot(document, {'company_website': 'https://somewhere-else.com/'})
        snapshot = domain_context.collect_snapshot(document, requested)
        sec.assert_called_once_with('0000000001')
        lookup.assert_called_once_with('example.com')
        order = SimpleNamespace(public_web_context={
            'rdap': snapshot, 'sources': [{'url': 'https://www.example.com/press'}],
            'companyenrich': {'status': 'found', 'domain': 'example.com'},
        }, entity_report_id=1, entity_report=SimpleNamespace(PUBLIC_RECORD='public_record', findings=[
            {'check': 'business_registration', 'result': 'public_record'},
        ]))
        section, events = domain_context.report_evidence(order, [('Founded', '2020')], include_companyenrich=True)
        self.assertIn('4 calendar years', section['text'])
        self.assertIn('CompanyEnrich', section['text'])
        self.assertIn('Firecrawl', section['text'])
        self.assertIn('Filed.dev', section['text'])
        self.assertIn('Unavailable in the public registry response', section['text'])
        self.assertIn('2026-08-03 11:15 UTC', section['text'])
        self.assertEqual(section['sources'][0]['url'], record.source_url)
        self.assertEqual(events, [('Domain registered (RDAP)', '2024-03-07', 'Domain registration')])
        exported, _ = domain_context.report_evidence(order, [])
        self.assertNotIn('CompanyEnrich', exported['text'])
