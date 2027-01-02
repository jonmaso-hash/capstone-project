from datetime import date
from unittest import mock

from django.core.cache import cache
from django.test import SimpleTestCase, override_settings

from . import entity_verification, rdap, safe_fetch

REGISTRY = 'https://rdap.verisign.com/com/v1/'
DOMAIN = 'example.com'
QUERY = f'{REGISTRY}domain/{DOMAIN}'
BOOTSTRAP = {'services': [[['com'], ['http://example.org/rdap/', REGISTRY]]]}
RECORD = {
    'objectClassName': 'domain',
    'ldhName': 'EXAMPLE.COM',
    'events': [
        {'eventAction': 'registration', 'eventDate': '2019-05-01T12:00:00Z'},
        {'eventAction': 'expiration', 'eventDate': '2030-05-01T12:00:00Z'},
        {'eventAction': 'last changed', 'eventDate': '2020-05-01T12:00:00Z'},
        {'eventAction': 'last update of RDAP database', 'eventDate': '2021-05-01T12:00:00Z'},
    ],
    'entities': [
        {'roles': ['registrant'], 'vcardArray': ['vcard', [['fn', {}, 'text', 'Private Name']]]},
        {'roles': ['registrar'], 'vcardArray': ['vcard', [['fn', {}, 'text', 'Example Registrar']]]},
    ],
}


class RDAPLookupTests(SimpleTestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def test_registrable_domain_preserves_custom_domain_and_skips_shared_hosts(self):
        self.assertEqual(rdap.registrable_domain('sales.example.co.uk'), ('example.co.uk', ''))
        for host in ('business.wixsite.com', 'business.blogspot.com'):
            with self.subTest(host=host):
                name, explanation = rdap.registrable_domain(host)
                self.assertFalse(name)
                self.assertIn('shared-hosting', explanation)

    @mock.patch('zelda_api.rdap.fetch_public_json')
    def test_fetches_authoritative_https_record_and_caches_only_report_fields(self, fetch):
        fetch.side_effect = [(rdap.BOOTSTRAP_URL, BOOTSTRAP), (QUERY, RECORD)]
        record = rdap.lookup_registration(DOMAIN)
        self.assertEqual((record.domain, record.registered, record.protocol, record.source_url),
                         (DOMAIN, date(2019, 5, 1), 'RDAP', QUERY))
        self.assertEqual(record.registrar, 'Example Registrar')
        self.assertEqual(record.expires, date(2030, 5, 1))
        self.assertEqual(record.changed, date(2020, 5, 1))
        self.assertIsNotNone(record.retrieved_at)
        self.assertFalse(record.registrant_org)
        self.assertEqual(rdap.outcome_summary()['success_rate'], 100.0)
        self.assertEqual(rdap.lookup_registration(DOMAIN), record)
        self.assertEqual(fetch.call_args_list, [mock.call(rdap.BOOTSTRAP_URL), mock.call(QUERY)])
        self.assertEqual(rdap.outcome_summary()['total'], 1)

    @mock.patch('zelda_api.rdap.fetch_public_json')
    def test_429_backs_off_registry_and_records_outcomes(self, fetch):
        fetch.side_effect = [(rdap.BOOTSTRAP_URL, BOOTSTRAP), safe_fetch.FetchError('Rate limited.', status=429)]
        self.assertIsNone(rdap.lookup_registration(DOMAIN))
        self.assertIsNone(rdap.lookup_registration('another.com'))
        self.assertEqual(fetch.call_count, 2)
        summary = rdap.outcome_summary()
        self.assertEqual(summary['success_rate'], 0.0)
        self.assertEqual(dict(summary['outcomes'])['Rate limited'], 2)

    def test_domain_infrastructure_and_public_organization_exclude_contacts(self):
        payload = {
            **RECORD, 'status': ['client hold', 'active'], 'nameservers': [{'ldhName': 'NS1.EXAMPLE.COM'}],
            'entities': [*RECORD['entities'], {'roles': ['registrant'], 'vcardArray': ['vcard', [
                ['org', {}, 'text', ['Example Company LLC', 'Internal department']],
                ['fn', {}, 'text', 'Private Registrant Name'],
                ['email', {}, 'text', 'private@example.com'],
            ]]}],
            'events': [*RECORD['events'], {'eventAction': 'transfer', 'eventDate': '2019-06-01T00:00:00Z'}],
        }
        record = rdap._parse(DOMAIN, QUERY, payload)
        self.assertEqual(record.registrant_org, 'Example Company LLC')
        self.assertEqual(record.nameservers, ('ns1.example.com',))
        self.assertEqual(record.statuses, ('client hold', 'active'))
        self.assertIn(('Domain transferred (RDAP)', date(2019, 6, 1)), record.history)
        self.assertNotIn('Private Registrant Name', repr(record))
        self.assertNotIn('private@example.com', repr(record))
        self.assertNotIn('Internal department', repr(record))

    @mock.patch('zelda_api.rdap.fetch_public_json')
    def test_wrong_domain_and_registry_outage_do_not_enter_cache(self, fetch):
        fetch.side_effect = [
            (rdap.BOOTSTRAP_URL, BOOTSTRAP), (QUERY, {**RECORD, 'ldhName': 'OTHER.COM'}),
            safe_fetch.FetchError('Registry unavailable.'), (QUERY, RECORD),
        ]
        self.assertIsNone(rdap.lookup_registration(DOMAIN))
        self.assertIsNone(rdap.lookup_registration(DOMAIN))
        self.assertEqual(rdap.lookup_registration(DOMAIN).registered, date(2019, 5, 1))

    @override_settings(ZELDA_RDAP_ENABLED=True)
    @mock.patch('zelda_api.entity_verification.lookup_domain_creation_date')
    @mock.patch('zelda_api.rdap.fetch_public_json')
    def test_whois_fallback_for_missing_registry_and_no_query_for_shared_host(self, fetch, whois):
        fetch.return_value = rdap.BOOTSTRAP_URL, BOOTSTRAP
        whois.return_value = (date(2021, 6, 7), '')
        self.assertEqual(entity_verification._domain_registration('sub.example.io').protocol, 'WHOIS')
        whois.assert_called_once_with('example.io')
        fetch.assert_called_once_with(rdap.BOOTSTRAP_URL)
        result = entity_verification._domain_registration('company.wixsite.com')
        self.assertIsNone(result.registered)
        self.assertIn('shared-hosting', result.error)
        self.assertEqual(whois.call_count, 1)
        self.assertEqual(fetch.call_count, 1)

    @override_settings(ZELDA_RDAP_ENABLED=False)
    @mock.patch('zelda_api.entity_verification.lookup_domain_creation_date', return_value=(date(2020, 1, 1), ''))
    @mock.patch('zelda_api.rdap.fetch_public_json')
    def test_flag_off_keeps_legacy_whois_lookup(self, fetch, whois):
        self.assertEqual(entity_verification._domain_registration(DOMAIN).registered, date(2020, 1, 1))
        whois.assert_called_once_with(DOMAIN)
        fetch.assert_not_called()


class RegistryTransportTests(SimpleTestCase):
    @mock.patch('zelda_api.safe_fetch._public_address', return_value='93.184.216.34')
    @mock.patch('zelda_api.safe_fetch._send')
    def test_registry_responses_use_pinned_https_and_json(self, send, resolver):
        send.return_value = (200, {'Content-Type': 'application/rdap+json; charset=utf-8'}, [b'{"ok": true}'])
        self.assertEqual(safe_fetch.fetch_public_json(QUERY), (QUERY, {'ok': True}))
        resolver.assert_called_once_with('rdap.verisign.com', 443)
        send.assert_called_once_with('93.184.216.34', QUERY, 'rdap.verisign.com',
                                     accept='application/rdap+json,application/json')

    @mock.patch('zelda_api.safe_fetch._public_address', return_value='93.184.216.34')
    @mock.patch('zelda_api.safe_fetch._send')
    def test_insecure_registry_redirect_is_refused_and_body_closed(self, send, resolver):
        body = mock.Mock()
        send.return_value = (302, {'Location': 'http://rdap.verisign.com/'}, body)
        with self.assertRaisesMessage(safe_fetch.FetchError, 'Registry lookups require HTTPS'):
            safe_fetch.fetch_public_json(QUERY)
        self.assertEqual(send.call_count, 1)
        self.assertEqual(resolver.call_count, 1)
        body.close.assert_called_once()
