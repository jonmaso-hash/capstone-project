"""
A deck exported one slide per page: unnumbered slide titles (IC Memo QA order 92c51177).

The fictional Pallet Ledger deck puts each slide on its own PDF page with its
title as the first line ("Problem", "Funding to Date", "The Ask"). The analyzer
only treated NUMBERED titles ("13. Founder") as headings, so a slide whose body
did not repeat its category keyword was never seen: the paid IC Memo said "No
problem statement was extracted" for a deck with a Problem slide, and scored
"Capital already raised 0/5" for a deck with a "Funding to Date" slide.

CHUNKS is the stored chunk text of QA document 30, verbatim.
"""
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase

from .deck_lines import deck_sentences
from .intelligence_pipeline import ZeldaIntelligencePipelineV2

CHUNKS = (
    (0, 1, 'Pallet Ledger, Inc. — Seed Round,', 'Pallet Ledger, Inc. — Seed Round,\nOctober 2026\nCamera-based pick verification for third-party logistics (3PL) warehouses\nHeadquarters: Columbus, Ohio. Incorporated in Delaware, March 2023\nFictional company created for software QA testing\nFictional company created for software QA. Not a real offering. Slide 1', 43),
    (1, 2, 'Problem', 'Problem\nMid-size 3PL warehouses lose an estimated 2.1% of shipped inventory value to\nmis-picks\nSource: Pallet Ledger survey of 40 warehouse operators, May 2026\nMis-picks cause chargebacks from retail customers averaging $180 per incident\nFictional company created for software QA. Not a real offering. Slide 2', 46),
    (2, 3, 'Solution', 'Solution\nSoftware that reads existing ceiling cameras and flags a wrong item before the\ncarton is sealed\nNo new hardware: installs on a site in under two weeks\nPatent pending\nFictional company created for software QA. Not a real offering. Slide 3', 42),
    (3, 4, 'Traction', 'Traction\nAnnual recurring revenue (ARR): $840,000 as of September 30, 2026\n11 paying customers across 23 warehouse sites\nLargest customer: 31% of ARR\nNet revenue retention: 118% (trailing 12 months)\n9 of 13 pilots converted to paid contracts\nFictional company created for software QA. Not a real offering. Slide 4', 50),
    (4, 5, 'Market', 'Market\nU.S. warehouse management software market: $4.1 billion\nServiceable market: roughly 6,500 mid-size 3PL sites in the U.S.\nWe believe we can reach 1,000 sites by 2030\nFictional company created for software QA. Not a real offering. Slide 5', 39),
    (5, 6, 'Business Model', 'Business Model\nAnnual subscription: $6,000 per warehouse site per year\nOne-time setup fee: $1,500 per site\nGross margin: 71% for January–September 2026\nFictional company created for software QA. Not a real offering. Slide 6', 34),
    (6, 7, 'Team', 'Team\nMaya Okafor, CEO — 8 years as operations director at a regional 3PL\nDaniel Reyes, CTO — 6 years building computer-vision systems\n9 full-time employees as of September 2026\nHiring: VP of Sales\nFictional company created for software QA. Not a real offering. Slide 7', 46),
    (7, 8, 'Financials', 'Financials\n2025 revenue: $310,000\nJanuary–September 2026 revenue: $560,000\n2025 net loss: $1.2 million\nMonthly operating expenses are expected to rise after this round\nFictional company created for software QA. Not a real offering. Slide 8', 35),
    (8, 9, 'Competition', 'Competition\nIncumbent warehouse management system vendors with add-on modules\nTwo venture-backed startups focused on large distribution centers\nOur edge: works with cameras warehouses already own\nFictional company created for software QA. Not a real offering. Slide 9', 37),
    (9, 10, 'Funding to Date', 'Funding to Date\n$750,000 pre-seed from angel investors, closed June 2024\nFictional company created for software QA. Not a real offering. Slide 10', 23),
    (10, 11, 'The Ask', 'The Ask\nRaising $4.0 million seed round on a SAFE\nUse of funds: 45% engineering, 35% sales and marketing, 20% working capital\nGoal: reach $2.5 million ARR by end of 2027\nFictional company created for software QA. Not a real offering. Slide 11', 43),
)

PROBLEM = 'Mid-size 3PL warehouses lose an estimated 2.1% of shipped inventory value to mis-picks'
PRE_SEED = '$750,000 pre-seed from angel investors, closed June 2024'
RAISE = 'Raising $4.0 million seed round on a SAFE'


class OneSlidePerPageDeckTests(TestCase):

    @classmethod
    def setUpTestData(cls):
        from zelda_api import truth_delta_tasks
        from zelda_api.vector_models import DocumentChunk, DocumentSource
        cls.user = get_user_model().objects.create_user('pallet_owner', password='x')
        cls.doc = DocumentSource.objects.create(
            filename='pallet_ledger.pdf', source_entity='Pallet Ledger, Inc.',
            uploaded_by=cls.user, document_type='pitch_deck', status='analyzing')
        for index, page, title, text, tokens in CHUNKS:
            DocumentChunk.objects.create(document=cls.doc, chunk_index=index, page_number=page,
                                         section_title=title, raw_text=text, token_count=tokens)
        pipeline = ZeldaIntelligencePipelineV2()
        pipeline.used_chunks = set()
        pipeline._analyze_document(cls.doc, '')
        with mock.patch.object(truth_delta_tasks.verify_document_truth_delta, 'delay'):
            truth_delta_tasks.extract_claims_from_insights(cls.doc.id)

    def insight(self, category, text):
        found = [i for i in self.doc.insights.all() if i.category == category and i.insight_text == text]
        self.assertEqual(len(found), 1, [(i.category, i.insight_text) for i in self.doc.insights.all()])
        return found[0]

    def test_the_problem_slide_is_the_problem_statement(self):
        insight = self.insight('Problem', PROBLEM)
        self.assertEqual(insight.source_attribution, 'Extracted from: Problem')
        self.assertEqual(list(insight.source_chunks.values_list('page_number', flat=True)), [2])

    def test_the_funding_to_date_slide_is_capital_already_raised(self):
        insight = self.insight('Funding', PRE_SEED)
        self.assertEqual(insight.source_attribution, 'Extracted from: Funding to Date')

    def readiness(self):
        from zelda_api.grounded_context import GroundedContext
        from zelda_api.memo_readiness import calculate
        from zelda_api.principal import ORIGIN_TASK, Principal
        context = GroundedContext.build(Principal.for_user(self.user, ORIGIN_TASK, 'test'), self.doc)
        return {line.label: line for line in calculate(context).lines}

    def test_the_readiness_rubric_credits_the_problem_slide(self):
        self.assertTrue(self.readiness()['Problem stated'].met)

    def test_the_current_raise_stays_the_current_raise(self):
        self.insight('Funding', RAISE)
        self.assertTrue(self.readiness()['Current raise amount'].met)

    def test_the_figures_found_before_are_unchanged(self):
        texts = {(i.category, i.insight_text) for i in self.doc.insights.all()}
        # Revenue lines keep their labels since tests_memo_figure_labels.py, and a market line the market it sizes
        # since fixture order 997863e9.
        for expected in (('Market', 'U.S. warehouse management software market: $4.1 billion'),
                         ('Revenue', 'Annual recurring revenue (ARR): $840,000 as of September 30, 2026'),
                         ('Revenue', '2025 revenue: $310,000'),
                         ('Revenue', 'January–September 2026 revenue: $560,000'),
                         ('Team', '9 full-time employees as of September 2026')):
            self.assertIn(expected, texts)

    def test_slide_5_keeps_the_serviceable_market_and_the_target_apart(self):
        # Fixture order 3648aabe: the memo said no serviceable market figure was found; slide 5 states one, and a
        # separate target. The estimate is a Market statement, the target a Target, and neither is a claim.
        serviceable = self.insight('Market', 'Serviceable market: roughly 6,500 mid-size 3PL sites in the U.S.')
        target = self.insight('Targets', 'We believe we can reach 1,000 sites by 2030')
        for insight in (serviceable, target):
            self.assertEqual(list(insight.source_chunks.values_list('page_number', flat=True)), [5])
        from zelda_api.truth_delta_models import ClaimedDatapoint
        claims = list(ClaimedDatapoint.objects.filter(document=self.doc).values_list('category', 'claimed_value_numeric'))
        market = [value for category, value in claims if category == 'market_size']
        self.assertEqual(len(market), 1, claims)
        self.assertAlmostEqual(market[0], 4.1e9, delta=1)
        self.assertFalse([c for c in claims if c[1] in (6500.0, 1000.0)])

    def test_the_problem_is_no_longer_reported_as_a_gap(self):
        from zelda_api.grounded_context import _gaps
        gaps = _gaps(self.doc, list(self.doc.insights.all()))
        self.assertNotIn('No problem statement was extracted from the document.', gaps)


class SlideTitleRuleTests(SimpleTestCase):

    def test_an_unnumbered_first_line_titles_its_slide(self):
        self.assertEqual(deck_sentences('Problem\nGrowers overwater every block'),
                         [('Problem: Growers overwater every block', 'Problem')])

    def test_the_title_is_the_citation_for_the_whole_slide(self):
        sentences = deck_sentences('The Ask\nRaising a seed round\nUse of funds: hiring')
        self.assertEqual([h for _, h in sentences], ['The Ask', 'The Ask'])
        self.assertEqual(sentences[1][0], 'Use of funds: hiring')

    def test_a_chunk_with_numbered_headings_is_read_as_before(self):
        sentences = deck_sentences('Interlink Foundry\nThe Intelligence Layer\n1. Cover\nRaising $100,000')
        self.assertEqual(sentences[:2], [('Interlink Foundry', None), ('The Intelligence Layer', None)])
        self.assertEqual(sentences[2], ('Cover: Raising $100,000', '1. Cover'))

    def test_only_the_first_line_can_be_a_title(self):
        sentences = deck_sentences('Traction\nWaitlist growing every month\nPatent pending\nShips in June')
        self.assertIn(('Patent pending', 'Traction'), sentences)

    def test_a_line_with_a_figure_or_sentence_punctuation_is_not_a_title(self):
        for text in ('500M\nmessages/month', 'Pallet Ledger, Inc. — Seed Round,\nOctober 2026',
                     'We closed a pilot.\nRevenue follows'):
            self.assertTrue(all(h is None for _, h in deck_sentences(text)), text)

    def test_a_long_first_line_is_not_a_title(self):
        sentences = deck_sentences('Our Vision For The Future Of Farming\nSensors everywhere')
        self.assertTrue(all(h is None for _, h in sentences))

    def test_a_title_with_no_body_stays_a_line_under_itself(self):
        self.assertEqual(deck_sentences('Financials'), [('Financials', 'Financials')])
