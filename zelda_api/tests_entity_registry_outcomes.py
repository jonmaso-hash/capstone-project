"""
A purchased Entity report's registry row is exactly one of three things, and says which:

  * an official match -- the register Zelda accepts for that state names the
    business exactly (and, when one was supplied, lists the same file number);
  * a completed search with no match -- that register was searched and nothing
    matched the legal name exactly, which is never evidence of non-registration;
  * a registry the app couldn't check -- no accepted source carries that
    state's register, the name matched several records, or the source was down.

Plus the presentation rules that go with them: every outcome keeps the
official lookup, sources render as links, and labels name the outcome.
"""
from django.template.defaultfilters import urlize
from django.test import SimpleTestCase

from . import filed
from .entity_verification import REASON_LABELS, display_rows
from .entity_verification_models import EntityVerificationReport as R
from .tests_texas_registry import registration_row

FL_RECORD = {
    'data': {'name': 'PUBLIX SUPER MARKETS, INC.', 'state': 'FL', 'stateEntityId': '112252',
             'status': 'Active', 'type': 'Corporation', 'formedDate': '1921-12-27'},
    'meta': {'source': 'Florida Division of Corporations (Sunbiz)', 'lastUpdated': '2026-04-22T00:00:00+00:00'},
}
SUNBIZ_LOOKUP = 'https://search.sunbiz.org/Inquiry/CorporationSearch/ByName'


def fl_row(file_number='', outcome=filed.FOUND, record=FL_RECORD):
    return registration_row(record, file_number, outcome=outcome, name='Publix Super Markets, Inc.', state='FL')


class ThreeOutcomeTests(SimpleTestCase):

    def test_an_official_match_says_so(self):
        row = fl_row('112252')
        self.assertEqual(row['result'], R.MATCHES)
        self.assertEqual(REASON_LABELS[row['reason']], 'Matches the official registry record')
        self.assertTrue(row['evidence'].startswith('Official registry record found.'))
        self.assertIn('The state file number supplied matches the registry record.', row['evidence'])
        self.assertEqual(row['lookup_url'], SUNBIZ_LOOKUP)

    def test_a_wrong_file_number_is_not_a_match(self):
        row = fl_row('112253')
        self.assertEqual(row['result'], R.DOESNT_MATCH)
        self.assertNotIn(row['reason'], REASON_LABELS)
        self.assertEqual(row['lookup_url'], SUNBIZ_LOOKUP)

    def test_a_completed_search_with_no_match_is_not_found_not_unregistered(self):
        row = fl_row(outcome=filed.NO_RECORD, record=None)
        self.assertEqual(row['result'], R.NOT_FOUND)
        self.assertEqual(REASON_LABELS[row['reason']], 'Not found (search completed)')
        self.assertTrue(row['evidence'].startswith('Search completed:'))
        self.assertIn('not evidence that the business is unregistered', row['evidence'])
        self.assertEqual(row['evidence_source'], 'Florida Division of Corporations (Sunbiz) (registry search)')
        self.assertEqual(row['lookup_url'], SUNBIZ_LOOKUP)

    def test_a_miss_in_a_partly_carried_register_is_weak_evidence(self):
        row = registration_row(None, outcome=filed.NO_RECORD, name='Harbor Brand', state='DE')
        self.assertEqual(row['result'], R.NOT_FOUND)
        self.assertIn('only partly carried', row['evidence'])

    def test_a_register_the_source_does_not_carry_could_not_be_checked(self):
        """Washington answers with IRS data: a miss there is no search of the register at all."""
        row = registration_row(None, outcome=filed.NO_RECORD, name='Harbor Brand', state='WA')
        self.assertEqual(row['result'], R.COULDNT_CHECK)
        self.assertEqual(REASON_LABELS[row['reason']], "Couldn't check (registry not covered)")
        self.assertIn('does not carry the Washington register', row['evidence'])
        self.assertTrue(row['lookup_url'])

    def test_a_substituted_source_could_not_be_checked(self):
        record = {'data': {'name': 'HARBOR BRAND', 'state': 'WA'},
                  'meta': {'source': 'IRS Exempt Organizations Business Master File'}}
        row = registration_row(record, name='Harbor Brand', state='WA')
        self.assertEqual(row['result'], R.COULDNT_CHECK)
        self.assertEqual(row['reason'], 'no_registry_coverage')

    def test_an_outage_and_an_ambiguous_name_could_not_be_checked(self):
        for outcome in (filed.UNAVAILABLE, filed.AMBIGUOUS):
            with self.subTest(outcome=outcome):
                row = fl_row(outcome=outcome, record=None)
                self.assertEqual(row['result'], R.COULDNT_CHECK)
                self.assertNotEqual(row['reason'], 'registry_no_match')

    def test_the_three_outcomes_read_differently(self):
        rows = [fl_row('112252'), fl_row(outcome=filed.NO_RECORD, record=None),
                registration_row(None, outcome=filed.NO_RECORD, name='Harbor Brand', state='WA')]
        report = R(findings=rows)
        labels = [row['result_label'] for row in display_rows(report, evidence_subject=True)]
        self.assertEqual(labels, ['Matches the official registry record', 'Not found (search completed)',
                                  "Couldn't check (registry not covered)"])


class PresentationTests(SimpleTestCase):

    def test_the_report_names_the_source_and_links_its_address(self):
        from billing.fulfillment import _entity_source
        row = {'evidence_source': 'SEC 10-K',
               'source_url': 'https://www.sec.gov/Archives/edgar/data/81061/000008106126000038/0000081061-26-000038-index.htm'}
        text = _entity_source(row)
        self.assertTrue(text.startswith('SEC 10-K \u2014 https://www.sec.gov/'))
        self.assertIn('<a href="https://www.sec.gov/Archives/edgar/data/81061/', urlize(text))

    def test_a_source_without_an_address_is_named(self):
        from billing.fulfillment import _entity_source
        self.assertEqual(_entity_source({'evidence_source': 'Business registration record'}), 'Business registration record')

    def test_rows_saved_before_reasons_existed_keep_their_labels(self):
        report = R(findings=[{'check': 'sec_filer', 'result': R.NOT_FOUND, 'claim': 'c', 'evidence': 'e'}])
        self.assertEqual(display_rows(report)[0]['result_label'], 'Not found')

    def test_a_no_form_d_row_saved_before_labels_reads_as_a_search_result(self):
        legacy = {'check': 'sec_capital_raised', 'result': R.NOT_APPLICABLE, 'claim': 'c', 'evidence_source': 'SEC Form D',
                  'evidence': "No Form D was found in this company's recent SEC filings, so there is no offering to compare."}
        row = display_rows(R(findings=[legacy]), evidence_subject=True)[0]
        self.assertEqual(row['evidence_source'], 'SEC EDGAR filing search')
        self.assertEqual(row['result_label'], 'Search completed: no Form D found')
        other = dict(legacy, check='sec_filer', evidence='No SEC filer with this name was found on EDGAR.')
        self.assertEqual(display_rows(R(findings=[other]))[0]['evidence_source'], 'SEC Form D')

    def test_the_official_lookup_is_rendered_as_a_link(self):
        self.assertIn(f'<a href="{SUNBIZ_LOOKUP}"', urlize(f'Official lookup: {SUNBIZ_LOOKUP}'))


class RegistrationColumnRolloutTests(SimpleTestCase):
    """Code from before entity_registration (mid-rollout, or after a service rollback) inserts orders without it."""

    def test_the_column_has_a_database_default(self):
        from billing.models import ZeldaOrder
        from django.db.models import NOT_PROVIDED
        field = ZeldaOrder._meta.get_field('entity_registration')
        self.assertIsNot(field.db_default, NOT_PROVIDED)
        self.assertEqual(field.db_default, {})

    def test_the_migration_sets_the_same_database_default(self):
        from importlib import import_module
        migration = import_module('billing.migrations.0010_zeldaorder_entity_registration').Migration
        (op,) = migration.operations
        self.assertEqual(op.field.db_default, {})
