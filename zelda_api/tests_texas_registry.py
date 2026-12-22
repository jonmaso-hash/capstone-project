"""
Texas registration through the Comptroller: Davis Chemical Services, L.L.C. as the regression case.

Measured 2026-12-10: Filed answers a Texas query from "Texas Comptroller of
Public Accounts (Socrata)", not the "Texas SOS" source the 2026-10-02 sweep
recorded, so every Texas checkout fell through to "Couldn't check" and the
buyer got nothing. The Comptroller does republish SOS registration fields --
its own account-status page for Davis lists the SOS registration date
10/21/2011 and the registered agent -- but its `stateEntityId` is the 11-digit
TAXPAYER number (14536974406), not the SOS file number (0801497128).

So the rules these tests hold:
  * Comptroller fields are used only in Texas, only the fields the fixture
    lists, and are attributed to the Comptroller AS SOS registration information.
  * A file-number match or mismatch needs an explicit SOS file-number field.
    The taxpayer number is never compared; the report says the SOS number
    could not be verified from this source.
  * Leading zeros are part of the number.
  * An unsupported source, a missing SOS number and a confirmed mismatch read
    differently, and every outcome carries the official Texas lookup link.
  * The SEC "not found" row stays its own row.

DAVIS_DETAIL is the real Filed detail response, trimmed of officers only.
"""
import copy
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import SimpleTestCase, TestCase

from . import filed, filed_authority
from .entity_verification import add_document_registration_finding
from .entity_verification_models import EntityVerificationReport as R

COMPTROLLER = 'Texas Comptroller of Public Accounts (Socrata)'
TX_LOOKUP = 'https://comptroller.texas.gov/taxes/franchise/account-status/search'
SOS_FILE_NUMBER = '0801497128'
TAXPAYER_NUMBER = '14536974406'
UNVERIFIED = 'SOS file number could not be verified from this source.'

DAVIS_DETAIL = {
    'data': {
        'id': 'e36a931c-0bc8-42e1-be5e-94b8903a0f5b',
        'name': 'DAVIS CHEMICAL SERVICES, L.L.C.',
        'state': 'TX',
        'stateEntityId': TAXPAYER_NUMBER,
        'type': 'LLC',
        'status': 'Active',
        'formedDate': '2011-10-21',
        'registeredAgent': {'name': 'COGENCY GLOBAL INC.',
                            'address': '1601 ELM ST., SUITE 4360, DALLAS, TX, 75201'},
        'recordClass': 'registry_entity',
        'jurisdictionLevel': 'state',
        'sourceAgency': 'Texas Comptroller of Public Accounts',
    },
    'meta': {'source': COMPTROLLER, 'lastUpdated': '2026-11-14T09:30:13.127942+00:00'},
}


def detail(source=COMPTROLLER, **data):
    record = copy.deepcopy(DAVIS_DETAIL)
    record['meta']['source'] = source
    record['data'].update(data)
    return record


def registration_row(record, file_number='', *, outcome=filed.FOUND,
                     name='Davis Chemical Services, L.L.C.', state='TX'):
    rows = []

    def add(check, claim, evidence_source, evidence, result, source_url='', reason='', lookup_url=''):
        rows.append(dict(check=check, claim=claim, evidence_source=evidence_source, evidence=evidence,
                         result=result, reason=reason, lookup_url=lookup_url))

    with mock.patch.object(filed, 'company_record', return_value=(outcome, record)):
        add_document_registration_finding(add, {
            'legal_name': name, 'jurisdiction': state, 'state_file_number': file_number})
    assert len(rows) == 1, rows
    return rows[0]


class ComptrollerFieldsAreSosInformationTests(SimpleTestCase):

    def test_davis_fields_are_attributed_to_the_comptroller_as_sos_registration_information(self):
        row = registration_row(DAVIS_DETAIL)
        self.assertEqual(row['result'], R.PUBLIC_RECORD)
        self.assertEqual(row['evidence_source'],
                         'Texas Comptroller of Public Accounts (Texas SOS registration information)')
        self.assertIn('SOS registration date 2011-10-21', row['evidence'])
        self.assertIn('SOS registered agent COGENCY GLOBAL INC. It reports', row['evidence'])
        self.assertNotIn('..', row['evidence'])
        self.assertIn('DAVIS CHEMICAL SERVICES, L.L.C.', row['evidence'])
        self.assertIn('Record last updated 2026-11-14', row['evidence'])
        self.assertEqual(row['lookup_url'], TX_LOOKUP)

    def test_status_is_reported_without_claiming_it_is_the_sos_status(self):
        evidence = registration_row(DAVIS_DETAIL)['evidence']
        self.assertIn('reports the status as Active', evidence)
        self.assertIn('does not say whether its status is the SOS registration status', evidence)
        self.assertNotIn('SOS status', evidence)

    def test_fields_the_fixture_does_not_list_are_not_used(self):
        evidence = registration_row(detail(principalAddress='8560 BELLEVIEW DR STE 110, PLANO, TX, 75024',
                                           officers=[{'name': 'JIMMY L DAVIS', 'title': 'GOVERNING'}]))['evidence']
        self.assertNotIn('BELLEVIEW', evidence)
        self.assertNotIn('JIMMY', evidence)

    def test_the_comptroller_is_not_made_a_registrar(self):
        """Profile reports and every other caller still refuse it as a state register."""
        self.assertFalse(filed.is_state_registration_source(COMPTROLLER))
        self.assertNotIn(COMPTROLLER, filed_authority.accepted_sources())
        self.assertFalse(filed.matches_state_registration(DAVIS_DETAIL, 'Davis Chemical Services, L.L.C.', 'TX'))


class TaxpayerIdOnlyResponseTests(SimpleTestCase):
    """The real Davis response: a taxpayer number in stateEntityId and no SOS file number field."""

    def test_correct_sos_number_is_not_claimed_as_a_match(self):
        row = registration_row(DAVIS_DETAIL, SOS_FILE_NUMBER)
        self.assertEqual(row['result'], R.PUBLIC_RECORD)
        self.assertIn(UNVERIFIED, row['evidence'])
        self.assertNotIn('matches', row['evidence'])
        self.assertIn(f'State file number supplied: {SOS_FILE_NUMBER}', row['claim'])

    def test_wrong_sos_number_is_not_claimed_as_a_mismatch(self):
        row = registration_row(DAVIS_DETAIL, '0801497129')
        self.assertEqual(row['result'], R.PUBLIC_RECORD)
        self.assertIn(UNVERIFIED, row['evidence'])
        self.assertNotIn('different state file number', row['evidence'])

    def test_correct_and_wrong_numbers_read_identically(self):
        """With no SOS field, the answer cannot depend on the number supplied."""
        right = registration_row(DAVIS_DETAIL, SOS_FILE_NUMBER)
        wrong = registration_row(DAVIS_DETAIL, '9999999999')
        self.assertEqual((right['evidence'], right['result']), (wrong['evidence'], wrong['result']))

    def test_the_taxpayer_number_is_named_and_never_compared(self):
        row = registration_row(DAVIS_DETAIL, TAXPAYER_NUMBER)
        self.assertEqual(row['result'], R.PUBLIC_RECORD)
        self.assertIn(UNVERIFIED, row['evidence'])
        self.assertIn(f'Comptroller taxpayer number it lists ({TAXPAYER_NUMBER}) is a different identifier',
                      row['evidence'])
        self.assertNotIn('supplied matches', row['evidence'])
        self.assertEqual(filed.state_file_number(DAVIS_DETAIL, 'TX'), '')


EXPLICIT_SOS_FIELD = dict(filed_authority.field_source('TX', COMPTROLLER),
                          sos_file_number_field='sosFileNumber')


class ExplicitSosFileNumberTests(SimpleTestCase):
    """
    If Filed ever publishes the SOS number as its own field, the fixture names
    it and only then is a match or mismatch stated.
    """

    def row(self, supplied, recorded=SOS_FILE_NUMBER):
        with mock.patch.object(filed_authority, 'field_source', return_value=EXPLICIT_SOS_FIELD):
            return registration_row(detail(sosFileNumber=recorded), supplied)

    def test_correct_sos_number_matches(self):
        row = self.row(SOS_FILE_NUMBER)
        self.assertEqual(row['result'], R.PUBLIC_RECORD)
        self.assertIn('state file number supplied matches', row['evidence'])

    def test_wrong_sos_number_is_a_confirmed_mismatch(self):
        row = self.row('0801497129')
        self.assertEqual(row['result'], R.DOESNT_MATCH)
        self.assertIn('lists a different state file number', row['evidence'])
        self.assertEqual(row['lookup_url'], TX_LOOKUP)

    def test_a_dropped_leading_zero_is_a_different_number(self):
        self.assertEqual(self.row('801497128')['result'], R.DOESNT_MATCH)
        self.assertEqual(self.row(' 0801497128 ')['result'], R.PUBLIC_RECORD)

    def test_a_numeric_record_value_keeps_its_text(self):
        self.assertTrue(filed.same_file_number('0801497128', '0801497128'))
        self.assertFalse(filed.same_file_number('0801497128', '801497128'))

    def test_the_registrar_itself_supplies_the_file_number(self):
        """A "Texas SOS" answer is the registrar: its stateEntityId IS the file number."""
        sos = detail(source='Texas SOS', stateEntityId=SOS_FILE_NUMBER)
        self.assertEqual(registration_row(sos, SOS_FILE_NUMBER)['result'], R.MATCHES)
        self.assertIn('supplied matches', registration_row(sos, SOS_FILE_NUMBER)['evidence'])
        self.assertEqual(registration_row(sos, '0801497129')['result'], R.DOESNT_MATCH)


class UnsupportedSourceTests(SimpleTestCase):

    def test_an_unlisted_source_is_named_and_nothing_is_used(self):
        row = registration_row(detail(source='IRS Exempt Organizations Business Master File'), SOS_FILE_NUMBER)
        self.assertEqual(row['result'], R.COULDNT_CHECK)
        self.assertIn('IRS Exempt Organizations Business Master File, which Zelda does not accept as '
                      'evidence of Texas state registration', row['evidence'])
        self.assertNotIn('2011-10-21', row['evidence'])
        self.assertNotIn('COGENCY', row['evidence'])
        self.assertEqual(row['lookup_url'], TX_LOOKUP)

    def test_the_comptroller_is_unsupported_outside_texas(self):
        florida = detail(state='FL')
        row = registration_row(florida, state='FL')
        self.assertEqual(row['result'], R.COULDNT_CHECK)
        self.assertIn('does not accept as evidence of Florida state registration', row['evidence'])
        self.assertEqual(row['lookup_url'], 'https://search.sunbiz.org/Inquiry/CorporationSearch/ByName')

    def test_unsupported_missing_number_and_mismatch_read_differently(self):
        unsupported = registration_row(detail(source='Some other file'), SOS_FILE_NUMBER)['evidence']
        missing = registration_row(DAVIS_DETAIL, SOS_FILE_NUMBER)['evidence']
        with mock.patch.object(filed_authority, 'field_source', return_value=EXPLICIT_SOS_FIELD):
            mismatch = registration_row(detail(sosFileNumber=SOS_FILE_NUMBER), '0801497129')['evidence']
        self.assertEqual(len({unsupported, missing, mismatch}), 3)

    def test_every_unverified_outcome_carries_the_lookup_link(self):
        # A completed search of the Texas register that matched nothing is "not found";
        # an ambiguous name or an outage is "couldn't check". Both carry the lookup.
        expected = {filed.NO_RECORD: R.NOT_FOUND, filed.UNRESOLVED: R.NOT_FOUND,
                    filed.AMBIGUOUS: R.COULDNT_CHECK, filed.UNAVAILABLE: R.COULDNT_CHECK}
        for outcome, result in expected.items():
            with self.subTest(outcome=outcome):
                row = registration_row(None, SOS_FILE_NUMBER, outcome=outcome)
                self.assertEqual(row['result'], result)
                self.assertEqual(row['lookup_url'], TX_LOOKUP)


class DavisReportTests(TestCase):
    """The whole document report: the SEC miss stays a separate row from the Texas finding."""

    def setUp(self):
        cache.clear()
        user = get_user_model().objects.create_user('davis_registry_owner', password='x')
        from .vector_models import DocumentSource
        self.document = DocumentSource.objects.create(
            uploaded_by=user, filename='Davis_Chemical_Services_identity.txt',
            source_entity='Davis Chemical Services, L.L.C.', document_type='research_report',
            is_external_subject=True, external_cik='')

    def test_sec_not_found_and_texas_record_are_separate_rows(self):
        from .entity_verification import build_document_identity_report
        from .sec_company_identity import NOT_FOUND, CompanyIdentity
        candidate = {k: DAVIS_DETAIL['data'][k] for k in ('id', 'name', 'state')}
        with mock.patch('zelda_api.sec_company_identity.resolve_company_identity',
                        return_value=CompanyIdentity(status=NOT_FOUND)), \
                mock.patch.object(filed, '_key', return_value='fixture'), \
                mock.patch.object(filed, '_search', return_value={'data': [candidate]}), \
                mock.patch.object(filed, '_detail', return_value=DAVIS_DETAIL):
            report = build_document_identity_report(self.document, registration={
                'legal_name': 'Davis Chemical Services, L.L.C.', 'jurisdiction': 'TX',
                'state_file_number': SOS_FILE_NUMBER})
        rows = {row['check']: row for row in report.findings}
        self.assertEqual(report.status, R.COMPLETE)
        self.assertEqual(rows['sec_filer']['result'], R.NOT_FOUND)
        self.assertNotIn('lookup_url', rows['sec_filer'])
        registration = rows['business_registration']
        self.assertEqual(registration['result'], R.PUBLIC_RECORD)
        self.assertIn(UNVERIFIED, registration['evidence'])
        self.assertEqual(registration['lookup_url'], TX_LOOKUP)
        self.assertNotIn('SEC', registration['evidence'])
