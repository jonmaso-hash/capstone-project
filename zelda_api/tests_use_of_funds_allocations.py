"""
Use of funds stated as allocation percentages (IC Memo QA order a43309e4).

Pallet Ledger's "The Ask" slide (slide 11) says "Use of funds: 45% engineering,
35% sales and marketing, 20% working capital". The Funding figure binding saw
percentages with no money amount and declined the line, so it was never a
candidate and the paid memo reported "Use of funds: 0/4" and "Use of proceeds:
Not found". The line is now kept as a Funding statement citing its slide. Its
percentages are allocations: never a funding amount, a claim, or a figure of
any other category. Fernway's sparse deck names no allocation and still
reports none.

FERNWAY_CHUNKS is the stored chunk text of QA document 34, verbatim; Pallet
Ledger's is tests_slide_title_deck.CHUNKS (QA document 30).
"""
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase

from .intelligence_pipeline import ZeldaIntelligencePipelineV2
from .tests_slide_title_deck import CHUNKS as PALLET_CHUNKS

FERNWAY_CHUNKS = (
    (0, 1, 'Fernway Soil Sensors — Seed Deck', 'Fernway Soil Sensors — Seed Deck\nLow-cost wireless soil-moisture sensors for vineyards\nBased in Paso Robles, California. Founded 2025\nFictional company created for software QA testing\nFictional company created for software QA. Not a real offering. Slide 1', 38),
    (1, 2, 'Problem', 'Problem\nGrowers overwater because they cannot see moisture at root depth across every\nblock\nWater costs and drought restrictions are rising\nFictional company created for software QA. Not a real offering. Slide 2', 33),
    (2, 3, 'Solution', 'Solution\nSolar-powered sensor stakes that report soil moisture every 15 minutes to a phone\napp\nTarget hardware cost under $40 per sensor\nFictional company created for software QA. Not a real offering. Slide 3', 34),
    (3, 4, 'Traction', 'Traction\nPilots with three vineyards in San Luis Obispo County\nStrong interest from growers and vineyard managers\nWaitlist growing every month\nFictional company created for software QA. Not a real offering. Slide 4', 33),
    (4, 5, 'Market', 'Market\nAgtech is a multi-billion-dollar market\nVineyards are our beachhead\nFictional company created for software QA. Not a real offering. Slide 5', 22),
    (5, 6, 'Team', 'Team\nPriya Nandakumar, Founder & CEO — agricultural engineer\nSupported by experienced advisors\nFictional company created for software QA. Not a real offering. Slide 6', 25),
    (6, 7, 'Financials', 'Financials\nFinancial projections available on request\nFictional company created for software QA. Not a real offering. Slide 7', 18),
    (7, 8, 'The Ask', 'The Ask\nWe are raising a seed round to scale manufacturing and sales\nFictional company created for software QA. Not a real offering. Slide 8', 25),
)

USE_OF_FUNDS = 'Use of funds: 45% engineering, 35% sales and marketing, 20% working capital'


def analyze(owner, company, filename, chunks):
    from zelda_api import truth_delta_tasks
    from zelda_api.vector_models import DocumentChunk, DocumentSource
    user = get_user_model().objects.create_user(owner, password='x')
    doc = DocumentSource.objects.create(filename=filename, source_entity=company, uploaded_by=user,
                                        document_type='pitch_deck', status='analyzing')
    for index, page, title, text, tokens in chunks:
        DocumentChunk.objects.create(document=doc, chunk_index=index, page_number=page,
                                     section_title=title, raw_text=text, token_count=tokens)
    pipeline = ZeldaIntelligencePipelineV2()
    pipeline.used_chunks = set()
    pipeline._analyze_document(doc, '')
    with mock.patch.object(truth_delta_tasks.verify_document_truth_delta, 'delay'):
        truth_delta_tasks.extract_claims_from_insights(doc.id)
    return user, doc


def readiness(user, doc):
    from zelda_api.grounded_context import GroundedContext
    from zelda_api.memo_readiness import calculate
    from zelda_api.principal import ORIGIN_TASK, Principal
    context = GroundedContext.build(Principal.for_user(user, ORIGIN_TASK, 'test'), doc)
    return context, {line.label: line for line in calculate(context).lines}


class PalletLedgerUseOfFundsTests(TestCase):

    @classmethod
    def setUpTestData(cls):
        cls.user, cls.doc = analyze('pallet_uof', 'Pallet Ledger, Inc.', 'pallet_ledger.pdf', PALLET_CHUNKS)

    def test_the_allocation_is_a_funding_statement_citing_slide_11(self):
        found = [i for i in self.doc.insights.all() if i.insight_text == USE_OF_FUNDS]
        self.assertEqual([i.category for i in found], ['Funding'])
        self.assertEqual(found[0].source_attribution, 'Extracted from: The Ask')
        self.assertEqual(list(found[0].source_chunks.values_list('page_number', flat=True)), [11])

    def test_the_raise_and_the_pre_seed_are_still_the_funding_figures(self):
        funding = {i.insight_text for i in self.doc.insights.filter(category='Funding')}
        self.assertEqual(funding, {USE_OF_FUNDS, 'Raising $4.0 million seed round on a SAFE',
                                   '$750,000 pre-seed from angel investors, closed June 2024'})

    def test_the_readiness_rubric_credits_the_use_of_funds_with_its_ref(self):
        context, lines = readiness(self.user, self.doc)
        ref = next(item.ref for item in context.items if item.statement == USE_OF_FUNDS)
        self.assertTrue(lines['Use of funds'].met)
        self.assertEqual(lines['Use of funds'].refs, (ref,))

    def test_allocation_percentages_are_never_a_claim(self):
        from zelda_api.truth_delta_models import ClaimedDatapoint
        claims = list(ClaimedDatapoint.objects.filter(document=self.doc).values_list('category', 'claimed_value'))
        self.assertTrue(claims)
        for category, value in claims:
            self.assertNotRegex(value, r'\b(?:45|35|20)%', (category, value))
        self.assertNotIn('funding_raised', [c for c, v in claims if 'Use of funds' in v])

    def test_no_other_category_takes_an_allocation_percentage(self):
        for insight in self.doc.insights.exclude(insight_text=USE_OF_FUNDS):
            self.assertNotRegex(insight.insight_text, r'\b(?:45|35|20)% (?:engineering|sales|working)',
                                (insight.category, insight.insight_text))

    def test_revenue_margin_and_headcount_are_unchanged(self):
        texts = {(i.category, i.insight_text) for i in self.doc.insights.all()}
        # Each revenue line keeps its label (tests_memo_figure_labels.py).
        for expected in (('Revenue', 'Annual recurring revenue (ARR): $840,000 as of September 30, 2026'),
                         ('Revenue', '2025 revenue: $310,000'),
                         ('Revenue', 'January–September 2026 revenue: $560,000'),
                         ('Team', '9 full-time employees as of September 2026')):
            self.assertIn(expected, texts)


class FernwayMissingAllocationTests(TestCase):

    @classmethod
    def setUpTestData(cls):
        cls.user, cls.doc = analyze('fernway_uof', 'Fernway Soil Sensors', 'fernway_sparse.pdf', FERNWAY_CHUNKS)

    def test_the_missing_allocation_is_still_reported(self):
        _, lines = readiness(self.user, self.doc)
        self.assertFalse(lines['Use of funds'].met)
        self.assertEqual(lines['Use of funds'].missing, 'No use of funds was found in the deck.')

    def test_no_figure_is_invented(self):
        from zelda_api.truth_delta_models import ClaimedDatapoint
        self.assertFalse(ClaimedDatapoint.objects.filter(document=self.doc).exists())
        self.assertFalse(any(ch.isdigit() for i in self.doc.insights.filter(category='Funding')
                             for ch in i.insight_text))


class AllocationSentenceTests(SimpleTestCase):
    """Only a line labelled as a use of funds or proceeds is one, and it starts at its label."""

    def funding(self, text):
        pipeline = ZeldaIntelligencePipelineV2()
        collected = []
        pipeline._smart_extract('Funding', text, pipeline.ANALYSIS_CATEGORIES['Funding'], collect=collected)
        return [value for value, _, provenance in collected if provenance.get('rule') == 'use_of_funds']

    def test_a_margin_or_ownership_percentage_is_not_a_use_of_funds(self):
        for line in ('Gross margin: 71% for January-September 2026 funds operations',
                     'Founders hold 60% of the company after this funding round'):
            self.assertEqual(self.funding(line), [], line)

    def test_a_use_of_proceeds_line_starts_at_its_label(self):
        self.assertEqual(self.funding('Seed ask. Use of proceeds: 60% hiring, 40% inventory'),
                         ['Use of proceeds: 60% hiring, 40% inventory'])

    def test_a_deck_with_only_a_use_of_funds_keeps_it(self):
        pipeline = ZeldaIntelligencePipelineV2()
        candidate = (USE_OF_FUNDS, 70.0, None, {'rule': 'use_of_funds'})
        self.assertEqual(pipeline._select_insights('Funding', [candidate], None), [candidate])
        self.assertEqual(pipeline._select_insights('Revenue', [candidate], None), [])
