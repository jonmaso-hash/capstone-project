"""
Harborline Dental (QA deck C, order 83dc3b10): what a deck written after the
fixes, with its answer key written first, showed was still wrong.

Extraction
* "212 dental practices on paid plans" and "Logo churn: 1.4% per month" (slide 4)
  were never read; the memo said the customer count was not disclosed.
* "Cash on hand: $1.8 million as of June 30, 2026" and "Average monthly burn:
  $210,000 in H1 2026" (slide 7) had no rule; the memo said not disclosed.
* "Implementation fee: $2,000 one-time per practice" (slide 5) was not a price.
* "Co-founder & CTO: name to be announced" (slide 6) names a role, no person.
* The COO line matched Problem's "healthcare" and was scored as the problem.
* "Target: 1,000 paying practices by end of 2027" (slide 10) must stay a target,
  never 1,000 customers.

Memo wording
* "gross margin, net loss ... were checked but could not be confirmed [C1, C3, C4]":
  no check was run for either, whatever claim refs the sentence cites.
* "Customer count: Not disclosed" beside an item that states it.
* "the two pending patents [S13, S16]": S13 is the problem statement.
* "as_of", "confidence rating of 50", "no_claims", "INSUFFICIENT", "[gap]" and
  "in the extracted evidence" are pipeline words, not findings.
* "she has 8 years" (Pallet Ledger): the deck states no pronoun.
"""
import datetime

from django.test import SimpleTestCase, TestCase

from .grounded_context import SELF_REPORTED, GroundedItem, SourceRef
from .intelligence_pipeline import MEMO_SECTION_INSTRUCTIONS
from .memo_synthesis import apply_fallbacks, fix_pronouns, problems, strip_process_wording
from .tests_memo_figure_labels import cited
from .tests_use_of_funds_allocations import analyze, readiness

REPORT_DATE = datetime.date(2026, 12, 13)

HARBORLINE_CHUNKS = (
    (0, 1, 'Harborline Dental Analytics, Inc. —', 'Harborline Dental Analytics, Inc. —\nSeries A\nRevenue-cycle analytics for independent dental practices\nBased in Raleigh, North Carolina. Founded 2022\nHarborline Dental Analytics | Fictional company for software QA testing, not an offer to sell securities Slide 1', 38),
    (1, 2, 'Problem', 'Problem\nIndependent dental practices lose an average of $48,000 a year to unbilled\nprocedures (company estimate)\nFront-desk staff reconcile claims by hand\nHarborline Dental Analytics | Fictional company for software QA testing, not an offer to sell securities Slide 2', 40),
    (2, 3, 'Product', 'Product\nBilling-gap analytics that reads practice-management records and flags procedures\nthat were never billed\nTwo patents pending\nConnects to Dentrix and Eaglesoft\nHarborline Dental Analytics | Fictional company for software QA testing, not an offer to sell securities Slide 3', 40),
    (3, 4, 'Traction', 'Traction\nMonthly recurring revenue (MRR): $95,000 as of August 31, 2026\n212 dental practices on paid plans\nLogo churn: 1.4% per month (trailing 6 months)\nHarborline Dental Analytics | Fictional company for software QA testing, not an offer to sell securities Slide 4', 43),
    (4, 5, 'Business Model', 'Business Model\nSubscription: $299 per practice per month\nImplementation fee: $2,000 one-time per practice\nGross margin: 64% for fiscal 2025\nHarborline Dental Analytics | Fictional company for software QA testing, not an offer to sell securities Slide 5', 38),
    (5, 6, 'Team', 'Team\nAna Whitfield, Co-founder & CEO — former revenue-cycle director at a 40-office\ndental group\nMarcus Bell, Chief Operating Officer — 12 years in healthcare SaaS operations\nCo-founder & CTO: name to be announced\n26 employees\nHarborline Dental Analytics | Fictional company for software QA testing, not an offer to sell securities Slide 6', 54),
    (6, 7, 'Financials', 'Financials\nFiscal 2025 revenue: $890,000\nNet loss for fiscal 2025: $2.3 million\nCash on hand: $1.8 million as of June 30, 2026\nAverage monthly burn: $210,000 in H1 2026\nHarborline Dental Analytics | Fictional company for software QA testing, not an offer to sell securities Slide 7', 47),
    (7, 8, 'Market', 'Market\nU.S. dental revenue-cycle software market: $3.2 billion (company estimate)\nHarborline Dental Analytics | Fictional company for software QA testing, not an offer to sell securities Slide 8', 28),
    (8, 9, 'Funding to Date', 'Funding to Date\n$1.5 million seed from DentalTech Angels, closed 2024\nHarborline Dental Analytics | Fictional company for software QA testing, not an offer to sell securities Slide 9', 29),
    (9, 10, 'The Ask', 'The Ask\nSeeking $6 million Series A, priced round\nUse of funds: 60% go-to-market, 25% product, 15% compliance\nTarget: 1,000 paying practices by end of 2027\nHarborline Dental Analytics | Fictional company for software QA testing, not an offer to sell securities Slide 10', 44),
)
PRACTICES = '212 dental practices on paid plans'
CHURN = 'Logo churn: 1.4% per month (trailing 6 months)'
CASH = 'Cash on hand: $1.8 million as of June 30, 2026'
BURN = 'Average monthly burn: $210,000 in H1 2026'
SUBSCRIPTION = 'Subscription: $299 per practice per month'
FEE = 'Implementation fee: $2,000 one-time per practice'
CTO = 'Co-founder & CTO: name to be announced'
COO = 'Marcus Bell, Chief Operating Officer — 12 years in healthcare SaaS operations'
TARGET = 'Target: 1,000 paying practices by end of 2027'
NET_LOSS = 'Net loss for fiscal 2025: $2.3 million'
PATENTS = 'Two patents pending'


class HarborlineExtractionTests(TestCase):

    @classmethod
    def setUpTestData(cls):
        cls.user, cls.doc = analyze('harborline', 'Harborline Dental Analytics, Inc.', 'harborline_dental.pdf',
                                    HARBORLINE_CHUNKS)
        cls.context, cls.lines = readiness(cls.user, cls.doc)

    def claims(self, category):
        from zelda_api.truth_delta_models import ClaimedDatapoint
        return list(ClaimedDatapoint.objects.filter(document=self.doc, category=category)
                    .values_list('claimed_value_numeric', flat=True))

    def ref(self, text):
        return next(i.ref for i in self.context.items if i.statement == text)

    def test_the_customer_count_is_slide_4s_and_is_checked_as_customers(self):
        self.assertEqual(cited(self.doc, PRACTICES), ('Traction', 'Extracted from: Traction', [4]))
        self.assertEqual(self.claims('customers'), [212])
        self.assertIn(self.ref(PRACTICES), self.lines['Customer or usage count'].refs)

    def test_churn_is_a_traction_statement_never_a_count_or_claim(self):
        self.assertEqual(cited(self.doc, CHURN), ('Traction', 'Extracted from: Traction', [4]))
        self.assertNotIn(self.ref(CHURN), self.lines['Customer or usage count'].refs)
        self.assertNotIn(1.4, self.claims('customers'))

    def test_cash_and_burn_are_slide_7_financials_and_score_the_burn_line(self):
        for text in (CASH, BURN, NET_LOSS):
            self.assertEqual(cited(self.doc, text), ('Financials', 'Extracted from: Financials', [7]), text)
        self.assertEqual(self.lines['Burn, cash or runway figure'].refs, (self.ref(CASH), self.ref(BURN)))
        from zelda_api.truth_delta_models import ClaimedDatapoint
        values = set(ClaimedDatapoint.objects.filter(document=self.doc).values_list('claimed_value_numeric', flat=True))
        self.assertFalse(values & {1800000, 210000, 2300000}, values)

    def test_the_one_time_fee_is_its_own_price_beside_the_subscription(self):
        for text in (SUBSCRIPTION, FEE):
            self.assertEqual(cited(self.doc, text), ('Revenue', 'Extracted from: Business Model', [5]), text)
        self.assertNotIn(self.ref(FEE), self.lines['Revenue figure'].refs)

    def test_the_cto_role_is_kept_without_a_name(self):
        self.assertEqual(cited(self.doc, CTO), ('Team', 'Extracted from: Team', [6]))

    def test_the_coo_line_is_team_evidence_only(self):
        self.assertEqual(list(self.doc.insights.filter(insight_text=COO).values_list('category', flat=True)), ['Team'])
        self.assertNotIn(self.ref(COO), self.lines['Problem stated'].refs)

    def test_the_target_is_a_target_never_a_customer_count(self):
        self.assertEqual(cited(self.doc, TARGET), ('Targets', 'Extracted from: The Ask', [10]))
        self.assertNotIn(1000, self.claims('customers'))
        self.assertNotIn(self.ref(TARGET), self.lines['Customer or usage count'].refs)

    def test_patents_stay_pending_on_the_product_slide(self):
        self.assertEqual(cited(self.doc, PATENTS), ('Product', 'Extracted from: Product', [3]))


def item(ref, statement, kind='statement', category='Revenue', status=SELF_REPORTED):
    return GroundedItem(ref=ref, kind=kind, category=category, statement=statement, status=status,
                        sources=(SourceRef(document_id=1, page_number=1),))


ITEMS = [
    item('C1', '$1.5 million seed from DentalTech Angels, closed 2024', kind='claim', category='funding_raised',
         status='INSUFFICIENT'),
    item('C3', 'Fiscal 2025 revenue: $890,000', kind='claim', category='revenue', status='INSUFFICIENT'),
    item('C4', 'Monthly recurring revenue (MRR): $95,000 as of August 31, 2026', kind='claim', category='revenue',
         status='INSUFFICIENT'),
    item('S5', PRACTICES, category='Traction'),
    item('S6', 'Seeking $6 million Series A, priced round', category='Funding'),
    item('S8', 'Gross margin: 64% for fiscal 2025'),
    item('S9', NET_LOSS, category='Financials'),
    item('S10', CASH, category='Financials'),
    item('S11', BURN, category='Financials'),
    item('S12', CHURN, category='Traction'),
    item('S13', 'Problem: Independent dental practices lose an average of $48,000 a year to unbilled procedures '
                '(company estimate)', category='Problem'),
    item('S14', 'Ana Whitfield, Co-founder & CEO — former revenue-cycle director at a 40-office dental group',
         category='Team'),
    item('S16', PATENTS, category='Product'),
    item('S17', FEE),
]


def kinds(text, section='risk_assessment'):
    return [p.kind for p in problems({section: text}, ITEMS, REPORT_DATE)]


class CheckedWordingTests(SimpleTestCase):

    LEAK = ('All key financial figures — fiscal 2025 revenue, MRR, gross margin, net loss, and prior funding — are '
            'deck-reported and were checked but could not be confirmed [C1, C3, C4].')

    def test_check_wording_naming_unclaimed_figures_is_a_problem_whatever_refs_it_cites(self):
        self.assertIn('checked', kinds(self.LEAK))
        sections, _ = apply_fallbacks({'risk_assessment': 'Kept.\n' + self.LEAK}, ITEMS, REPORT_DATE)
        self.assertEqual(sections['risk_assessment'], 'Kept.')

    def test_checked_claims_and_separate_deck_reported_figures_raise_nothing(self):
        self.assertEqual(kinds('Fiscal 2025 revenue was checked but could not be confirmed [C3]; '
                               'gross margin of 64% is deck-reported [S8].'), [])
        self.assertEqual(kinds('The deck reports a net loss of $2.3 million for fiscal 2025 [S9].'), [])


class FalseGapTests(SimpleTestCase):

    def test_a_stated_figure_called_undisclosed_is_a_problem(self):
        for text in ('• Customer count: Not disclosed in pitch deck.',
                     '• Burn rate / cash on hand: Not disclosed in pitch deck.',
                     'Neither cash on hand nor burn rate is disclosed.',
                     '• Churn: Not disclosed.',
                     'The number of paying practices is entirely absent.'):
            self.assertIn('false_gap', kinds(text, 'financial_analysis'), text)

    def test_real_gaps_and_stated_figures_beside_them_raise_nothing(self):
        for text in ('• Customer acquisition cost: Not disclosed in pitch deck.',
                     'The net loss of $2.3 million [S9] is disclosed, but runway is not stated.',
                     'Whether these practices are paying customers or a mix is not stated.',
                     'What is the current number of paying practices?'):
            self.assertNotIn('false_gap', kinds(text, 'financial_analysis'), text)


class CitationTests(SimpleTestCase):

    PATENT_LINE = ('Missing: Independent confirmation of any financial figure, and evidence that the two pending '
                   'patents [S13, S16] have been granted.')

    def test_an_item_that_states_nothing_the_sentence_says_is_dropped_from_its_citation(self):
        self.assertIn('stray_ref', kinds(self.PATENT_LINE, 'upside_scenario'))
        sections, _ = apply_fallbacks({'upside_scenario': self.PATENT_LINE}, ITEMS, REPORT_DATE)
        self.assertIn('pending patents [S16] have been granted', sections['upside_scenario'])
        self.assertIn('stray_ref', kinds('What milestones is the $6 million Series A intended to fund [S6, S13]?',
                                         'questions_for_management'))

    def test_comparisons_summaries_and_own_items_keep_every_ref(self):
        for text in ('The deck states revenue of $890,000 [C3] and a net loss of $2.3 million [S9]. '
                     'The two figures are compared [C3, S9].',
                     'Every financial claim [C1, C3, C4] could not be confirmed.',
                     'The company states 212 dental practices on paid plans and logo churn of 1.4% [S5, S12].'):
            self.assertNotIn('stray_ref', kinds(text, 'base_scenario'), text)

    def test_a_granted_patent_is_a_problem_and_pending_is_kept(self):
        self.assertIn('pending', kinds('The company holds two granted patents [S16].', 'problem_solution'))
        self.assertEqual(kinds('The company states two patents are pending [S16].', 'problem_solution'), [])


class ReaderWordingTests(SimpleTestCase):

    def test_pipeline_fields_and_scores_are_problems(self):
        for text in ("The item's as_of date is not stated [C4].",
                     'The market claim carries a confidence rating of 50 in the evidence.',
                     "Because this document was flagged as 'no_claims', nothing was checked."):
            self.assertIn('jargon', kinds(text, 'zelda_advantage'), text)

    def test_extraction_commentary_and_status_codes_are_reworded(self):
        for before, after in (
                ('Current revenue: Not found in the extracted evidence.', 'Current revenue: Not found in the deck.'),
                ('No risk statement was extracted from the document [gap].', 'No risk statement appears in the deck.'),
                ('What are the risks [S3, gap]?', 'What are the risks [S3]?'),
                ('Funding raised [C1] carries INSUFFICIENT status.', 'Funding raised [C1] could not be confirmed.'),
                ('a uniform INSUFFICIENT result', 'a uniform unconfirmed result')):
            self.assertEqual(strip_process_wording(before), after)

    def test_a_pronoun_no_item_states_becomes_the_persons_name(self):
        pallet = [item('S14', 'Maya Okafor, CEO — 8 years as operations director at a regional 3PL', category='Team'),
                  item('S15', 'Daniel Reyes, CTO — 6 years building computer-vision systems', category='Team')]
        text = ('Maya Okafor is listed as CEO; the company states she has 8 years as operations director [S14]. '
                'Daniel Reyes is listed as CTO; the company states he has 6 years building computer-vision systems '
                '[S15], and his background is stated only by the deck.')
        self.assertEqual(fix_pronouns(text, pallet),
                         'Maya Okafor is listed as CEO; the company states Maya Okafor has 8 years as operations '
                         'director [S14]. Daniel Reyes is listed as CTO; the company states Daniel Reyes has 6 years '
                         "building computer-vision systems [S15], and Daniel Reyes's background is stated only by the deck.")

    def test_a_pronoun_the_deck_states_is_kept(self):
        stated = [item('S1', 'Ana Whitfield, CEO — she led revenue cycle at a dental group', category='Team')]
        text = 'Ana Whitfield is CEO; she led revenue cycle [S1].'
        self.assertEqual(fix_pronouns(text, stated), text)

    def test_the_rules_are_instructed(self):
        for phrase in ('A role with no name is\n    reported as that role with the name not disclosed',
                       'cite each statement to the item that says\n    it, and to no other item',
                       'never use he, she, his or her unless an item does',
                       'never mention extraction'):
            self.assertIn(phrase, MEMO_SECTION_INSTRUCTIONS)


class FreshRunTests(SimpleTestCase):
    """What the regenerated memos (QA orders 49050205, 8bdfaf78 at 0b0f1d5) still said."""

    def test_a_stated_absence_of_cash_gains_no_premise_note(self):
        from .funding_fidelity import funding_facts, guard_funding_fidelity
        items = [item('S7', '$750,000 pre-seed from angel investors, closed June 2024', category='Funding')]
        text = ('- The deck discloses no current cash on hand balance or burn rate, so it is not possible to '
                'understand the runway before the seed round funds are needed [S7].')
        self.assertEqual(guard_funding_fidelity(text, funding_facts(items))[0], text)

    def test_passed_date_verification_remarks_are_removed(self):
        from .memo_synthesis import strip_passed_remarks
        self.assertEqual(strip_passed_remarks('The company states a goal of reaching $2.5 million ARR by end of 2027 '
                                              '[S21]; whether that date has passed has not been verified.'),
                         'The company states a goal of reaching $2.5 million ARR by end of 2027 [S21].')

    def test_a_sentence_start_keeps_its_capital(self):
        self.assertEqual(strip_process_wording('The extracted evidence names one team member [S1].'),
                         'The deck names one team member [S1].')

    def test_bare_extraction_wording_is_reworded(self):
        self.assertEqual(strip_process_wording('No risk statement was extracted; cash is dated [S12].'),
                         'No risk statement appears in the deck; cash is dated [S12].')

    def test_dated_figures_called_undated_are_a_problem(self):
        text = ('Cash on hand of $1.8 million as of June 30, 2026 [S10] and burn of $210,000 in H1 2026 [S11] are '
                'both undated relative to the report date.')
        self.assertIn('undated', kinds(text))
        self.assertNotIn('undated', kinds('The 212 practices [S5] are undated.'))
