"""
Slide 6's margin and setup fee, named founders, the product from its own slide,
no footer as evidence, and a runway concern that reads (IC Memo QA order 76e92d96).

* "Gross margin: 71% for January–September 2026" and "One-time setup fee: $1,500
  per site" named no Revenue keyword, so nothing read them and the memo said the
  margin was not disclosed. Each is now its own Business Model statement, apart
  from the $6,000 subscription, and none is revenue or a claim.
* "Maya Okafor, CEO — ..." and "Daniel Reyes, CTO — ..." were declined (their
  years are not a headcount), and Fernway's "Priya Nandakumar, Founder & CEO"
  lost its name. A "Name, Role" line is now a Team statement, kept whole.
* The footer "Fictional company created for software QA. Not a real offering.
  Slide N" was the Product statement of both decks. A line every slide repeats is
  dropped before extraction, and a "Solution" slide is product evidence.
* The funding guard spliced its note into the middle of a clause: "the implied
  runway — from the dated cash and burn alone, since the stated pre-seed funding
  is historical funding, not cash on hand [S8] and revenue figures cannot be
  calculated".
"""
from django.test import SimpleTestCase, TestCase

from .deck_lines import founder_line, repeated_lines, without_repeated
from .intelligence_pipeline import MEMO_SECTION_INSTRUCTIONS
from .tests_memo_figure_labels import PRICING, cited
from .tests_slide_title_deck import CHUNKS as PALLET_CHUNKS
from .tests_use_of_funds_allocations import FERNWAY_CHUNKS, USE_OF_FUNDS, analyze, readiness

MARGIN = 'Gross margin: 71% for January–September 2026'
SETUP_FEE = 'One-time setup fee: $1,500 per site'
CEO = 'Maya Okafor, CEO — 8 years as operations director at a regional 3PL'
CTO = 'Daniel Reyes, CTO — 6 years building computer-vision systems'
PALLET_PRODUCT = 'Software that reads existing ceiling cameras and flags a wrong item before the carton is sealed'
FERNWAY_FOUNDER = 'Priya Nandakumar, Founder & CEO — agricultural engineer'
FERNWAY_PRODUCT = 'Solar-powered sensor stakes that report soil moisture every 15 minutes to a phone app'
FOOTER = 'Not a real offering'


def claim_values(doc):
    from zelda_api.truth_delta_models import ClaimedDatapoint
    return [c.claimed_value_numeric for c in ClaimedDatapoint.objects.filter(document=doc)]


class PalletLedgerSlideSixAndTeamTests(TestCase):

    @classmethod
    def setUpTestData(cls):
        cls.user, cls.doc = analyze('pallet_ground', 'Pallet Ledger, Inc.', 'pallet_ledger.pdf', PALLET_CHUNKS)
        cls.context, cls.lines = readiness(cls.user, cls.doc)

    def ref(self, text):
        return next(item.ref for item in self.context.items if item.kind == 'statement' and item.statement == text)

    def test_margin_fee_and_subscription_are_three_statements_citing_slide_6(self):
        for text in (MARGIN, SETUP_FEE, PRICING):
            self.assertEqual(cited(self.doc, text), ('Revenue', 'Extracted from: Business Model', [6]), text)

    def test_no_slide_6_figure_is_revenue_or_a_claim(self):
        values = claim_values(self.doc)
        for figure in (71, 1500, 6000):
            self.assertNotIn(figure, values)
        for text in (MARGIN, SETUP_FEE, PRICING):
            self.assertNotIn(self.ref(text), self.lines['Revenue figure'].refs, text)
        self.assertEqual(self.lines['Business model stated'].refs, (self.ref(PRICING),))

    def test_both_founders_are_named_as_the_deck_names_them(self):
        team = list(self.doc.insights.filter(category='Team').values_list('insight_text', flat=True))
        self.assertEqual(sorted(team), sorted([CEO, CTO, '9 full-time employees as of September 2026']))
        for text in (CEO, CTO):
            self.assertEqual(cited(self.doc, text), ('Team', 'Extracted from: Team', [7]), text)
        self.assertNotIn(8, claim_values(self.doc))
        self.assertNotIn(6, claim_values(self.doc))

    def test_the_product_is_slide_3s_and_no_footer_is_evidence(self):
        product = set(self.doc.insights.filter(category='Product').values_list('insight_text', flat=True))
        # Slide 3's other lines are product statements too (tests_memo_role_wording.py).
        self.assertEqual(product, {PALLET_PRODUCT, 'No new hardware: installs on a site in under two weeks',
                                   'Patent pending'})
        self.assertEqual(cited(self.doc, PALLET_PRODUCT), ('Product', 'Extracted from: Solution', [3]))
        for insight in self.doc.insights.all():
            self.assertNotIn(FOOTER, insight.insight_text, insight.category)
        self.assertTrue(self.lines['Product described'].met)

    def test_the_use_of_funds_split_is_still_cited(self):
        self.assertEqual(cited(self.doc, USE_OF_FUNDS), ('Funding', 'Extracted from: The Ask', [11]))


class FernwayGroundingTests(TestCase):

    @classmethod
    def setUpTestData(cls):
        cls.user, cls.doc = analyze('fernway_ground', 'Fernway Soil Sensors', 'fernway_sparse.pdf', FERNWAY_CHUNKS)
        _, cls.lines = readiness(cls.user, cls.doc)

    def test_the_founder_keeps_name_and_role(self):
        team = list(self.doc.insights.filter(category='Team').values_list('insight_text', flat=True))
        self.assertEqual(team, [FERNWAY_FOUNDER])
        self.assertEqual(cited(self.doc, FERNWAY_FOUNDER), ('Team', 'Extracted from: Team', [6]))

    def test_the_product_is_slide_3s_and_no_footer_is_evidence(self):
        self.assertEqual(set(self.doc.insights.filter(category='Product').values_list('insight_text', flat=True)),
                         {FERNWAY_PRODUCT, 'Target hardware cost under $40 per sensor'})
        for insight in self.doc.insights.all():
            self.assertNotIn(FOOTER, insight.insight_text, insight.category)

    def test_figures_the_deck_omits_are_still_missing(self):
        self.assertEqual(claim_values(self.doc), [])
        for label in ('Business model stated', 'Revenue figure', 'Customer or usage count', 'Use of funds',
                      'Current raise amount', 'Burn, cash or runway figure', 'Market size figure'):
            self.assertFalse(self.lines[label].met, label)
        self.assertFalse(self.doc.insights.filter(insight_text__icontains='margin').exists())


class RepeatedLineTests(SimpleTestCase):

    def test_a_footer_on_every_slide_is_dropped_whatever_its_slide_number(self):
        bodies = ('Problem', 'Solution', 'Traction', 'Market', 'Team', 'Financials', 'Competition', 'The Ask')
        texts = [f'{body}\nFictional company. Not a real offering. Slide {n}' for n, body in enumerate(bodies, 1)]
        repeated = repeated_lines(texts)
        self.assertEqual(without_repeated(texts[3], repeated), 'Market')

    def test_a_line_on_a_few_slides_or_a_short_deck_is_kept(self):
        texts = ['Team\nPatent pending'] * 2 + [f'Body {n}' for n in range(6)]
        self.assertEqual(without_repeated(texts[0], repeated_lines(texts)), 'Team\nPatent pending')
        two = ['A\nFooter', 'B\nFooter']
        self.assertEqual(without_repeated(two[0], repeated_lines(two)), 'A\nFooter')


class FounderLineTests(SimpleTestCase):

    def test_a_named_role_line_is_kept_whole_without_its_slide_label(self):
        self.assertEqual(founder_line(f'Team: {CEO}'), CEO)
        self.assertEqual(founder_line(FERNWAY_FOUNDER), FERNWAY_FOUNDER)

    def test_a_role_with_no_name_or_a_name_with_no_role_is_not_a_founder(self):
        for line in ('Founder & CEO — agricultural engineer', 'Hiring: VP of Sales',
                     'Supported by experienced advisors', 'Pallet Ledger, Inc. — Seed Round',
                     'San Luis Obispo, County pilots'):
            self.assertIsNone(founder_line(line), line)

    def test_the_memo_is_told_not_to_supply_a_missing_name_or_figure(self):
        self.assertIn("say\n    which is not stated; never supply one", MEMO_SECTION_INSTRUCTIONS)
        self.assertIn('Never write that a\n    figure is not disclosed or not found when an evidence item states it',
                      MEMO_SECTION_INSTRUCTIONS)
        self.assertIn('A\n    recurring subscription and a one-time fee are separate prices', MEMO_SECTION_INSTRUCTIONS)


class RunwayConcernTests(SimpleTestCase):

    GARBLED_SOURCE = ('Neither burn rate nor gross margin is found in the extracted evidence, so the implied runway '
                      'from the stated pre-seed funding [S8] and revenue figures cannot be calculated, and the '
                      'economics of delivering the product at the stated $6,000 per-site price [S5] cannot be '
                      'assessed.')

    def guard(self, text):
        from .funding_fidelity import funding_facts, guard_funding_fidelity
        from .grounded_context import SELF_REPORTED, GroundedItem, SourceRef
        from .tests_interlink_memo_synthesis import items
        facts = funding_facts(items((GroundedItem(
            ref='S8', kind='statement', category='Funding', status=SELF_REPORTED,
            statement='$750,000 pre-seed from angel investors, closed June 2024',
            sources=(SourceRef(document_id=1, page_number=10),)),)), 'Pallet Ledger, Inc.')
        return guard_funding_fidelity(text, facts)

    def test_a_clause_that_goes_on_is_rewritten_whole_and_reads(self):
        text, changes = self.guard(self.GARBLED_SOURCE)
        self.assertEqual(text, 'Neither burn rate nor gross margin is found in the extracted evidence, so the '
                               'implied runway cannot be calculated from the stated pre-seed funding [S8], which is '
                               'historical funding, not cash on hand, and the economics of delivering the product '
                               'at the stated $6,000 per-site price [S5] cannot be assessed.')
        self.assertEqual(changes, ['funding_not_runway'])
        self.assertNotIn('[S8] and revenue figures', text)

    def test_a_denominator_at_the_end_of_the_sentence_is_rewritten_as_before(self):
        text, _ = self.guard('How long can the company operate on the $750,000 raised [S8]?')
        self.assertEqual(text, 'How long can the company operate — from the dated cash and burn alone, since the '
                               '$750,000 raised is historical funding, not cash on hand [S8]?')

    def test_an_asserted_runway_on_funding_keeps_no_assertion(self):
        text, _ = self.guard('The company can operate on the $750,000 raised [S8] for about 18 months, and it '
                             'plans to hire.')
        self.assertNotIn('18 months', text)
        self.assertTrue(text.endswith(', and it plans to hire.'), text)
