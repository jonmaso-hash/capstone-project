"""
The Interlink Foundry draft deck: facts both deck reports missed (QA orders 77639357 / ee93a752).

The stored chunks held every fact, but the analyzer produced five statements and
no claims, and both reports then said the deck named no founder, no raise, no
use of funds and no traction:

  slide 1   "Raising $100,000 Friends & Family at a $2.4M / pre-money valuation."
            -- a PDF soft wrap split it, and "raising" was not a Funding keyword
  slide 11  "Working platform with dozens of user-facing capabilities and August
            2026 launch." -- no Traction keyword; the year read as a count
  slide 13  "Founder" / "Jonathan Mason -- veteran, full-stack engineer, solo
            builder." -- heading and body never met
  slide 14  "Use of funds: launch, infrastructure, AI, customer acquisition ..."
            -- a figureless Funding line was never kept beside the raise, and
            the Traction fallback read ", customer" out of it

The current raise must stay a raise: it is never filed as capital already
raised, and its $2.4M pre-money valuation is never the funding figure. Every
statement cites the numbered slide it sits under.

CHUNKS is the stored chunk text of QA document 8, verbatim.
"""
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase

from .deck_lines import deck_sentences
from .intelligence_pipeline import ZeldaIntelligencePipelineV2

PAGE_1 = """Interlink Foundry
The Intelligence Layer for Private Companies
Verify. Value. Match. Transact.
This PDF is a text-first draft of the proposed 15-slide investor pitch deck. It is intended as content
for later visual design.
1. Cover
Interlink Foundry — Powered by Zelda Intelligence. Raising $100,000 Friends & Family at a $2.4M
pre-money valuation.
2. Problem
Private markets run on PDFs, spreadsheets and fragmented information while public markets have
mature intelligence infrastructure.
3. Opportunity
Every private company deserves a living intelligence profile with verification, valuation,
benchmarking and diligence.
4. Zelda Intelligence
One upload powers Truth Delta, Entity Integrity, Business Valuation, IC Memo, Competitive
Intelligence and Matching.
5. Truth Delta
The 'Carfax for businesses'—claims are linked to evidence, confidence and historical verification.
6. Business Intelligence
Benchmark companies against peers and provide actionable insights beyond generic LLM
responses.
7. Platform
One intelligence engine powering founders, investors, buyers and sellers.
8. Business Model
Transactional intelligence products, recurring memberships and an expert review marketplace.
9. Competitive Position
Combines intelligence, verification, valuation and matching in one platform.
10. Flywheel
Every analysis strengthens proprietary benchmarks and future intelligence.
11. Traction
Working platform with dozens of user-facing capabilities and August 2026 launch.
12. Why Now
AI maturity, increasing fundraising competition and demand for transparency.
13. Founder
Jonathan Mason — veteran, full-stack engineer, solo builder.
"""
PAGE_2 = """14. Raise
Use of funds: launch, infrastructure, AI, customer acquisition and early hiring.
15. Vision
Become the trusted intelligence layer behind every private-company transaction.
"""
CHUNKS = ((0, 1, 'Interlink Foundry', PAGE_1, 216), (1, 2, '14. Raise', PAGE_2, 24))

RAISE = 'Raising $100,000 Friends & Family at a $2.4M pre-money valuation'
FOUNDER = 'Founder: Jonathan Mason — veteran, full-stack engineer, solo builder'
TRACTION = 'Working platform with dozens of user-facing capabilities and August 2026 launch'
USE_OF_FUNDS = 'Use of funds: launch, infrastructure, AI, customer acquisition and early hiring'


class InterlinkDeckTests(TestCase):

    @classmethod
    def setUpTestData(cls):
        from zelda_api import truth_delta_tasks
        from zelda_api.vector_models import DocumentChunk, DocumentSource
        cls.user = get_user_model().objects.create_user('interlink_owner', password='x')
        cls.doc = DocumentSource.objects.create(
            filename='Interlink_Foundry_Investor_Pitch_Deck_Draft.pdf', source_entity='Interlink Foundry LLC',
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

    def where(self, insight):
        return (insight.source_attribution, list(insight.source_chunks.values_list('page_number', flat=True)))

    def claims(self):
        from zelda_api.truth_delta_models import ClaimedDatapoint
        return list(ClaimedDatapoint.objects.filter(document=self.doc).values_list('category', 'claimed_value'))

    # -- slide 1: the current raise ---------------------------------------
    def test_the_raise_and_its_pre_money_valuation_are_one_statement_on_slide_1(self):
        self.assertEqual(self.where(self.insight('Funding', RAISE)), ('Extracted from: 1. Cover', [1]))

    def test_the_current_raise_is_never_capital_already_raised(self):
        from zelda_api.funding_fidelity import current_raise
        self.assertTrue(current_raise(RAISE, 'Interlink Foundry'))
        self.assertNotIn('funding_raised', [category for category, _ in self.claims()])

    def test_the_raise_figure_is_the_raise_not_the_pre_money_valuation(self):
        from zelda_api.financial_metrics import currency_amount
        self.assertEqual(currency_amount(RAISE)[0], 100000)

    # -- slide 13: the founder --------------------------------------------
    def test_the_founder_is_named_on_slide_13(self):
        self.assertEqual(self.where(self.insight('Team', FOUNDER)), ('Extracted from: 13. Founder', [1]))

    def test_a_named_founder_is_not_a_headcount(self):
        self.assertNotIn('employees', [category for category, _ in self.claims()])

    # -- slide 11: labelled traction --------------------------------------
    def test_the_labelled_traction_slide_is_the_traction_statement(self):
        self.assertEqual(self.where(self.insight('Traction', TRACTION)), ('Extracted from: 11. Traction', [1]))

    def test_no_traction_count_is_invented(self):
        texts = [i.insight_text for i in self.doc.insights.all()]
        self.assertNotIn(', customer', texts)
        self.assertFalse([c for c in self.claims() if c[0] in ('customers', 'usage')])

    # -- slide 14: use of funds -------------------------------------------
    def test_the_use_of_funds_is_kept_beside_the_raise_on_slide_14(self):
        self.assertEqual(self.where(self.insight('Funding', USE_OF_FUNDS)), ('Extracted from: 14. Raise', [2]))

    # -- whole document ---------------------------------------------------
    def test_soft_wrapped_statements_are_whole(self):
        self.insight('Problem', 'Private markets run on PDFs, spreadsheets and fragmented information while '
                                'public markets have mature intelligence infrastructure')

    def test_team_funding_and_traction_are_no_longer_reported_as_gaps(self):
        from zelda_api.grounded_context import _gaps
        gaps = _gaps(self.doc, list(self.doc.insights.all()))
        for category in ('team', 'funding', 'traction'):
            self.assertNotIn(f'No {category} statement was extracted from the document.', gaps)

    def test_no_claim_is_filed_from_this_deck(self):
        """It states no revenue, customer, headcount or capital-raised figure."""
        self.assertEqual(self.claims(), [])

    # -- the report legend ------------------------------------------------
    def test_the_report_legend_maps_each_cited_ref_to_its_page_and_slide(self):
        from billing.fulfillment import evidence_cited_section
        from zelda_api.grounded_context import GroundedContext
        from zelda_api.principal import ORIGIN_TASK, Principal
        principal = Principal.for_user(self.user, ORIGIN_TASK, 'test')
        refs = {item.statement: item.ref for item in GroundedContext.build(principal, self.doc).items}
        raise_ref, founder_ref = refs[RAISE], refs[FOUNDER]
        sections = [{'title': 'Financial Analysis', 'text': f'Raise amount: $100,000 [{raise_ref}].'},
                    {'title': 'Team Assessment', 'text': f'Founder named [{founder_ref}, S99].'}]
        text = evidence_cited_section(self.doc, sections, principal)['text'].splitlines()
        self.assertEqual(text, [
            f'[{raise_ref}] Funding · page 1, section "1. Cover" · "{RAISE}"',
            f'[{founder_ref}] Team · page 1, section "13. Founder" · "{FOUNDER}"',
            '[S99] is not in the current evidence set for this report.',
        ])


class DeckSentenceRuleTests(SimpleTestCase):

    def test_a_short_figure_line_is_not_rejoined(self):
        """Left to usage_basis.join_split_usage_lines, which decides who owns it."""
        self.assertIn(('500M', None), deck_sentences('500M\nmessages/month'))

    def test_a_line_ending_in_punctuation_is_not_rejoined(self):
        sentences = [s for s, _ in deck_sentences(
            'We closed the first pilot with a regional hospital network.\nrevenue follows in Q3')]
        self.assertIn('revenue follows in Q3', sentences)

    def test_a_numbered_list_with_no_bodies_keeps_every_item(self):
        sentences = [s.strip() for s, _ in deck_sentences('1. Hire engineers\n2. Build product\n3. Launch')]
        self.assertEqual(sentences, ['1. Hire engineers', '2. Build product', '3. Launch'])

    def test_a_body_with_its_own_label_keeps_it_and_cites_the_heading(self):
        self.assertIn(('Use of funds: hiring', '14. Raise'), deck_sentences('14. Raise\nUse of funds: hiring.'))

    def test_a_heading_with_a_figure_is_not_a_heading(self):
        sentences = deck_sentences('3. Hire 10 engineers\nby June')
        self.assertTrue(all(heading is None for _, heading in sentences))

    def test_the_traction_fallback_needs_a_digit(self):
        pipeline = ZeldaIntelligencePipelineV2()
        self.assertIsNone(pipeline._extract_traction_fallback(USE_OF_FUNDS))
        self.assertEqual(pipeline._extract_traction_fallback('We serve 1,200 customers'), '1,200 customers')
