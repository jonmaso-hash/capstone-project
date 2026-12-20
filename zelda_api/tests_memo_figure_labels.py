"""
Figures keep what the deck calls them (IC Memo QA order 18d3ff55).

Pallet Ledger's paid memo got three figures wrong, each from extraction:

* Slide 4, "Annual recurring revenue (ARR): $840,000 as of September 30, 2026",
  was cut at the figure to "$840,000 as of ...", and the memo called it
  cumulative revenue. The label is now kept.
* Slide 2, "Mis-picks cause chargebacks from retail customers averaging $180
  per incident", gave 180 to the label "customers": the memo's customer count
  and "per-incident savings". It is now a Problem statement (the chargeback
  cost), and money is never a count. Slide 4's "11 paying customers across 23
  warehouse sites" -- a distance tie the binding used to decline -- is the
  customer count.
* Business model scored 4/4 from revenue FIGURES while the memo said the
  revenue model was not described. Slide 6's "Annual subscription: $6,000 per
  warehouse site per year" is now the cited business-model statement, the
  rubric credits only a statement saying how the company charges, and a price
  is never a revenue figure or claim.

Fernway's sparse deck discloses none of these and still reports each missing.
"""
from collections import namedtuple

from django.test import SimpleTestCase, TestCase

from .financial_metrics import claim_is_admissible, unit_price
from .intelligence_pipeline import MEMO_SECTION_INSTRUCTIONS, ZeldaIntelligencePipelineV2
from .tests_slide_title_deck import CHUNKS as PALLET_CHUNKS
from .tests_use_of_funds_allocations import FERNWAY_CHUNKS, USE_OF_FUNDS, analyze, readiness

ARR = 'Annual recurring revenue (ARR): $840,000 as of September 30, 2026'
CHARGEBACK = 'Mis-picks cause chargebacks from retail customers averaging $180 per incident'
CUSTOMERS = '11 paying customers across 23 warehouse sites'
PRICING = 'Annual subscription: $6,000 per warehouse site per year'


def cited(doc, text):
    insight = doc.insights.get(insight_text=text)
    return insight.category, insight.source_attribution, list(
        insight.source_chunks.values_list('page_number', flat=True))


class PalletLedgerFigureLabelTests(TestCase):

    @classmethod
    def setUpTestData(cls):
        cls.user, cls.doc = analyze('pallet_labels', 'Pallet Ledger, Inc.', 'pallet_ledger.pdf', PALLET_CHUNKS)
        cls.context, cls.lines = readiness(cls.user, cls.doc)

    def ref(self, text):
        return next(item.ref for item in self.context.items if item.kind == 'statement' and item.statement == text)

    def claims(self):
        from zelda_api.truth_delta_models import ClaimedDatapoint
        return list(ClaimedDatapoint.objects.filter(document=self.doc))

    # 1. ARR
    def test_the_arr_keeps_its_label_and_slide(self):
        self.assertEqual(cited(self.doc, ARR), ('Revenue', 'Extracted from: Traction', [4]))

    def test_no_revenue_statement_drops_its_label(self):
        revenue = set(self.doc.insights.filter(category='Revenue').values_list('insight_text', flat=True))
        # Slide 6's fee and margin are statements too (tests_memo_deck_grounding.py).
        self.assertEqual(revenue, {ARR, '2025 revenue: $310,000', 'January–September 2026 revenue: $560,000',
                                   PRICING, 'One-time setup fee: $1,500 per site',
                                   'Gross margin: 71% for January–September 2026'})

    def test_the_arr_claim_reads_840000_and_says_arr(self):
        claim = next(c for c in self.claims() if c.claimed_value_numeric == 840000)
        self.assertEqual(claim.category, 'revenue')
        self.assertIn('(ARR)', claim.claimed_value)

    def test_the_memo_is_told_to_keep_each_figures_label(self):
        self.assertIn('ARR stays ARR', MEMO_SECTION_INSTRUCTIONS)
        self.assertIn('Never describe a figure as cumulative', MEMO_SECTION_INSTRUCTIONS)

    # 2. $180 per incident
    def test_the_180_is_the_problems_chargeback_cost(self):
        self.assertEqual(cited(self.doc, CHARGEBACK), ('Problem', 'Extracted from: Problem', [2]))

    def test_the_180_is_never_a_count_a_claim_or_a_traction_figure(self):
        for insight in self.doc.insights.exclude(category='Problem'):
            self.assertNotIn('180', insight.insight_text, (insight.category, insight.insight_text))
        self.assertNotIn(180, [c.claimed_value_numeric for c in self.claims()])

    def test_the_customer_count_is_slide_4s(self):
        traction = list(self.doc.insights.filter(category='Traction').values_list('insight_text', flat=True))
        # Slide 4's retention rate is a Traction statement too, never a count (tests_memo_harborline.py).
        self.assertEqual(traction, [CUSTOMERS, 'Net revenue retention: 118% (trailing 12 months)'])
        self.assertEqual(cited(self.doc, CUSTOMERS), ('Traction', 'Extracted from: Traction', [4]))
        customers = [c.claimed_value_numeric for c in self.claims() if c.category == 'customers']
        self.assertEqual(customers, [11])
        self.assertEqual(self.lines['Customer or usage count'].refs[-1:], (self.ref(CUSTOMERS),))
        self.assertNotIn(self.ref(CHARGEBACK), self.lines['Customer or usage count'].refs)

    # 3. Business model
    def test_the_price_is_the_business_model_statement_citing_slide_6(self):
        self.assertEqual(cited(self.doc, PRICING), ('Revenue', 'Extracted from: Business Model', [6]))

    def test_the_business_model_score_cites_only_the_pricing_line(self):
        line = self.lines['Business model stated']
        self.assertTrue(line.met)
        self.assertEqual(line.refs, (self.ref(PRICING),))

    def test_a_price_is_never_a_revenue_figure_or_claim(self):
        self.assertNotIn(self.ref(PRICING), self.lines['Revenue figure'].refs)
        self.assertIn(self.ref(ARR), self.lines['Revenue figure'].refs)
        self.assertNotIn(6000, [c.claimed_value_numeric for c in self.claims()])

    def test_the_use_of_funds_split_is_still_cited(self):
        self.assertEqual(cited(self.doc, USE_OF_FUNDS), ('Funding', 'Extracted from: The Ask', [11]))
        self.assertTrue(self.lines['Use of funds'].met)


class FernwayStillFlagsMissingFiguresTests(TestCase):

    @classmethod
    def setUpTestData(cls):
        cls.user, cls.doc = analyze('fernway_labels', 'Fernway Soil Sensors', 'fernway_sparse.pdf', FERNWAY_CHUNKS)
        _, cls.lines = readiness(cls.user, cls.doc)

    def test_nothing_the_deck_omits_is_credited(self):
        for label in ('Business model stated', 'Revenue figure', 'Customer or usage count', 'Use of funds',
                      'Current raise amount', 'Burn, cash or runway figure'):
            self.assertFalse(self.lines[label].met, label)
            self.assertTrue(self.lines[label].missing, label)

    def test_the_hardware_cost_target_is_not_a_problem_cost_or_a_price(self):
        # It is a Product statement in its own words (tests_memo_role_wording.py), never a cost or price.
        texts = list(self.doc.insights.exclude(category='Product').values_list('insight_text', flat=True))
        self.assertFalse([t for t in texts if '$40' in t], texts)

    def test_no_figure_is_invented(self):
        from zelda_api.truth_delta_models import ClaimedDatapoint
        self.assertFalse(ClaimedDatapoint.objects.filter(document=self.doc).exists())


Item = namedtuple('Item', 'kind category statement ref sources status')


class BusinessModelRubricTests(SimpleTestCase):
    """Full credit needs a statement of how the company charges, from Revenue or Product."""

    def business_model(self, *items):
        from zelda_api.memo_readiness import calculate

        class Context:
            pass
        context = Context()
        context.items = [Item('statement', category, text, f'S{n}', (), '') for n, (category, text)
                         in enumerate(items, 1)]
        return next(line for line in calculate(context).lines if line.label == 'Business model stated')

    def test_revenue_figures_and_a_footer_earn_nothing(self):
        line = self.business_model(('Revenue', ARR), ('Revenue', '2025 revenue: $310,000'),
                                   ('Product', 'Not a real offering'),
                                   ('Problem', 'Fictional company created for software QA. Not a real offering.'))
        self.assertEqual((line.earned, line.refs), (0, ()))

    def test_unrelated_text_naming_a_model_word_earns_nothing(self):
        line = self.business_model(('Risk', 'Competitors may cut subscription pricing'),
                                   ('Market', 'A marketplace of 6,500 sites'))
        self.assertEqual((line.earned, line.refs), (0, ()))

    def test_a_pricing_or_model_statement_earns_full_credit_with_its_ref(self):
        self.assertEqual(self.business_model(('Revenue', ARR), ('Revenue', PRICING)).refs, ('S2',))
        self.assertEqual(self.business_model(('Product', 'A SaaS subscription for 3PL sites')).refs, ('S1',))


class PriceAndCountTests(SimpleTestCase):

    def test_a_unit_price_is_not_revenue(self):
        for text in (PRICING, '$1,500 per site', '$49/seat', '$180 per incident'):
            self.assertTrue(unit_price(text), text)
            self.assertFalse(claim_is_admissible('revenue', text), text)

    def test_revenue_with_a_period_or_a_later_price_is_still_revenue(self):
        for text in (ARR, '$300K / month', '$2M ARR, $500 per seat', '$4.5 million revenue per year'):
            self.assertFalse(unit_price(text), text)
            self.assertTrue(claim_is_admissible('revenue', text), text)

    def test_money_is_never_a_count(self):
        pipeline = ZeldaIntelligencePipelineV2()
        self.assertIsNone(pipeline._extract_clean_value('Traction', CHARGEBACK))
        self.assertEqual(pipeline._extract_clean_value('Traction', CUSTOMERS), CUSTOMERS)

    def test_a_tie_with_no_label_after_either_figure_still_declines(self):
        pipeline = ZeldaIntelligencePipelineV2()
        self.assertIsNone(pipeline._extract_clean_value('Traction', 'customers 12 and customers 15'))

    def test_a_solution_slides_cost_is_not_a_problem_cost(self):
        pipeline = ZeldaIntelligencePipelineV2()
        self.assertFalse(pipeline._problem_cost('Target hardware cost under $40 per sensor', 'Solution', []))
        self.assertTrue(pipeline._problem_cost(CHARGEBACK, 'Problem', []))
