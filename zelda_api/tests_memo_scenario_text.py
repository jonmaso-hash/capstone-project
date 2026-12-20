"""
Upside / Base / Downside sections stored as raw JSON (IC Memo QA order 7482f0b1).

The memo prompt asks for each scenario as three lines (Disclosed / Missing / A
reviewer could ask). For the Fernway deck the model answered with an object;
memo_text serialised it, so the paid report, its PDF, the IC memo page and the
memo API all showed '{"disclosed": "...", ...}'. A scenario object -- native or
as stored JSON text -- now reads as the same three lines; plain text is
unchanged, and an object that is not a scenario is still shown whole.

STORED_UPSIDE is document 34's upside_scenario as saved, verbatim.
"""
import json

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase

from .memo_lists import memo_text, scenario_lines

STORED_UPSIDE = '{"disclosed": "The company states pilots with three vineyards in San Luis Obispo County [S3] and a founder with agricultural engineering credentials [S1]. The stated problem — growers overwattering due to inability to see root-depth moisture [S2] — is specific and grower-facing.", "missing": "Evidence that the sensor functions as described, that pilots are producing measurable results, that at least one grower intends to convert to a paid customer, and what milestones the seed round [S4] is intended to reach.", "a_reviewer_could_ask": "What quantitative outcomes have the three vineyard pilots produced, and has any pilot site indicated intent to purchase at a stated price point?"}'

PLAIN = ('Disclosed: The company states revenue of $840,000 [S2].\n'
         'Missing: The period the figure covers.\n'
         'A reviewer could ask: What period does $840,000 cover?')


class ScenarioTextTests(SimpleTestCase):

    def test_the_stored_json_reads_as_three_labelled_lines(self):
        lines = memo_text(STORED_UPSIDE).split('\n')
        self.assertEqual([line.split(':')[0] for line in lines], ['Disclosed', 'Missing', 'A reviewer could ask'])
        self.assertTrue(lines[0].startswith('Disclosed: The company states pilots with three vineyards'))
        self.assertTrue(lines[2].endswith('at a stated price point?'))
        self.assertNotIn('{', memo_text(STORED_UPSIDE))
        self.assertNotIn('"disclosed"', memo_text(STORED_UPSIDE))

    def test_a_native_scenario_object_from_the_model_reads_the_same(self):
        self.assertEqual(memo_text(json.loads(STORED_UPSIDE)), memo_text(STORED_UPSIDE))

    def test_a_plain_text_scenario_is_unchanged(self):
        self.assertEqual(memo_text(PLAIN), PLAIN)

    def test_label_spellings_and_order(self):
        value = {'A reviewer could ask': 'Q?', 'Missing': 'M.', 'Disclosed': 'D [S1].'}
        self.assertEqual(memo_text(value), 'Disclosed: D [S1].\nMissing: M.\nA reviewer could ask: Q?')

    def test_a_list_valued_part_is_joined_not_dumped(self):
        self.assertEqual(scenario_lines({'disclosed': ['A [S1]', 'B [S2]'], 'missing': 'C'}),
                         'Disclosed: A [S1]; B [S2]\nMissing: C')

    def test_an_object_that_is_not_a_scenario_is_shown_whole(self):
        for value in ({'disclosed': 'x', 'verdict': 'buy'}, {'disclosed': 3}, {}, '{"thesis": "x"}', '{not json}'):
            self.assertIsNone(scenario_lines(value), value)
        self.assertEqual(memo_text({'thesis': 'x'}), '{"thesis": "x"}')
        self.assertEqual(memo_text('{not json}'), '{not json}')


class StoredScenarioRenderingTests(TestCase):
    """A memo saved before the fix renders readably on every surface that reads it."""

    @classmethod
    def setUpTestData(cls):
        from zelda_api.vector_models import DocumentSource, IntelligenceMemo
        user = get_user_model().objects.create_user('fernway_owner', password='x')
        cls.doc = DocumentSource.objects.create(
            filename='fernway_sparse.pdf', source_entity='Fernway Soil Sensors', uploaded_by=user,
            document_type='pitch_deck', status='analyzed')
        cls.memo = IntelligenceMemo.objects.create(
            document=cls.doc, executive_summary='Summary.', upside_scenario=STORED_UPSIDE,
            base_scenario=PLAIN, downside_scenario=STORED_UPSIDE)

    def test_the_paid_report_sections(self):
        from billing.fulfillment import deck_memo_sections
        from zelda_api.ic_memo import MEMO_SECTIONS
        sections = {s['title']: s['text'] for s in deck_memo_sections(self.memo, {f for f, _ in MEMO_SECTIONS})}
        for title in ('Upside Scenario', 'Downside Scenario'):
            self.assertTrue(sections[title].startswith('Disclosed: '), sections[title])
            self.assertNotIn('"disclosed"', sections[title])
        self.assertEqual(sections['Base Scenario'], PLAIN)
