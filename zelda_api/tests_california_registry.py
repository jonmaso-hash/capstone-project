"""
California registration under the provider's bulk-release label: Marzola Construction Co. as the regression case.

Measured 2026-12-10: Filed answers a California query from "California SOS BE
Master Unload (bulk, Oct 2026) + weekly delta", not the "California SOS" label
the 2026-10-02 sweep recorded. Every California checkout fell through to
"Couldn't check ... does not accept as evidence" (QA order 77639357, Interlink
Foundry LLC). The search response types it `secretary_of_state`, and the
Secretary of State sells its business-entity bulk data with its own entity
numbers, so the label is the same registrar's. It is accepted as an exact,
measured alias -- membership, never a pattern -- and a later release label is
refused until measured.

MARZOLA_DETAIL is the real Filed detail response, officers trimmed. Its entity
number 0863264 agrees with a secondary registry listing; it was not confirmed in
BizFile, whose search is behind a CAPTCHA.
"""
import copy
from unittest import mock

from django.test import SimpleTestCase

from . import filed, filed_authority
from .entity_verification import add_document_registration_finding
from .entity_verification_models import EntityVerificationReport as R

BULK = 'California SOS BE Master Unload (bulk, Oct 2026) + weekly delta'
CA_LOOKUP = 'https://bizfileonline.sos.ca.gov/search/business'
ENTITY_NUMBER = '0863264'

MARZOLA_DETAIL = {
    'data': {
        'id': 'c2c5f3c1-f778-441f-8aa1-6f51d7d97e1c',
        'name': 'MARZOLA CONSTRUCTION CO.',
        'state': 'CA',
        'stateEntityId': ENTITY_NUMBER,
        'type': 'Stock Corporation - CA - General',
        'status': 'Active',
        'formedDate': '1978-04-03',
        'registeredAgent': {'name': 'MARCO MARZOLA',
                            'address': '5162 MOUNTAIN VIEW AVENUE, YORBA LINDA, CA, 92886'},
        'principalAddress': '17025 INDUSTRY PLACE, LA MIRADA, CA, 90638',
        'recordClass': 'registry_entity',
    },
    'meta': {'source': BULK, 'lastUpdated': '2026-10-20T12:14:43.074396+00:00'},
}


def detail(source=BULK, **data):
    record = copy.deepcopy(MARZOLA_DETAIL)
    record['meta']['source'] = source
    record['data'].update(data)
    return record


def registration_row(record, file_number='', *, name='Marzola Construction Co.', state='CA'):
    rows = []

    def add(check, claim, evidence_source, evidence, result, source_url='', reason='', lookup_url=''):
        rows.append(dict(evidence_source=evidence_source, evidence=evidence, result=result,
                         lookup_url=lookup_url))

    with mock.patch.object(filed, 'company_record', return_value=(filed.FOUND, record)):
        add_document_registration_finding(add, {
            'legal_name': name, 'jurisdiction': state, 'state_file_number': file_number})
    assert len(rows) == 1, rows
    return rows[0]


class BulkLabelIsTheCaliforniaRegistrarTests(SimpleTestCase):

    def test_the_bulk_label_is_californias_registrar_and_no_other_states(self):
        self.assertTrue(filed_authority.is_authority_for('CA', BULK))
        self.assertTrue(filed_authority.is_authority_for('CA', 'California SOS'))
        self.assertFalse(filed_authority.is_authority_for('TX', BULK))
        self.assertFalse(filed_authority.is_authority_for('DE', BULK))

    def test_the_next_release_label_is_refused_until_measured(self):
        later = BULK.replace('Oct 2026', 'Nov 2026')
        self.assertFalse(filed_authority.is_authority_for('CA', later))
        row = registration_row(detail(source=later), ENTITY_NUMBER)
        self.assertEqual(row['result'], R.COULDNT_CHECK)
        self.assertIn('does not accept as evidence of California state registration', row['evidence'])
        self.assertEqual(row['lookup_url'], CA_LOOKUP)

    def test_the_entity_number_is_text_with_its_leading_zero(self):
        self.assertEqual(filed.state_file_number(MARZOLA_DETAIL, 'CA'), ENTITY_NUMBER)


class MarzolaRegistrationTests(SimpleTestCase):

    def test_the_supplied_entity_number_matches(self):
        row = registration_row(MARZOLA_DETAIL, ENTITY_NUMBER)
        self.assertEqual(row['result'], R.PUBLIC_RECORD)
        self.assertEqual(row['evidence_source'], BULK)
        self.assertIn('MARZOLA CONSTRUCTION CO.', row['evidence'])
        self.assertIn('Record last updated 2026-10-20', row['evidence'])
        self.assertIn('The state file number supplied matches the registry record.', row['evidence'])
        self.assertEqual(row['lookup_url'], CA_LOOKUP)

    def test_a_different_entity_number_is_a_mismatch(self):
        row = registration_row(MARZOLA_DETAIL, '0863265')
        self.assertEqual(row['result'], R.DOESNT_MATCH)
        self.assertIn('lists a different state file number', row['evidence'])
        self.assertEqual(row['lookup_url'], CA_LOOKUP)

    def test_a_dropped_leading_zero_is_not_the_same_number(self):
        self.assertEqual(registration_row(MARZOLA_DETAIL, '863264')['result'], R.DOESNT_MATCH)

    def test_no_number_supplied_still_reports_the_record(self):
        row = registration_row(MARZOLA_DETAIL)
        self.assertEqual(row['result'], R.PUBLIC_RECORD)
        self.assertNotIn('file number', row['evidence'])

    def test_another_entitys_record_is_not_attributed(self):
        row = registration_row(detail(name='MARZOLA CONSTRUCTION INC.'), ENTITY_NUMBER)
        self.assertEqual(row['result'], R.COULDNT_CHECK)
        self.assertIn('did not match the legal name and jurisdiction exactly', row['evidence'])
