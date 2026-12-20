"""
Claim-level citations and unsupported conclusions in the IC Memo (QA run at a65ce85).

Orders 8728873d (Harborline, doc 64) and bcc42cff (Pallet, doc 60) printed:

  upside    "the name and credentials of the Co-founder and CTO [S16, S18]"
            S18 is the problem slide; the citation fallback added it because "Independent
            confirmation" shared one word with "Independent dental practices".
  downside  "(despite 15% of proceeds allocated to compliance [S18, S20])"  -- same route.
  problem   "connects to Dentrix and Eaglesoft practice-management systems [S19, S23]"
            S19 only shares "practice-management"; only S23 says it.
  upside    "... the unit economics are favourable at the stated price points [S10, S11, S19]"
            a conclusion no item measures, cited partly to the product slide.
  finance   "MRR of $95,000, with August 31 and 2026 appearing in the same statement as
            contextual dates": the date parser split "August 31, 2026" in two.

Controls: multi-source citations where each item states its own part, and hypothetical
scenario questions, are left alone.
"""
import re
import datetime
from dataclasses import replace
from types import SimpleNamespace

from django.test import SimpleTestCase

from .claim_context import stated_date, unbound_dates
from .grounded_context import SELF_REPORTED, GroundedItem, SourceRef, claim_dating
from .intelligence_pipeline import MEMO_SECTION_INSTRUCTIONS
from .memo_readiness import MEASURES
from .memo_synthesis import (add_competitor_gap, add_missing_financials, apply_fallbacks, check_summary,
                             ensure_mrr_reconciliation,
                             fix_check_tallies, render_supported_points, strip_unsupported_inferences,
                             keep_trailing_windows, reframe_unsupported_readings, cite_stated_figures, narrow_absences,
                             reframe_unreconciled_comparisons, strip_unsupported_wording, relabel_usage_counts,
                             strip_process_wording,
                             expand_ref_ranges, problems,
                             qualify_compliance_absence, renumber_lists, strip_process_wording,
                             strip_unsupported_wording, render_close_dates)

REPORT_DATE = datetime.date(2026, 12, 13)


def item(ref, statement, category, kind='statement', status=SELF_REPORTED):
    return GroundedItem(ref=ref, kind=kind, category=category, statement=statement, status=status,
                        sources=(SourceRef(document_id=1, page_number=1),))


# Harborline evidence as numbered in doc 64.
HARBORLINE = [
    item('C2', '212 dental practices on paid plans', 'customers', kind='claim', status='INSUFFICIENT'),
    item('S2', 'Monthly recurring revenue (MRR): $95,000 as of August 31, 2026', 'Revenue'),
    item('S3', 'Fiscal 2025 revenue: $890,000', 'Revenue'),
    item('S5', '212 dental practices on paid plans', 'Traction'),
    item('S7', 'Seeking $6 million Series A, priced round', 'Funding'),
    item('S8', 'Subscription: $299 per practice per month', 'Revenue'),
    item('S9', 'Implementation fee: $2,000 one-time per practice', 'Revenue'),
    item('S11', 'Net loss for fiscal 2025: $2.3 million', 'Financials'),
    item('S12', 'Cash on hand: $1.8 million as of June 30, 2026', 'Financials'),
    item('S13', 'Average monthly burn: $210,000 in H1 2026', 'Financials'),
    item('S14', 'Ana Whitfield, Co-founder & CEO — former revenue-cycle director at a 40-office dental group', 'Team'),
    item('S16', 'Co-founder & CTO: name to be announced', 'Team'),
    item('S17', 'Logo churn: 1.4% per month (trailing 6 months)', 'Traction'),
    item('S18', 'Problem: Independent dental practices lose an average of $48,000 a year to unbilled procedures '
                '(company estimate)', 'Problem'),
    item('S19', 'Billing-gap analytics that reads practice-management records and flags procedures that were '
                'never billed', 'Product'),
    item('S20', 'Use of funds: 60% go-to-market, 25% product, 15% compliance', 'Funding'),
    item('S22', 'Two patents pending', 'Product'),
    item('S23', 'Connects to Dentrix and Eaglesoft', 'Product'),
]

# Pallet evidence as numbered in doc 60.
PALLET = [
    item('S2', 'Annual recurring revenue (ARR): $840,000 as of September 30, 2026', 'Revenue'),
    item('S4', 'January–September 2026 revenue: $560,000', 'Revenue'),
    item('S10', 'Annual subscription: $6,000 per warehouse site per year', 'Revenue'),
    item('S11', 'One-time setup fee: $1,500 per site', 'Revenue'),
    item('S12', 'Gross margin: 71% for January–September 2026', 'Revenue'),
    item('S16', 'Net revenue retention: 118% (trailing 12 months)', 'Traction'),
    item('S19', 'Software that reads existing ceiling cameras and flags a wrong item before the carton is sealed',
         'Product'),
]


def fixed(section, text, items=HARBORLINE):
    return apply_fallbacks({section: text}, items, REPORT_DATE)[0][section]


def kinds(section, text, items=HARBORLINE):
    return [p.kind for p in problems({section: text}, items, REPORT_DATE)]


class HarborlineCitationTests(SimpleTestCase):

    CTO = ('Missing: Independent confirmation of customer count, revenue, churn, and cash position; the name and '
           'credentials of the Co-founder and CTO [S16]; customer acquisition cost and lifetime value data.')
    COMPLIANCE = ('Missing: Independent confirmation of any headline figure; any discussion of competitive threats '
                  'or compliance obligations (despite 15% of proceeds allocated to compliance [S20]).')
    DENTRIX = ('The company states the product connects to Dentrix and Eaglesoft practice-management systems [S23] '
               'and that two patents are pending [S22].')

    def test_one_shared_word_does_not_add_the_problem_slide_to_the_unnamed_cto(self):
        self.assertEqual(fixed('upside_scenario', self.CTO), self.CTO)

    def test_the_printed_cto_citation_loses_the_problem_slide(self):
        self.assertEqual(fixed('upside_scenario', self.CTO.replace('[S16]', '[S16, S18]')), self.CTO)

    def test_one_shared_word_does_not_add_the_problem_slide_to_the_compliance_allocation(self):
        self.assertEqual(fixed('downside_scenario', self.COMPLIANCE), self.COMPLIANCE)

    def test_the_printed_compliance_citation_loses_the_problem_slide(self):
        self.assertEqual(fixed('downside_scenario', self.COMPLIANCE.replace('[S20]', '[S18, S20]')), self.COMPLIANCE)

    def test_practice_management_does_not_add_the_product_slide_to_the_integration(self):
        self.assertEqual(fixed('problem_solution', self.DENTRIX), self.DENTRIX)

    def test_the_printed_integration_citation_loses_the_product_slide(self):
        self.assertEqual(fixed('problem_solution', self.DENTRIX.replace('[S23]', '[S19, S23]')), self.DENTRIX)

    def test_the_integration_question_keeps_only_its_slide(self):
        q = ('- What practice-management systems beyond Dentrix and Eaglesoft [S19, S23] are on the integration '
             'roadmap?')
        self.assertEqual(fixed('questions_for_management', q), q.replace('[S19, S23]', '[S23]'))


class PalletConclusionTests(SimpleTestCase):

    UPSIDE = ('Disclosed: The company states ARR of $840,000 as of September 30, 2026 [S2], net revenue retention '
              'of 118% for the trailing 12 months [S16], and a gross margin of 71% for January–September 2026 [S12]; '
              'if each of these figures is accurate, existing customers are expanding and the unit economics are '
              'favourable at the stated price points [S10, S11, S19].')

    def test_the_printed_favourable_unit_economics_clause_is_removed(self):
        self.assertEqual(fixed('upside_scenario', self.UPSIDE, PALLET), self.UPSIDE.split('; if each')[0] + '.')

    def test_a_sentence_that_only_concludes_it_is_removed(self):
        text = 'Pricing [S10, S11] shows attractive unit economics.'
        self.assertNotIn('unit economics', fixed('business_model_analysis', text, PALLET))

    def test_control_asked_as_a_diligence_question_is_kept(self):
        for text in ('A reviewer could ask: are the unit economics favourable at the stated price points [S10, S11]?',
                     'A reviewer could ask whether the unit economics are favourable at $6,000 per site [S10].'):
            self.assertNotIn('conclusion', kinds('upside_scenario', text, PALLET))

    def test_control_an_item_that_measures_unit_economics_allows_the_conclusion(self):
        items = PALLET + [item('S30', 'Customer acquisition cost: $4,000; payback in 9 months', 'Revenue')]
        self.assertNotIn('conclusion', kinds('upside_scenario', 'Unit economics are favourable [S30].', items))


class ValidCitationControls(SimpleTestCase):

    def test_each_item_states_its_own_part(self):
        for section, text in (
                ('executive_summary', 'The company states 212 dental practices on paid plans and MRR of $95,000 as '
                                      'of August 31, 2026 [S5, S2].'),
                ('business_model_analysis', 'The company charges a subscription of $299 per practice per month and a '
                                            'one-time implementation fee of $2,000 per practice [S8, S9].'),
                ('downside_scenario', 'Disclosed: The company states a net loss of $2.3 million on fiscal 2025 '
                                      'revenue of $890,000 [S3, S11].'),
                ('team_assessment', 'Ana Whitfield is Co-founder & CEO and the Co-founder & CTO is to be '
                                    'announced [S14, S16].')):
            self.assertEqual(problems({section: text}, HARBORLINE, REPORT_DATE), [], text)
            self.assertEqual(fixed(section, text), text)

    def test_a_hypothetical_scenario_question_is_left_alone(self):
        text = ('A reviewer could ask: If the stated cash of $1.8 million as of June 30, 2026 [S12] and stated '
                'monthly burn of $210,000 [S13] are accurate, what runway does that imply as of June 30, 2026?')
        self.assertEqual(problems({'downside_scenario': text}, HARBORLINE, REPORT_DATE), [])

    def test_a_hypothetical_upside_with_its_own_figures_is_left_alone(self):
        text = ('Disclosed: If logo churn of 1.4% per month [S17] holds across 212 practices on paid plans [S5], the '
                'customer base is stable.')
        self.assertEqual([k for k in kinds('upside_scenario', text) if k in ('stray_ref', 'citation', 'conclusion')], [])


VALUATION_GAP = ('.\n• Valuation: The deck states \u201cSeeking $6 million Series A, priced round\u201d [S7] but does '
                 'not state a pre-money valuation.')


class DatedFigureTests(SimpleTestCase):

    MRR = 'Monthly recurring revenue (MRR): $95,000 as of August 31, 2026'

    def test_a_day_month_year_date_is_one_date(self):
        self.assertEqual(unbound_dates(self.MRR), ['August 31, 2026'])
        self.assertEqual(stated_date(self.MRR), 'August 31, 2026')
        self.assertEqual(stated_date('ARR: $840,000 as of September 30, 2026'), 'September 30, 2026')
        self.assertEqual(stated_date('2025 revenue: $310,000'), '')

    def test_the_memo_item_carries_the_deck_date_and_no_split_dates(self):
        claim = SimpleNamespace(period_end=None, period_fiscal_year=None, source_sentence=self.MRR, narrator='',
                                source_context='', time_period='MRR')
        dating = claim_dating(claim)
        self.assertEqual(dating['stated_date'], 'August 31, 2026')
        self.assertEqual(dating['dates_not_as_of'], ())
        self.assertEqual(dating['as_of'], 'not stated')      # the structured period is unchanged

    def test_the_prompt_says_to_write_the_figure_with_its_date(self):
        self.assertIn('"stated_date"', MEMO_SECTION_INSTRUCTIONS + _prompt_rules())

    def test_the_dated_burn_figure_joins_a_financial_summary_without_it(self):
        text = '• Net loss: deck-reported $2.3 million for fiscal 2025 [S11].\n• Cash on hand: $1.8 million [S12].'
        # The priced Series A [S7] has no stated valuation: that gap is stated too (fixture order 55c34f77).
        self.assertEqual(add_missing_financials(text, HARBORLINE),
                         text + '\n• Average monthly burn: deck-reported $210,000 in H1 2026 [S13]' + VALUATION_GAP)

    def test_control_a_summary_that_gives_the_burn_is_unchanged(self):
        text = ('• Net loss: $2.3 million [S11].\n• Cash on hand: $1.8 million as of June 30, 2026 [S12].\n'
                '• Burn rate: $210,000 a month in H1 2026 [S13].')
        self.assertEqual(add_missing_financials(text, HARBORLINE), text + VALUATION_GAP.replace('.\n', '\n', 1))


def _prompt_rules():
    import inspect
    from . import intelligence_pipeline
    return inspect.getsource(intelligence_pipeline)


class ReaderWordingTests(SimpleTestCase):

    def test_the_risk_heading_and_zelda_section_lose_extraction_wording(self):
        self.assertEqual(strip_process_wording('5. No risk statement extracted: none appears in the deck.'),
                         '5. No risk statement in the deck: none appears in the deck.')
        self.assertEqual(strip_process_wording('The structured extraction did surface that the cost is a target [S7].'),
                         'This review did surface that the cost is a target [S7].')

    def test_the_readiness_template_names_the_deck(self):
        import inspect
        from . import memo_readiness
        self.assertNotIn('extracted', MEASURES)
        code = inspect.getsource(memo_readiness).split('def calculate', 1)[1]
        self.assertNotRegex(code, r"'[^'\n]*\bextracted\b[^'\n]*'")
        self.assertIn('is in the deck', MEASURES)

    def test_control_a_company_whose_product_is_extraction_keeps_its_description(self):
        text = 'The company states its product automates document extraction for insurers [S3].'
        self.assertEqual(strip_process_wording(text), text)

    def test_the_prompt_asks_for_a_question_instead_of_a_unit_economics_conclusion(self):
        self.assertIn('Never conclude that unit economics are favourable', MEMO_SECTION_INSTRUCTIONS)


class KeptSentenceTests(SimpleTestCase):
    """Correct sentences the 7be6864 run removed (orders 90e85449, 182b9ed7)."""

    def test_a_later_cash_figure_is_a_real_gap(self):
        for text in ('Cash position after June 2026 is unknown: The company states cash on hand of $1.8 million as of '
                     'June 30, 2026 [S12] and average monthly burn of $210,000 in H1 2026 [S13]; no cash balance dated '
                     'after June 30, 2026 is provided, so the adequacy of cash through the report date cannot be '
                     'assessed from the deck.',
                     'Missing: no cash balance more recent than June 30, 2026 is provided [S12].'):
            self.assertNotIn('false_gap', kinds('risk_assessment', text), text)

    def test_only_what_no_governs_is_called_missing(self):
        text = ('No burn rate or cash on hand is disclosed, making it impossible to assess how the $4.0 million raise '
                'relates to operational needs given the 2025 net loss of $1.2 million [S11].')
        net_loss_only = [i for i in HARBORLINE if i.ref in ('S7', 'S11')]
        self.assertNotIn('false_gap', kinds('risk_assessment', text, net_loss_only))

    def test_control_a_stated_figure_called_missing_is_still_found(self):
        self.assertIn('false_gap', kinds('financial_analysis', '• Cash on hand: Not disclosed in pitch deck.'))
        self.assertIn('false_gap', kinds('risk_assessment', 'No cash on hand or burn rate is disclosed.'))

    def test_deck_reported_figures_beside_checked_claims_are_not_called_checked(self):
        text = ('Audited fiscal 2025 statements covering the deck-reported revenue of $890,000 [S3], deck-reported '
                'net loss of $2.3 million [S11], and deck-reported burn of $210,000 [S13] would show whether the '
                'checked claims are accurate [C2].')
        self.assertNotIn('checked', kinds('what_would_change_the_picture', text))

    def test_control_an_unlabelled_figure_called_checked_is_still_found(self):
        text = 'Net loss of $2.3 million and burn of $210,000 were checked but could not be confirmed [S11, S13].'
        self.assertIn('checked', kinds('risk_assessment', text))

    def test_a_list_left_with_a_gap_is_renumbered(self):
        self.assertEqual(renumber_lists('1. A [S1].\n2. B.\n4. C.\n5. D.'), '1. A [S1].\n2. B.\n3. C.\n4. D.')
        self.assertEqual(renumber_lists('2. B.\n3. C.'), '1. B.\n2. C.')
        self.assertEqual(renumber_lists('1. A.\n2. B.'), '1. A.\n2. B.')
        self.assertEqual(renumber_lists('Revenue grew 2. times.'), 'Revenue grew 2. times.')

    def test_plural_extraction_wording_keeps_agreement(self):
        self.assertEqual(strip_process_wording('No revenue or risk statements were extracted.'),
                         'No revenue or risk statements appear in the deck.')


class UnsupportedWordingTests(SimpleTestCase):
    """The two unsupported statements in the 7be6864 PDFs (orders 90e85449, 182b9ed7)."""

    PRE_SEED = [item('S7', '$750,000 pre-seed from angel investors, closed June 2024', 'Funding')]

    def test_one_round_is_not_a_total_raised_to_date(self):
        text = ('- What is the current monthly cash burn, given the 2025 net loss of $1.2 million [S13] and the '
                '$750,000 total raised to date [S7]?')
        self.assertEqual(strip_unsupported_wording(text, self.PRE_SEED),
                         text.replace('$750,000 total raised to date', '$750,000 pre-seed round'))
        self.assertEqual(strip_unsupported_wording('It has $750,000 raised to date [S7].', self.PRE_SEED),
                         'It has $750,000 pre-seed round [S7].')

    def test_control_a_total_the_deck_states_is_kept(self):
        items = [item('S7', 'Total raised to date: $750,000', 'Funding')]
        text = 'The company states $750,000 total raised to date [S7].'
        self.assertEqual(strip_unsupported_wording(text, items), text)

    def test_widely_used_is_removed_when_no_item_says_it(self):
        text = 'a product that connects to two widely used practice-management systems [S23].'
        self.assertEqual(strip_unsupported_wording(text, HARBORLINE),
                         'a product that connects to two practice-management systems [S23].')

    def test_control_a_characterisation_the_deck_makes_is_kept(self):
        items = HARBORLINE + [item('S30', 'Integrates with the leading practice-management systems', 'Product')]
        text = 'The company states it integrates with the leading practice-management systems [S30].'
        self.assertEqual(strip_unsupported_wording(text, items), text)
        self.assertEqual(strip_unsupported_wording('Losses keep leading to dilution [S11].', HARBORLINE),
                         'Losses keep leading to dilution [S11].')


class Replay7be6864Tests(SimpleTestCase):
    """Sentences the 7be6864 fallbacks deleted (worker log, orders 90e85449 and 182b9ed7) now survive."""

    PALLET_ITEMS = [item('S7', '$750,000 pre-seed from angel investors, closed June 2024', 'Funding'),
                    item('S8', 'Raising $4.0 million seed round on a SAFE', 'Funding'),
                    item('S13', '2025 net loss: $1.2 million', 'Financials')]

    def test_pallet_cash_and_runway_risk_survives(self):
        text = ('1. No burn rate or cash on hand is disclosed, making it impossible to assess how long the company '
                'can operate or how the $4.0 million raise [S8] relates to operational needs given the 2025 net loss '
                'of $1.2 million [S13].')
        self.assertEqual(fixed('risk_assessment', text, self.PALLET_ITEMS), text)

    def test_harborline_later_cash_risk_and_scenario_lines_survive(self):
        for section, text in (
                ('risk_assessment', '3. Cash position after June 2026 is unknown: The company states cash on hand of '
                                    '$1.8 million as of June 30, 2026 [S12] and average monthly burn of $210,000 in H1 '
                                    '2026 [S13]; no cash balance dated after June 30, 2026 is provided, so the adequacy '
                                    'of cash relative to burn through the report date cannot be assessed from the deck.'),
                ('base_scenario', 'Missing: No financial figures have been established by an external source; no cash '
                                  'balance more recent than June 30, 2026 is provided [S12]; CTO identity is not '
                                  'disclosed [S16].'),
                ('what_would_change_the_picture',
                 'Audited fiscal 2025 financial statements covering the deck-reported revenue of $890,000 [S3], '
                 'deck-reported net loss of $2.3 million [S11] reconciled against an independent source would show '
                 'whether the checked financial claims are accurate [C2].')):
            self.assertEqual(fixed(section, text), text, section)

    def test_the_compliance_allocation_keeps_its_slide(self):
        text = ('Missing: any discussion of competitive threats or compliance obligations (despite 15% of proceeds '
                'allocated to compliance [S18, S20]).')
        self.assertTrue(fixed('downside_scenario', text).endswith('allocated to compliance [S20]).'))


def claim(ref, statement, category, status='INSUFFICIENT'):
    return item(ref, statement, category, kind='claim', status=status)


# The six checks recorded for QA order d258e750 (doc 78) and the seven for Pallet order 039c76e1 (doc 72).
HARBORLINE_CHECKS = [
    claim('C1', '$1.5 million seed from DentalTech Angels, closed 2024', 'funding_raised'),
    claim('C2', '212 dental practices on paid plans', 'customers'),
    claim('C3', '26 employees', 'employees'),
    claim('C4', 'Fiscal 2025 revenue: $890,000', 'revenue'),
    claim('C5', 'Monthly recurring revenue (MRR): $95,000 as of August 31, 2026', 'revenue'),
    claim('C6', '$3.2 billion (company estimate)', 'market_size'),
    item('S12', 'Cash on hand: $1.8 million as of June 30, 2026', 'Financials'),
    item('S13', 'Average monthly burn: $210,000 in H1 2026', 'Financials'),
    item('S20', 'Use of funds: 60% go-to-market, 25% product, 15% compliance', 'Funding'),
]
PALLET_CHECKS = [
    claim('C1', '$750,000 pre-seed from angel investors, closed June 2024', 'funding_raised'),
    claim('C2', '11 paying customers across 23 warehouse sites', 'customers'),
    claim('C3', '9 full-time employees as of September 2026', 'employees'),
    claim('C4', 'January–September 2026 revenue: $560,000', 'revenue'),
    claim('C5', '2025 revenue: $310,000', 'revenue'),
    claim('C6', 'Annual recurring revenue (ARR): $840,000 as of September 30, 2026', 'revenue'),
    claim('C7', '$4.1 billion', 'market_size'),
    item('S13', '2025 net loss: $1.2 million', 'Financials'),
]


class CheckSummaryTests(SimpleTestCase):
    HARBORLINE_MODEL = ('The structured check of six claims — funding raised, customer count, employee count, fiscal '
                        '2025 revenue, MRR, and market size — returned no external evidence for any of them.')
    PALLET_MODEL = ('The structured check of all six financial and traction claims — ARR, two revenue figures, customer '
                    'count, employee count, and pre-seed funding — returned insufficient evidence in every case '
                    '[C1, C2, C4, C5, C6]. A plain AI summary of the deck would present these figures as stated facts.')

    def refs(self, text):
        return re.findall(r'\b[CS]\d+\b', text)

    def test_harborline_counts_its_six_checks_and_none_was_corroborated(self):
        out = check_summary(self.HARBORLINE_MODEL, HARBORLINE_CHECKS)
        self.assertTrue(out.startswith('Zelda checked six claims from the deck against public sources: '))
        self.assertIn('None was independently corroborated in the sources reviewed.', out)
        self.assertIn('employee count of 26 [C3]', out)
        self.assertEqual(self.refs(out), ['C1', 'C2', 'C3', 'C4', 'C5', 'C6'])
        self.assertNotIn('structured check', out)

    def test_pallet_counts_seven_and_every_counted_claim_has_its_reference(self):
        out = check_summary(self.PALLET_MODEL, PALLET_CHECKS)
        self.assertIn('Zelda checked seven claims', out)
        self.assertNotIn('six', out)
        self.assertEqual(self.refs(out), ['C1', 'C2', 'C3', 'C4', 'C5', 'C6', 'C7'])
        for label in ('funding raised of $750,000 [C1]', 'employee count of 9 [C3]', 'revenue of $560,000 [C4]',
                      'revenue of $310,000 [C5]', 'ARR of $840,000 [C6]', 'market size of $4.1 billion [C7]'):
            self.assertIn(label, out)
        # A sentence that makes no tally of its own is kept.
        self.assertTrue(out.endswith('A plain AI summary of the deck would present these figures as stated facts.'))

    def test_deck_reported_figures_stay_outside_the_count(self):
        out = check_summary(self.HARBORLINE_MODEL, HARBORLINE_CHECKS)
        self.assertNotIn('S12', out)
        self.assertNotIn('S13', out)
        self.assertIn('Figures the deck reports without a check are not part of this count.', out)

    def test_control_recorded_results_are_reported_as_recorded(self):
        checks = [claim('C1', '26 employees', 'employees', status='VERIFIED'),
                  claim('C2', 'Fiscal 2025 revenue: $890,000', 'revenue', status='CONTRADICTED'),
                  claim('C3', '$3.2 billion', 'market_size')]
        out = check_summary('All three checked claims returned no evidence.', checks)
        self.assertIn('Zelda checked three claims', out)
        self.assertIn('One of three was corroborated by a public source [C1].', out)
        self.assertIn('One conflicted with a public source [C2].', out)
        self.assertIn('One could not be confirmed either way.', out)
        self.assertNotIn('None was', out)

    def test_control_no_checks_leaves_the_section_alone(self):
        text = 'A plain summary would present these figures as stated facts.'
        self.assertEqual(check_summary(text, [item('S1', '$3.2 billion', 'Market')]), text)

    def test_control_text_with_no_tally_is_left_as_written(self):
        text = ('The pass identified an inconsistency between two message-volume figures [C2, C3], a discrepancy '
                'that a plain AI summary would flatten into a single traction claim.')
        self.assertEqual(check_summary(text, HARBORLINE_CHECKS), text)

    def test_figures_keep_their_suffixes_and_units(self):
        checks = [claim('C1', '$23.1M raised', 'funding_raised'), claim('C2', '500M messages/month', 'usage'),
                  claim('C4', '140 000+ bots', 'customers')]
        out = check_summary('All three checked claims returned no evidence.', checks)
        self.assertIn('funding raised of $23.1M [C1], usage ("500M messages/month") [C2], '
                      'customer count of 140 000+ [C4].', out)

    def test_reference_ranges_name_every_counted_claim(self):
        self.assertEqual(expand_ref_ranges('any of the six checked claims [C1–C6].'),
                         'any of the six checked claims [C1, C2, C3, C4, C5, C6].')
        self.assertEqual(expand_ref_ranges('[S2, C1-C3]'), '[S2, C1, C2, C3]')
        self.assertEqual(expand_ref_ranges('fiscal 2025–2026 [S3]'), 'fiscal 2025–2026 [S3]')


class HarborlineD258Tests(SimpleTestCase):
    """Order d258e750: what the generation removed or overstated."""

    def test_cash_gap_closer_to_the_report_date_is_kept(self):
        text = ('- The company states cash on hand of $1.8 million as of June 30, 2026 [S12] and average monthly burn '
                'of $210,000 in H1 2026 [S13], but no cash balance closer to the report date of December 14, 2026 is '
                'disclosed, leaving the company\'s current liquidity position unknown.')
        self.assertEqual(fixed('open_concerns', text, HARBORLINE_CHECKS), text)

    def test_control_calling_the_stated_cash_missing_is_still_flagged(self):
        self.assertIn('false_gap', kinds('open_concerns', '- No cash balance is disclosed.', HARBORLINE_CHECKS))

    def test_no_regulatory_considerations_is_narrowed_to_the_deck(self):
        text = ('5. No risk statement appears in the deck, meaning the company did not disclose risks, competitive '
                'threats, or regulatory considerations in the reviewed materials.')
        self.assertEqual(qualify_compliance_absence(text, HARBORLINE_CHECKS),
                         '5. No risk statement appears in the deck, meaning the company did not disclose risks or '
                         'competitive threats in the reviewed materials. The only compliance reference in the deck '
                         'is a 15% use-of-funds allocation to compliance [S20].')

    def test_controls_for_the_compliance_narrowing(self):
        supported = ('- No risk statement appears in the deck, meaning the deck does not disclose the company\'s own '
                     'view of execution, market, or operational risks.')
        self.assertEqual(qualify_compliance_absence(supported, HARBORLINE_CHECKS), supported)
        cited = 'Missing: any discussion of competitive threats or compliance obligations (despite 15% [S20]).'
        self.assertEqual(qualify_compliance_absence(cited, HARBORLINE_CHECKS), cited)
        no_mention = [i for i in HARBORLINE_CHECKS if i.ref != 'S20']
        text = 'The deck did not disclose risks, competitive threats, or regulatory considerations.'
        self.assertEqual(qualify_compliance_absence(text, no_mention), text)

    def test_the_mrr_question_and_dated_figures_survive(self):
        items = HARBORLINE_CHECKS + [item('S2', 'Monthly recurring revenue (MRR): $95,000 as of August 31, 2026',
                                          'Revenue'),
                                     item('S5', '212 dental practices on paid plans', 'Traction'),
                                     item('S8', 'Subscription: $299 per practice per month', 'Revenue')]
        question = ('- The deck states 212 paying practices [S5] and MRR of $95,000 as of August 31, 2026 [S2]; at '
                    '$299 per practice per month [S8], 212 practices would imply approximately $63,388 MRR — can '
                    'management clarify the composition of the MRR figure?')
        cash = ('- What is the current cash balance as of December 2026, given that the last disclosed figure of $1.8 '
                'million was as of June 30, 2026, and the stated average monthly burn was $210,000 in H1 2026 '
                '[S12, S13]?')
        self.assertEqual(fixed('questions_for_management', question + '\n' + cash, items), question + '\n' + cash)


class PalletBasisTests(SimpleTestCase):
    """Order 039c76e1 Supported Points and Business Model (7d4dba3 PDF)."""

    ITEMS = [item('S2', 'Annual recurring revenue (ARR): $840,000 as of September 30, 2026', 'Revenue'),
             item('S3', '2025 revenue: $310,000', 'Revenue'),
             item('S4', 'January–September 2026 revenue: $560,000', 'Revenue'),
             item('S6', '11 paying customers across 23 warehouse sites', 'Traction'),
             item('S16', 'Net revenue retention: 118% (trailing 12 months)', 'Traction')]

    def test_no_increase_read_off_arr_and_annual_revenue(self):
        text = ('• The company states ARR of $840,000 as of September 30, 2026 alongside 2025 full-year revenue of '
                '$310,000 [S2, S3], showing a deck-reported increase in annual revenue across those periods.')
        self.assertEqual(strip_unsupported_wording(text, self.ITEMS),
                         '• The company states ARR of $840,000 as of September 30, 2026 alongside 2025 full-year '
                         'revenue of $310,000 [S2, S3].')

    def test_growth_the_guard_cannot_trim_goes_to_the_repair(self):
        text = 'Revenue grew from $310,000 in 2025 [S3] to $840,000 ARR [S2].'
        self.assertIn('conclusion', kinds('supported_points', text, self.ITEMS))

    def test_controls_same_basis_growth_and_plain_figures_are_kept(self):
        items = self.ITEMS + [item('S30', '2024 revenue: $150,000', 'Revenue')]
        same_basis = 'Revenue was $150,000 in 2024 [S30] and $310,000 in 2025 [S3], showing an increase in revenue.'
        self.assertEqual(strip_unsupported_wording(same_basis, items), same_basis)
        self.assertNotIn('conclusion', kinds('supported_points', same_basis, items))
        # Nine months against a year is not one basis, though the nine months are larger (fixture order 22f96ee4).
        unequal = ('Revenue was $310,000 in 2025 [S3] and $560,000 for January–September 2026 [S4], showing an '
                   'increase in revenue.')
        self.assertEqual(strip_unsupported_wording(unequal, self.ITEMS),
                         'Revenue was $310,000 in 2025 [S3] and $560,000 for January–September 2026 [S4].')
        plain = 'The company states ARR of $840,000 [S2] and 2025 revenue of $310,000 [S3].'
        self.assertEqual(strip_unsupported_wording(plain, self.ITEMS), plain)
        self.assertNotIn('conclusion', kinds('supported_points', plain, self.ITEMS))
        question = '- How does ARR of $840,000 [S2] relate to 2025 revenue of $310,000 [S3], and did it grow?'
        self.assertNotIn('conclusion', kinds('questions_for_management', question, self.ITEMS))

    def test_no_attribution_the_deck_does_not_make(self):
        text = ('The company states net revenue retention of 118% over the trailing 12 months [S16], which the company '
                'presents as evidence of expansion within existing accounts. The company states 23 sites [S6].')
        self.assertEqual(strip_unsupported_wording(text, self.ITEMS),
                         'The company states net revenue retention of 118% over the trailing 12 months [S16]. '
                         'The company states 23 sites [S6].')

    def test_retention_is_not_a_period_revenue_figure(self):
        text = 'ARR is $840,000 [S2] and net revenue retention is 118% [S16], showing customers expanding.'
        window = lambda t: t.replace('118% [S16]', '118% over the trailing 12 months [S16]')   # slide 4's window, kept
        self.assertEqual(strip_unsupported_wording(text, self.ITEMS), window(text))

    def test_control_an_attribution_the_deck_makes_is_kept(self):
        items = self.ITEMS + [item('S30', 'Expansion: existing customers added 12 sites in 2026', 'Traction')]
        text = 'Retention is 118% [S16], which the company presents as evidence of expansion [S30].'
        window = lambda t: t.replace('118% [S16]', '118% over the trailing 12 months [S16]')   # slide 4's window, kept
        self.assertEqual(strip_unsupported_wording(text, items), window(text))


class PalletExpansionTests(SimpleTestCase):
    """Order 039c76e1 Supported Points: expansion read off one site count."""

    ITEMS = PalletBasisTests.ITEMS
    PRINTED = ('• The company states net revenue retention of 118% over the trailing 12 months [S16], and the stated '
               'average of 23 sites across 11 customers [S6] is consistent with expansion beyond initial deployments, '
               'though neither figure has been independently confirmed.')

    def test_the_inference_goes_and_the_cited_count_stays(self):
        out = strip_unsupported_wording(self.PRINTED, self.ITEMS)
        self.assertEqual(out, '• The company states net revenue retention of 118% over the trailing 12 months [S16], and '
                              'the company states 11 paying customers across 23 warehouse sites [S6], though neither '
                              'figure has been independently confirmed.')
        self.assertNotIn('expansion', out)

    def test_control_kept_when_the_deck_gives_an_earlier_count_or_states_expansion(self):
        for statement in ('23 warehouse sites, up from 12 sites a year earlier',
                          'Existing customers expanded to 23 warehouse sites'):
            items = [i for i in self.ITEMS if i.ref != 'S6'] + [item('S6', statement, 'Traction')]
            self.assertEqual(strip_unsupported_wording(self.PRINTED, items), self.PRINTED)

    def test_control_retention_is_itself_a_measure_of_expansion(self):
        text = 'Net revenue retention of 118% [S16] is consistent with expansion within existing accounts.'
        window = lambda t: t.replace('118% [S16]', '118% over the trailing 12 months [S16]')   # slide 4's window, kept
        self.assertEqual(strip_unsupported_wording(text, self.ITEMS), window(text))

    def test_an_uncited_inference_loses_only_the_inference(self):
        self.assertEqual(strip_unsupported_wording('Two sites per customer, consistent with expansion.', self.ITEMS),
                         'Two sites per customer.')


class FixtureRun22db264Tests(SimpleTestCase):
    """Fixture order 27d3c1bc (Harborline) at 22db264: the compliance note's misses."""

    NOTE = 'The only compliance reference in the deck is a 15% use-of-funds allocation to compliance [S20].'

    def test_a_plural_regulatory_noun_is_removed_whole(self):
        text = 'No risks, competitive threats, or regulatory exposures are disclosed in the deck.'
        self.assertEqual(qualify_compliance_absence(text, HARBORLINE_CHECKS),
                         'No risks or competitive threats are disclosed in the deck. ' + self.NOTE)

    def test_mid_list_regulatory_absence_gets_the_note(self):
        text = ('5. No risk statement appears in the deck. The deck does not disclose any competitive '
                'landscape, regulatory exposure, or identified business risks.')
        self.assertEqual(qualify_compliance_absence(text, HARBORLINE_CHECKS), text + ' ' + self.NOTE)

    def test_list_ending_regulatory_discussion_is_narrowed(self):
        text = ('• No risk disclosure, competitive analysis, or regulatory discussion appears in the deck, '
                'meaning the deck does not address the risks a reviewer would need to understand.')
        self.assertEqual(qualify_compliance_absence(text, HARBORLINE_CHECKS),
                         '• No risk disclosure or competitive analysis appears in the deck, meaning the deck does not '
                         'address the risks a reviewer would need to understand. ' + self.NOTE)

    def test_controls_questions_and_cited_lines_are_left_alone(self):
        question = '• What regulatory risks does management see, given no risk disclosure in the deck?'
        self.assertEqual(qualify_compliance_absence(question, HARBORLINE_CHECKS), question)
        noted = 'No regulatory discussion appears. ' + self.NOTE
        self.assertEqual(qualify_compliance_absence(noted, HARBORLINE_CHECKS), noted)
        self.assertEqual(qualify_compliance_absence('The deck states regulatory approval is pending.',
                                                    HARBORLINE_CHECKS),
                         'The deck states regulatory approval is pending.')



class Fixture22db264FollowUpTests(SimpleTestCase):
    """Fixture orders 087c4257 (Pallet) and 27d3c1bc (Harborline) at 22db264."""

    PALLET_ITEMS = PalletBasisTests.ITEMS + [item('S12', 'Gross margin: 71% for January–September 2026', 'Revenue')]
    HARBORLINE_ITEMS = [
        item('S2', 'Monthly recurring revenue (MRR): $95,000 as of August 31, 2026', 'Revenue'),
        item('S5', '212 dental practices on paid plans', 'Traction'),
        item('S8', 'Subscription: $299 per practice per month', 'Revenue'),
        item('S23', 'Connects to Dentrix and Eaglesoft', 'Product'),
    ]

    def test_the_same_period_names_the_margin_period(self):
        text = ('Disclosed: 118% net revenue retention over the trailing 12 months [S16], and 71% gross margin for '
                'the same period [S12].')
        self.assertEqual(strip_unsupported_wording(text, self.PALLET_ITEMS),
                         'Disclosed: 118% net revenue retention over the trailing 12 months [S16], and 71% gross '
                         'margin for January–September 2026 [S12].')

    def test_control_the_same_period_without_a_stated_period_is_kept(self):
        items = [item('S12', 'Gross margin: 71%', 'Revenue')]
        text = 'Revenue grew, with 71% gross margin over the same period [S12].'
        self.assertEqual(strip_unsupported_wording(text, items), text)

    def test_no_addressable_base_read_off_an_integration(self):
        text = ('The company states the product connects to Dentrix and Eaglesoft [S23], which defines the '
                'addressable practice base in terms of practice-management system compatibility. Next.')
        self.assertEqual(strip_unsupported_wording(text, self.HARBORLINE_ITEMS),
                         'The company states the product connects to Dentrix and Eaglesoft [S23]. Next.')

    def test_control_an_addressable_market_the_deck_states_is_kept(self):
        items = self.HARBORLINE_ITEMS + [item('S1', 'Serviceable addressable market: 40,000 practices', 'Market')]
        text = 'It connects to Dentrix [S23], which defines the addressable practice base [S1].'
        self.assertEqual(strip_unsupported_wording(text, items), text)

    def test_the_mrr_reconciliation_question_is_added_when_missing(self):
        # Neutral since fixture order 55c34f77: no implied MRR is computed and no difference is presumed.
        out = ensure_mrr_reconciliation('• Who is the CTO? [S16]', self.HARBORLINE_ITEMS)
        self.assertEqual(out.split('\n')[1],
                         '• The deck states 212 dental practices [S5], MRR of $95,000 as of August 31, 2026 [S2] and a '
                         'price of $299 per practice per month [S8]. How do the 212 dental practices, the $299 monthly '
                         'list price and the reported MRR relate, including whether every practice is billed at that '
                         'price and what else, if anything, the MRR includes?')

    def test_a_reconciliation_the_model_wrote_is_asked_neutrally(self):
        text = ('- The deck states 212 paying practices [S5] and MRR of $95,000 [S2]; at $299 per practice per month '
                '[S8], 212 practices would imply approximately $63,388 MRR — can management clarify?')
        out = ensure_mrr_reconciliation(text, self.HARBORLINE_ITEMS)
        self.assertNotIn('63,388', out)
        self.assertEqual(out.count('[S8]'), 1)
        self.assertIn('How do the 212 dental practices, the $299 monthly list price and the reported MRR relate', out)

    def test_a_neutral_question_the_model_wrote_is_not_repeated(self):
        text = ('- How do the 212 paid practices [S5], the $299 monthly price [S8] and MRR of $95,000 [S2] relate?')
        self.assertEqual(ensure_mrr_reconciliation(text, self.HARBORLINE_ITEMS), text)

    def test_controls_no_question_without_all_inputs_or_a_gap(self):
        missing_price = [i for i in self.HARBORLINE_ITEMS if i.ref != 'S8']
        self.assertEqual(ensure_mrr_reconciliation('- Q?', missing_price), '- Q?')
        consistent = [i for i in self.HARBORLINE_ITEMS if i.ref != 'S2'] + [
            item('S2', 'Monthly recurring revenue (MRR): $63,000 as of August 31, 2026', 'Revenue')]
        self.assertEqual(ensure_mrr_reconciliation('- Q?', consistent), '- Q?')
        annual = [i for i in self.HARBORLINE_ITEMS if i.ref != 'S8'] + [
            item('S8', 'Annual subscription: $6,000 per practice per year', 'Revenue')]
        self.assertEqual(ensure_mrr_reconciliation('- Q?', annual), '- Q?')



def unreachable(ref, statement, category):
    c = claim(ref, statement, category)
    return GroundedItem(ref=c.ref, kind='claim', category=c.category, statement=c.statement, status='INSUFFICIENT',
                        reason='source_unavailable', sources=c.sources)


class Fixture6fd7f35StructuralTests(SimpleTestCase):
    """Fixture orders d14670df (Pallet) and 10715b06 (Harborline) at 6fd7f35: the same inferences in new words,
    and "five checked claims" where six ran."""

    PALLET = [item('S2', 'Annual recurring revenue (ARR): $840,000 as of September 30, 2026', 'Revenue'),
              item('S3', '2025 revenue: $310,000', 'Revenue'),
              item('S4', 'January–September 2026 revenue: $560,000', 'Revenue'),
              item('S6', '11 paying customers across 23 warehouse sites', 'Traction'),
              item('S16', 'Net revenue retention: 118% (trailing 12 months)', 'Traction')]
    HARBORLINE = [item('S2', 'Monthly recurring revenue (MRR): $95,000 as of August 31, 2026', 'Revenue'),
                  item('S5', '212 dental practices on paid plans', 'Traction'),
                  item('S8', 'Subscription: $299 per practice per month', 'Revenue'),
                  item('S17', 'Logo churn: 1.4% per month (trailing 6 months)', 'Traction'),
                  item('S23', 'Connects to Dentrix and Eaglesoft', 'Product')] + HARBORLINE_CHECKS

    # Supported Points ---------------------------------------------------------------------------------------
    def test_supported_points_quote_the_records_not_the_inferences(self):
        text = ('- The company states ARR of $840,000 as of September 30, 2026 [S2] alongside deck-reported '
                'January–September 2026 revenue of $560,000 [S4] and 2025 revenue of $310,000 [S3], showing a named '
                'revenue trajectory across two periods.\n'
                '- The company states a deck-reported net revenue retention rate of 118% on a trailing-12-month basis '
                '[S16], consistent with the stated structure of 11 customers spread across 23 warehouse sites [S6], '
                'implying expansion beyond initial site deployments within the existing customer base.')
        out = render_supported_points(text, self.PALLET)
        self.assertEqual(out.split('\n'), [
            '- The company states “Annual recurring revenue (ARR): $840,000 as of September 30, 2026” [S2]; '
            '“January–September 2026 revenue: $560,000” [S4]; “2025 revenue: $310,000” [S3].',
            '- The company states “Net revenue retention: 118% (trailing 12 months)” [S16]; '
            '“11 paying customers across 23 warehouse sites” [S6].'])
        for gone in ('trajectory', 'expansion', 'deployments', 'consistent with'):
            self.assertNotIn(gone, out)

    def test_supported_points_carry_the_recorded_check_result(self):
        text = ('- The company states $95,000 MRR [S2] against $299 per practice per month [S8] and 212 practices '
                '[S5]; these are internally consistent if upsell exists, and none was confirmed [C2, C5].')
        out = render_supported_points(text, self.HARBORLINE)
        self.assertIn('“Monthly recurring revenue (MRR): $95,000 as of August 31, 2026” [S2]', out)
        self.assertIn('Checked against public sources: customer count of 212 [C2] and MRR of $95,000 [C5]; no '
                      'external evidence was found, so no conclusion could be drawn.', out)
        self.assertNotIn('internally consistent', out)

    def test_supported_points_keep_outcomes_apart(self):
        checks = [claim('C1', '26 employees', 'employees', status='VERIFIED'),
                  claim('C2', 'Fiscal 2025 revenue: $890,000', 'revenue', status='CONTRADICTED'),
                  unreachable('C3', '212 dental practices on paid plans', 'customers'),
                  claim('C4', '$3.2 billion', 'market_size')]
        out = render_supported_points('- Checked figures [C1, C2, C3, C4].', checks)
        self.assertIn('employee count of 26 [C1]; corroborated by a public source.', out)
        self.assertIn('revenue of $890,000 [C2]; conflicted with a public source.', out)
        self.assertIn('customer count of 212 [C3]; not concluded because the public source could not be reached.', out)
        self.assertIn('market size of $3.2 billion [C4]; no external evidence was found', out)

    def test_supported_points_drop_uncited_bullets_and_repeats(self):
        text = '- Strong team.\n- Churn of 1.4% [S17].\n- Churn again [S17].'
        self.assertEqual(render_supported_points(text, self.HARBORLINE),
                         '- The company states “Logo churn: 1.4% per month (trailing 6 months)” [S17].')
        self.assertEqual(render_supported_points('- Strong team.', self.HARBORLINE),
                         'No point is supported by a cited evidence item.')
        # no evidence records at all: nothing to rebuild from
        self.assertEqual(render_supported_points('- A point [1]', []), '- A point [1]')

    # Business Model and Product ----------------------------------------------------------------------------
    def test_no_expansion_attributed_to_the_deck(self):
        text = ('The company states a net revenue retention rate of 118% on a trailing-12-month basis [S16], which '
                'the deck presents as an indicator of expansion within existing accounts, though no breakdown of '
                'upsell mechanism is provided.')
        self.assertEqual(strip_unsupported_inferences(text, self.PALLET),
                         'The company states a net revenue retention rate of 118% on a trailing-12-month basis [S16], '
                         'though no breakdown of upsell mechanism is provided.')

    def test_integrations_establish_compatibility_not_reach(self):
        text = ('The company states the product connects to Dentrix and Eaglesoft [S23], which describes the '
                'integration basis for reaching the existing installed base of those platforms, but no partnership '
                'or distribution arrangement with those platforms is described.')
        self.assertEqual(strip_unsupported_inferences(text, self.HARBORLINE),
                         'The company states the product connects to Dentrix and Eaglesoft [S23], but no partnership '
                         'or distribution arrangement with those platforms is described.')

    def test_no_trajectory_or_expansion_read_off_snapshots(self):
        for text, kept in (
                ('ARR of $840,000 [S2] alongside revenue of $560,000 [S4], showing a named revenue trajectory.',
                 'ARR of $840,000 [S2] alongside revenue of $560,000 [S4].'),
                ('11 customers across 23 sites [S6], implying expansion beyond initial site deployments.',
                 '11 customers across 23 sites [S6].'),
                ('NRR of 118% [S16], indicating strong revenue growth.', 'NRR of 118% [S16].')):
            self.assertEqual(strip_unsupported_inferences(text, self.PALLET), kept)

    def test_controls_supported_comparisons_are_kept(self):
        for text in (
                # arithmetic on the cited figures
                '212 practices [S5] at $299 per practice per month [S8], implying approximately $63,388 in '
                'subscription MRR against stated MRR of $95,000 [S2].',
                # a restatement of what the item says
                'The company states logo churn of 1.4% per month [S17], indicating monthly logo churn over the '
                'trailing 6 months.',
                # compatibility is what the integration slide states
                'The product connects to Dentrix and Eaglesoft [S23], indicating compatibility with Dentrix and '
                'Eaglesoft.',
                # no inference at all
                'The company states MRR of $95,000 [S2] and 212 practices on paid plans [S5].',
                # "evidence of" as a noun, not a conclusion (ManyChat memo 101)
                'The only evidence of commercial activity is the traction data: MRR of $95,000 [S2] and 212 '
                'practices [S5].',
                # a participle that modifies a noun, not a clause
                'The deck includes a chart showing MRR by month [S2].'):
            self.assertEqual(strip_unsupported_inferences(text, self.HARBORLINE), text)

    def test_control_expansion_the_deck_states_is_kept(self):
        items = self.PALLET + [item('S7', 'Existing customers expanded from 14 to 23 warehouse sites in 2026',
                                    'Traction')]
        text = '11 customers across 23 sites [S6, S7], indicating expansion within existing customers.'
        self.assertEqual(strip_unsupported_inferences(text, items), text)

    # Check counts ------------------------------------------------------------------------------------------
    def test_a_subset_is_named_as_a_subset(self):
        concern = ('- No independent source confirmed any of the five checked claims — seed funding amount, customer '
                   'count, employee count, annual revenue, or MRR [C1, C2, C3, C4, C5] — leaving a reviewer relying '
                   'entirely on deck-reported figures.')
        self.assertIn('confirmed any of these five (of the six checked claims) — seed funding',
                      fix_check_tallies(concern, self.HARBORLINE))
        downside = 'The CTO is unnamed [S16]. All five checked claims were checked but could not be confirmed [C1, C2, C3, C4, C5].'
        self.assertIn('Five of the six checked claims were checked but could not be confirmed [C1, C2, C3, C4, C5].',
                      fix_check_tallies(downside, self.HARBORLINE))

    def test_a_count_of_all_checks_uses_the_recorded_total(self):
        text = 'All five checked claims could not be confirmed [C1, C2, C3, C4, C5, C6].'
        self.assertEqual(fix_check_tallies(text, self.HARBORLINE),
                         'All six checked claims could not be confirmed [C1, C2, C3, C4, C5, C6].')
        self.assertEqual(fix_check_tallies('None of the five checked claims was confirmed.', self.HARBORLINE),
                         'None of the six checked claims was confirmed.')

    def test_controls_valid_counts_and_subsets_are_kept(self):
        for text in ('All six checked claims could not be confirmed [C1, C2, C3, C4, C5, C6].',
                     'Two of the six checked claims concern revenue [C4, C5].',
                     'Revenue and MRR were checked; no external evidence was found [C4, C5].',
                     'The company states two pending patents [S22].',
                     'Five claims in the deck are uncited.'):
            self.assertEqual(fix_check_tallies(text, self.HARBORLINE), text)

    def test_outcome_wording_follows_the_recorded_reason(self):
        checks = [unreachable(f'C{n}', s, c) for n, (s, c) in enumerate(
            [('212 dental practices on paid plans', 'customers'), ('26 employees', 'employees')], 1)]
        text = 'Both figures were checked but no independent source could be found to confirm them [C1, C2].'
        self.assertEqual(fix_check_tallies(text, checks),
                         'Both figures were checked but the public source could not be reached to confirm them [C1, C2].')
        self.assertEqual(fix_check_tallies('Checked, but the public source could not be reached [C4].',
                                           HARBORLINE_CHECKS),
                         'Checked, but no external evidence was found [C4].')
        out = check_summary('All two checked claims failed.', checks)
        self.assertIn('None could be confirmed or contradicted: the public source could not be reached', out)
        self.assertNotIn('in the sources reviewed', out)

    def test_zelda_advantage_is_stable_when_run_again(self):
        once = check_summary('The structured check of six claims found nothing.', HARBORLINE_CHECKS)
        self.assertEqual(check_summary(once, HARBORLINE_CHECKS), once)



class Fixture44ec979Tests(SimpleTestCase):
    """Fixture orders 7e186f22 (Harborline) and d53507d0 (Pallet) at 44ec979."""

    def test_zelda_advantage_summary_by_reference_is_rendered_from_the_records(self):
        text = ('The structured check surfaced that every material claim submitted for verification — revenue, MRR, '
                'customer count, employee headcount, and seed funding — returned no external evidence, making the '
                'entire operational and financial picture unconfirmed at the claim level [C1, C2, C3, C4, C5]; a '
                'plain summary of the deck would present these figures as stated facts.')
        out = check_summary(text, HARBORLINE_CHECKS)
        self.assertTrue(out.startswith('Zelda checked six claims from the deck against public sources:'), out)
        self.assertIn('market size of $3.2 billion [C6]', out)
        self.assertNotIn('every material claim', out)

    def test_control_one_check_named_in_passing_is_kept(self):
        text = 'The market size estimate [C6] rests on the company alone. A plain summary would miss that.'
        self.assertEqual(check_summary(text, HARBORLINE_CHECKS), text)

    def test_a_missing_line_gets_no_cash_premise_note(self):
        from .funding_fidelity import funding_facts, guard_funding_fidelity
        items = [item('S8', 'Raising $4.0 million seed on a SAFE', 'Funding'),
                 claim('C1', '$750,000 pre-seed, closed 2025', 'funding_raised')]
        facts = funding_facts(items, 'Pallet Ledger, Inc.')
        line = ('Missing: Audited financials, current cash on hand, burn rate, and independent confirmation of '
                'the revenue figures [C1, C2].')
        self.assertEqual(guard_funding_fidelity(line, facts), (line, []))
        # control: a premise outside a "Missing:" line keeps its note, without a stray "on hand"
        out, changes = guard_funding_fidelity('The $750,000 pre-seed [C1] leaves current cash on hand unclear.', facts)
        self.assertEqual(out, 'The $750,000 pre-seed [C1] leaves current cash on hand (which needs a dated cash '
                              'balance; none is in the evidence) unclear.')
        self.assertEqual(changes, ['cash_premise'])



class FixtureEeaffb6Tests(SimpleTestCase):
    """Fixture orders bfb2a6e9 (Pallet) and 4621d121 (Harborline) at eeaffb6."""

    PALLET = Fixture6fd7f35StructuralTests.PALLET + [item('S12', 'Gross margin: 71% for January–September 2026', 'Revenue')]
    HARBORLINE = Fixture6fd7f35StructuralTests.HARBORLINE + [
        item('S10', 'Gross margin: 64% for fiscal 2025', 'Revenue')]

    def test_nrr_keeps_its_trailing_window(self):
        for text, expected in (
                ('The deck reports 118% net revenue retention [S16] but provides no cohort data.',
                 'The deck reports 118% net revenue retention over the trailing 12 months [S16] but provides no cohort data.'),
                ('What is the basis for the 118% net revenue retention figure [S16]?',
                 'What is the basis for the 118% net revenue retention figure over the trailing 12 months [S16]?'),
                ('a deck-reported net revenue retention of 118%, with no breakdown.',
                 'a deck-reported net revenue retention of 118% over the trailing 12 months, with no breakdown.')):
            self.assertEqual(keep_trailing_windows(text, self.PALLET), expected)
        self.assertEqual(keep_trailing_windows('the mechanism underlying the 118% NRR figure.', self.PALLET),
                         'the mechanism underlying the 118% NRR figure over the trailing 12 months.')
        # it runs with the other evidence rules, on every section
        self.assertIn('118% net revenue retention over the trailing 12 months [S16]',
                      strip_unsupported_wording('Upside: 118% net revenue retention [S16].', self.PALLET))

    def test_churn_keeps_its_trailing_window_at_the_citation(self):
        self.assertEqual(keep_trailing_windows('a 1.4% monthly logo churn rate [S17].', self.HARBORLINE),
                         'a 1.4% monthly logo churn rate over the trailing 6 months [S17].')

    def test_controls_trailing_windows(self):
        # The memo's own wording of the window reads as a period (fixture order 4cc60a08).
        for text, expected in (('118% net revenue retention on a trailing 12-month basis [S16].',
                                '118% net revenue retention over the trailing 12 months [S16].'),
                               ('net revenue retention of 118% on a trailing 12 months, and 11 customers',
                                'net revenue retention of 118% over the trailing 12 months, and 11 customers'),
                               ('net revenue retention of 118% (trailing 12 months) [S16].',
                                'net revenue retention of 118% over the trailing 12 months [S16].')):
            self.assertEqual(keep_trailing_windows(text, self.PALLET), expected)
        for text in ('118% NRR over the trailing-12-month period [S16].',
                     'The company states “Net revenue retention: 118% (trailing 12 months)” [S16].',
                     'Gross margin of 71% for January–September 2026 [S12].'):
            self.assertEqual(keep_trailing_windows(text, self.PALLET), text)
        # a figure two items state is not attributed to either
        items = self.PALLET + [item('S30', 'Pilot conversion: 118%', 'Traction')]
        self.assertEqual(keep_trailing_windows('118% [S16].', items), '118% [S16].')
        once = keep_trailing_windows('118% net revenue retention [S16].', self.PALLET)
        self.assertEqual(keep_trailing_windows(once, self.PALLET), once)

    def test_an_unsupported_reading_becomes_a_question(self):
        upside = ('Disclosed: The company states 212 practices on paid plans [S5], $95,000 MRR as of August 31, 2026 '
                  '[S2], a 1.4% monthly logo churn rate [S17], and a 64% gross margin for fiscal 2025 [S10]; if taken '
                  'at face value, these figures imply a base from which scale is at least conceivable.\n'
                  'Missing: Independent verification of customer count.')
        out = reframe_unsupported_readings({'upside_scenario': upside, 'questions_for_management': '• Who is the CTO?'},
                                           self.HARBORLINE)
        self.assertEqual(out['upside_scenario'].split('\n')[0],
                         'Disclosed: The company states 212 practices on paid plans [S5], $95,000 MRR as of August 31, '
                         '2026 [S2], a 1.4% monthly logo churn rate [S17], and a 64% gross margin for fiscal 2025 [S10].')
        self.assertEqual(out['questions_for_management'].split('\n')[1],
                         "• What evidence beyond the deck's own figures [S5, S2, S17, S10] would support reading them "
                         "as a base from which scale is conceivable?")
        again = reframe_unsupported_readings(out, self.HARBORLINE)
        self.assertEqual(again, out)

    def test_controls_supported_readings_stay(self):
        for text in ('Disclosed: 212 practices [S5] at $299 per practice per month [S8]; these figures imply '
                     'approximately $63,388 in subscription MRR.',
                     'Disclosed: these figures show 212 dental practices on paid plans [S5].',
                     'Disclosed: MRR of $95,000 [S2]. A reviewer could ask whether these figures imply scale.'):
            sections = {'upside_scenario': text, 'questions_for_management': '- Q?'}
            self.assertEqual(reframe_unsupported_readings(sections, self.HARBORLINE), sections)


class Fixture8897ddaTests(SimpleTestCase):
    """Fixture orders 4cc60a08 (Pallet) and 0a7ffdfa (Brindle Bay, a prose deck) at 8897dda."""

    PALLET = PALLET_CHECKS + [
        item('S2', 'Annual recurring revenue (ARR): $840,000 as of September 30, 2026', 'Revenue'),
        item('S6', '11 paying customers across 23 warehouse sites', 'Traction'),
        item('S12', 'Gross margin: 71% for January–September 2026', 'Revenue'),
        item('S16', 'Net revenue retention: 118% (trailing 12 months)', 'Traction')]
    BRINDLE = [
        claim('C1', 'Net revenue for calendar 2025 was $1.1 million', 'revenue'),
        claim('C2', 'Net revenue for the same quarter was $410,000.', 'revenue'),
        item('S1', 'Net revenue for the same quarter was $410,000.', 'Revenue'),
        item('S2', 'Net revenue for calendar 2025 was $1.1 million', 'Revenue'),
        item('S3', 'We take an 18% commission on every booked session', 'Revenue'),
        item('S4', 'Gross bookings reached $2.4 million in Q3 2026 (July through September). Net revenue for the '
                   'same quarter was $410,000.', 'Bookings'),
        item('S5', 'We have served 9,800 students since launch', 'Reach'),
        item('S6', '1,340 tutors were active on the platform as of October 1, 2026.', 'Supply'),
        item('S7', 'We signed our first two school-district contracts in 2026.', 'Contracts'),
        item('S8', 'This deck does not include our current cash balance or monthly burn', 'Disclosure gaps'),
        item('S9', 'Tutor retention and student cohort data are not included in this deck', 'Disclosure gaps'),
        item('S10', 'Families in our pilot districts told us they wait an average of 19 days for a vetted math tutor',
             'Problem'),
        item('S11', 'About half of the round will go to district sales; the rest to tutor recruiting and product',
             'Funding'),
    ]
    UPSIDE = ('Disclosed: The company states ARR of $840,000 as of September 30, 2026, net revenue retention of 118% '
              'on a trailing 12 months, and 11 customers across 23 sites — implying customers are adding sites after '
              'initial deployment [S2][S16][S6].')

    def test_a_site_count_does_not_establish_expansion_in_a_dash_led_clause(self):
        out = keep_trailing_windows(strip_unsupported_inferences(self.UPSIDE, self.PALLET), self.PALLET)
        self.assertEqual(out, 'Disclosed: The company states ARR of $840,000 as of September 30, 2026, net revenue '
                              'retention of 118% over the trailing 12 months, and 11 customers across 23 sites '
                              '[S2][S16][S6].')

    def test_control_a_dash_led_clause_the_cited_item_states_is_kept(self):
        text = 'The company states 23 warehouse sites — showing 11 paying customers [S6].'
        self.assertEqual(strip_unsupported_inferences(text, self.PALLET), text)

    def test_the_whole_report_summary_counts_all_seven_checks(self):
        model = ('The structured check revealed that every material financial and operating claim in the deck — ARR, '
                 'period revenues, customer count, employee count, and prior funding amount — was checked against '
                 'external sources and in each case no external evidence could be located [C1][C2][C3][C4][C5][C6]. '
                 'A plain AI summary of the deck would have reported these figures as stated facts.')
        out = check_summary(model, self.PALLET)
        self.assertTrue(out.startswith('Zelda checked seven claims from the deck against public sources:'), out)
        self.assertIn('market size of $4.1 billion [C7]', out)
        self.assertNotIn('every material', out)
        self.assertIn('A plain AI summary of the deck would have reported these figures as stated facts.', out)

    def test_control_a_valid_subset_statement_is_kept(self):
        subset = 'Two of the seven checked claims are revenue figures for named periods [C4, C5].'
        text = f'Zelda checked seven claims from the deck against public sources. {subset}'
        self.assertIn(subset, check_summary(f'{subset} Every claim in the deck was checked [C1, C2].', self.PALLET))
        self.assertEqual(check_summary(subset, self.PALLET), subset)
        self.assertIn(subset, text)

    def test_an_uncited_attributed_figure_gets_its_slide_4_record(self):
        text = ('Growth in revenue is therefore a function of both the number of active sites and the number of sites '
                'per customer; the company states 11 customers across 23 warehouse sites.')
        self.assertEqual(cite_stated_figures(text, self.PALLET), text[:-1] + ' [S6].')

    def test_controls_uncited_figures(self):
        for text in ('The company states 11 customers across 23 warehouse sites [C2].',   # already cited
                     'Revenue is reported as $560,000.',                                 # not attributed to the deck
                     'The company states 40 sites.'):                                    # no record states it
            self.assertEqual(cite_stated_figures(text, self.PALLET), text)

    def test_not_disclosed_is_narrowed_when_coverage_is_incomplete(self):
        for text, expected in (
                ('• Customer acquisition cost: Not disclosed in pitch deck.',
                 '• Customer acquisition cost: Not found in the statements extracted from the deck.'),
                ('Churn rate is not disclosed in the deck.',
                 'Churn rate is not found in the statements extracted from the deck.'),
                ('No problem statement appears in the deck.',
                 'No problem statement was found in the statements extracted from the deck.'),
                ('The deck does not disclose customer acquisition cost.',
                 'The statements extracted from the deck do not include customer acquisition cost.')):
            self.assertEqual(narrow_absences(text, self.BRINDLE, complete=False), expected)
            self.assertEqual(narrow_absences(text, self.BRINDLE, complete=True), text)

    def test_a_gap_the_deck_declares_stays_not_disclosed_with_its_record(self):
        self.assertEqual(narrow_absences('Cash balance and monthly burn are not disclosed.', self.BRINDLE, False),
                         'Cash balance and monthly burn are not disclosed [S8].')
        self.assertEqual(narrow_absences('Tutor retention is not disclosed [S9].', self.BRINDLE, False),
                         'Tutor retention is not disclosed [S9].')

    def found(self, text, key='financial_analysis'):
        return [(p.kind, p.ref) for p in problems({key: text}, self.BRINDLE, datetime.date(2026, 12, 14))]

    def test_a_prose_deck_s_statements_are_not_called_undisclosed(self):
        self.assertIn(('false_gap', 'S11'), self.found('• Use of proceeds: Not disclosed.'))
        self.assertIn(('false_gap', 'S3'), self.found('• Pricing: Not disclosed.'))
        self.assertIn(('false_gap', 'S10'), self.found('No problem statement is disclosed.', 'problem_solution'))
        self.assertIn(('false_gap', 'S7'), self.found('The number of signed contracts is not disclosed.'))
        self.assertIn(('false_gap', 'S5'), self.found('• Customer count: Not disclosed.'))

    def test_control_a_paying_customer_gap_beside_students_served_is_true(self):
        self.assertEqual(self.found('The deck states 9,800 students served since launch [S5] but no paying-customer '
                                    'count is disclosed.'), [])

    def test_dated_revenue_is_not_called_undated(self):
        self.assertIn(('undated', 'C1'), self.found('The company reports net revenue of $1.1 million and $410,000 '
                                                    '[C1, C2], neither of which carries a stated date.'))

    def test_gross_bookings_are_not_revenue(self):
        self.assertIn(('conclusion', 'S4'), self.found('Revenue reached $2.4 million in Q3 2026 [S4].', 'executive_summary'))
        self.assertEqual(self.found('Gross bookings reached $2.4 million in Q3 2026, and net revenue for the same '
                                    'quarter was $410,000 [S4].', 'executive_summary'), [])


class FixtureCa16ca2Tests(SimpleTestCase):
    """Fixture orders 2779021f (Pallet), 448e84ec (Harborline), d922db4f (Fernway), 4db774d0 (Brindle) at ca16ca2."""

    PALLET = Fixture8897ddaTests.PALLET + [item('S13', '2025 net loss: $1.2 million', 'Financials')]
    BRINDLE = Fixture8897ddaTests.BRINDLE + [claim('C3', 'We employ 31 people full time', 'employees')]

    def test_a_universal_over_some_checks_says_how_many_and_cites_what_it_names(self):
        text = ('- Every key financial and operational metric — ARR, period revenue, customer count, employee count, and '
                'prior funding — was checked against external sources, and nothing could be concluded for any of them '
                '[C1, C2, C4, C5, C6]; the entire quantitative case rests on deck-reported figures alone.')
        self.assertEqual(fix_check_tallies(text, self.PALLET),
                         '- Every key financial and operational metric (six of the seven checked claims) — ARR, period '
                         'revenue, customer count, employee count, and prior funding — was checked against external '
                         'sources, and nothing could be concluded for any of them [C1, C2, C3, C4, C5, C6]; the entire '
                         'quantitative case rests on deck-reported figures alone.')

    def test_controls_universal_qualifier(self):
        for text in ('All seven checked claims were checked [C1, C2, C3, C4, C5, C6, C7].',
                     'Two of the seven checked claims are revenue [C4, C5].',
                     'This would allow independent assessment of every financial claim that rests on the deck '
                     '[C4, C5, C6, S12, S13].'):
            self.assertEqual(fix_check_tallies(text, self.PALLET), text)
        once = fix_check_tallies('All financial figures were checked and nothing could be concluded [C4, C5, C6].',
                                 self.PALLET)
        self.assertIn('(three of the seven checked claims)', once)
        self.assertEqual(fix_check_tallies(once, self.PALLET), once)

    def test_an_unreferenced_whole_report_summary_is_rebuilt_from_the_records(self):
        model = ('The structured check of each claim against external sources surfaced that every material figure in '
                 'the deck — customer count, MRR, fiscal 2025 revenue, and the seed round — was checked and returned no '
                 'external evidence, leaving all metrics solely deck-reported.')
        out = check_summary(model, HARBORLINE_CHECKS)
        self.assertTrue(out.startswith('Zelda checked six claims from the deck against public sources:'), out)
        self.assertIn('employee count of 26 [C3]', out)

    def test_checked_claims_are_not_called_unchecked(self):
        text = ('Neither the revenue figures nor the headcount claim could be checked against an external source '
                '[C1, C2, C3].')
        self.assertEqual(fix_check_tallies(text, self.BRINDLE),
                         'Neither the revenue figures nor the headcount claim could be confirmed by an external source '
                         '(no external evidence was found) [C1, C2, C3].')

    def test_an_unchecked_figure_named_beside_check_outcomes_is_a_problem(self):
        risk = ('1. No external evidence could establish any of the financial figures (ARR, revenue, net loss, '
                'customer count, prior funding).')
        found = problems({'risk_assessment': risk}, self.PALLET, datetime.date(2026, 12, 14))
        self.assertIn('checked', [p.kind for p in found])

    def test_a_missing_item_is_not_an_inference(self):
        text = ('Missing: evidence that the net revenue retention figure [S16] is consistent with expansion within '
                'existing accounts.')
        self.assertEqual(strip_unsupported_inferences(text, self.PALLET), text)

    def test_a_removed_clause_keeps_only_references_the_facts_lacked(self):
        items = [item('S5', 'Raising a seed round to scale manufacturing and sales', 'Funding'),
                 item('S7', 'Target hardware cost under $40 per sensor', 'Product')]
        text = ('The company states the seed round is intended to scale manufacturing and sales [S5], suggesting '
                'margins will improve at volume [S7].')
        self.assertEqual(strip_unsupported_inferences(text, items),
                         'The company states the seed round is intended to scale manufacturing and sales [S5].')

    def test_narrowing_is_grammatical_and_idempotent(self):
        for text, expected in (
                ('No risk disclosures appear in the deck.',
                 'No risk disclosures were found in the statements extracted from the deck.'),
                ('This means the company has not disclosed its own view of material risks.',
                 'This means the statements extracted from the deck do not include the company\'s own view of '
                 'material risks.')):
            once = narrow_absences(text, self.BRINDLE, complete=False)
            self.assertEqual(once, expected)
            self.assertEqual(narrow_absences(once, self.BRINDLE, complete=False), once)

    def test_readiness_credits_students_served_contracts_and_a_past_seed(self):
        from types import SimpleNamespace
        from .memo_readiness import calculate
        items = self.BRINDLE + [item('S4', '$2.0 million seed in 2025, led by Cedar Hollow Angels', 'Funding'),
                                item('S5x', 'raising $5 million in a Series A', 'Funding')]
        lines = {l.label: l for l in calculate(SimpleNamespace(items=items)).lines}
        self.assertEqual(set(lines['Customer or usage count'].refs), {'S5', 'S7'})
        self.assertEqual(lines['Capital already raised'].refs, ('S4',))


class Fixture7e09efcTests(SimpleTestCase):
    """Fixture orders aee050d0 (Brindle Bay) and 12f804c2 (Fernway) at 7e09efc."""

    S6 = item('S6', 'We take an 18% commission on every booked session', 'Revenue')
    S9 = item('S9', 'Gross bookings reached $2.4 million in Q3 2026 (July through September). Net revenue for the '
                    'same quarter was $410,000.', 'Bookings')
    ITEMS = [claim('C1', 'We employ 31 people full time', 'employees'),
             claim('C2', 'Net revenue for calendar 2025 was $1.1 million', 'revenue'),
             claim('C3', 'Net revenue for the same quarter was $410,000.', 'revenue'), S6, S9,
             item('S13', 'This deck does not include our current cash balance or monthly burn', 'Disclosure gaps')]
    ADVANTAGE = ('The cross-check process flagged that the implied take-rate derived from the deck\'s own Q3 2026 '
                 'gross bookings ($2.4 million) and net revenue ($410,000) figures [S9] does not align with the '
                 'stated 18% commission rate [S6]—a discrepancy a plain AI summary reading those figures separately '
                 'would not surface. Zelda checked three claims.')
    QUESTION = ('- The deck states gross bookings of $2.4 million and net revenue of $410,000 for Q3 2026 [S9], yet the '
                'stated commission is 18% [S6]—what accounts for the difference between the implied take rate and the '
                'stated commission structure?')

    def _with(self, items, **outcomes):
        out = []
        for i in items:
            if i.ref in outcomes:
                status, reason = outcomes[i.ref]
                i = GroundedItem(ref=i.ref, kind=i.kind, category=i.category, statement=i.statement, status=status,
                                 sources=i.sources, reason=reason)
            out.append(i)
        return out

    def test_a_computed_take_rate_gap_becomes_a_reconciliation_question(self):
        out = reframe_unreconciled_comparisons({'zelda_advantage': self.ADVANTAGE,
                                                'questions_for_management': self.QUESTION}, self.ITEMS)
        self.assertEqual(out['zelda_advantage'], 'Zelda checked three claims.')
        self.assertEqual(out['questions_for_management'],
                         '- The deck states \u201cWe take an 18% commission on every booked session\u201d [S6]; '
                         '\u201cGross bookings reached $2.4 million in Q3 2026 (July through September). Net revenue '
                         'for the same quarter was $410,000\u201d [S9]. Do these figures share the same period, scope '
                         'and accounting basis, and how does management reconcile them before any comparison is '
                         'drawn?')

    def test_a_discrepancy_with_comparable_evidence_stands(self):
        a = item('S20', 'Net revenue for Q3 2026: $450,000', 'Revenue')
        b = item('S21', 'Net revenue for Q3 2026 was $410,000', 'Revenue')
        text = 'The deck\'s Q3 2026 net revenue of $450,000 [S20] is inconsistent with the $410,000 stated for Q3 2026 [S21].'
        out = reframe_unreconciled_comparisons({'risk_assessment': text}, self.ITEMS + [a, b])
        self.assertEqual(out['risk_assessment'], text)
        self.assertNotIn('questions_for_management', out)

    def test_a_discrepancy_a_conflicting_check_records_stands(self):
        items = self._with(self.ITEMS, C1=('CONTRADICTED', ''))
        text = 'The deck\'s 31 full-time employees conflicts with the 12 employees a public source lists [C1].'
        self.assertEqual(reframe_unreconciled_comparisons({'risk_assessment': text}, items)['risk_assessment'], text)

    def test_controls_no_discrepancy_asserted(self):
        for text in ('No discrepancy between the figures was found [S6, S9].',
                     'If the gap between $2.4 million and $410,000 [S9] is inconsistent with 18% [S6], margins differ.',
                     'A reviewer could ask whether the $410,000 and $2.4 million [S9] reconcile with 18% [S6].',
                     'The gap between $2.4 million gross bookings and $410,000 net revenue in Q3 2026 is unexplained '
                     '[S9].'):
            self.assertEqual(reframe_unreconciled_comparisons({'downside_scenario': text}, self.ITEMS)
                             ['downside_scenario'], text)

    def test_checked_with_no_evidence_is_not_called_unchecked(self):
        text = ('Disclosed: Revenue figures are unchecked by external sources [C2, C3]; cash balance and burn are '
                'explicitly omitted [S13].')
        self.assertEqual(fix_check_tallies(text, self.ITEMS),
                         'Disclosed: Revenue figures were checked against external sources; no external evidence was '
                         'found [C2, C3]; cash balance and burn are explicitly omitted [S13].')

    def test_a_source_outage_stays_distinct(self):
        items = self._with(self.ITEMS, C2=('INSUFFICIENT', 'source_unavailable'),
                           C3=('INSUFFICIENT', 'source_unavailable'))
        self.assertEqual(fix_check_tallies('Revenue figures are unchecked by external sources [C2, C3].', items),
                         'Revenue figures were checked, but the public source could not be reached [C2, C3].')

    def test_unchecked_stays_for_a_figure_never_checked(self):
        for text in ('The 18% commission [S6] is unchecked by external sources.',
                     'Revenue is generated through an 18% commission [S6] (deck-reported; this figure was not checked '
                     'against an external source).'):
            self.assertEqual(fix_check_tallies(text, self.ITEMS), text)

    def test_mixed_outcomes_say_only_that_the_checks_ran(self):
        items = self._with(self.ITEMS, C2=('INSUFFICIENT', 'source_unavailable'))
        self.assertEqual(fix_check_tallies('Revenue figures are unchecked [C2, C3].', items),
                         'Revenue figures were checked against external sources [C2, C3].')

    def test_no_full_stop_before_a_check_reference(self):
        out = check_summary('Every claim was checked [C1, C2, C3].', self.ITEMS)
        self.assertIn('revenue of $410,000 [C3].', out)
        self.assertNotIn('$410,000. [C3]', out)

    def test_a_function_word_does_not_move_a_citation(self):
        sentence = ('Revenue is generated through an 18% commission on every booked session, as the company states '
                    '[S6] (deck-reported; this figure was not checked against an external source).')
        found = problems({'business_model_analysis': sentence}, self.ITEMS, datetime.date(2026, 12, 14))
        self.assertNotIn('citation', [p.kind for p in found])

    def test_broad_risk_absence_is_narrowed_when_coverage_is_incomplete(self):
        items = [item('S5', 'Raising a seed round to scale manufacturing and sales', 'Funding')]
        text = ('5. No risk statement in the deck: The deck contains no discussion of risks, including '
                'manufacturing scale-up. No revenue data is found in the deck.')
        narrowed = ('5. No risk statement in the statements extracted from the deck: The statements extracted from '
                    'the deck contain no discussion of risks, including manufacturing scale-up. No revenue data is '
                    'found in the statements extracted from the deck.')
        self.assertEqual(narrow_absences(text, items, complete=False), narrowed)
        self.assertEqual(narrow_absences(narrowed, items, complete=False), narrowed)
        self.assertEqual(narrow_absences(text, items, complete=True), text)


class Fixture073e4daTests(SimpleTestCase):
    """Fixture order 6a6b6f0e (Brindle Bay) at 073e4da: the same comparison in other words."""

    ITEMS = Fixture7e09efcTests.ITEMS + [item('S1', 'Net revenue for the same quarter was $410,000.', 'Revenue')]
    EXPECTED = ('- The deck states \u201cWe take an 18% commission on every booked session\u201d [S6]; \u201cGross '
                'bookings reached $2.4 million in Q3 2026 (July through September). Net revenue for the same quarter '
                'was $410,000\u201d [S9]. Do these figures share the same period, scope and accounting basis, and how '
                'does management reconcile them before any comparison is drawn?')

    def test_each_wording_of_the_comparison_becomes_one_question(self):
        sections = {
            'zelda_advantage': 'The evidence pass identified that the arithmetic implied by the stated 18% commission '
                               'rate [S6] applied to Q3 2026 gross bookings of $2.4 million [S9] yields approximately '
                               '$432,000—a figure that does not precisely match the stated net revenue of $410,000 for '
                               'the same quarter [S1, C3]. Zelda checked three claims.',
            'open_concerns': '• The gap between Q3 2026 gross bookings of $2.4 million and net revenue of $410,000 [S9] '
                             'is not reconciled in the deck; the stated 18% commission [S6] does not fully account for '
                             'the difference, and no explanation is provided.\n• Cash is absent [S13].',
            'risk_assessment': '1. Cash is absent [S13].\n2. The relationship between gross bookings of $2.4 million '
                               'and net revenue of $410,000 in Q3 2026 [S9] implies a substantial gap; with only an 18% '
                               'commission model stated [S6], the arithmetic warrants clarification (18% of $2.4 '
                               'million would be approximately $432,000, close to but not exactly $410,000—no '
                               'explanation for the difference is provided).\n3. Retention is absent [S14].',
            'questions_for_management': '• How is net revenue of $410,000 reconciled with gross bookings of $2.4 '
                                        'million in Q3 2026 when the stated commission rate is 18% [S6, S9]—what '
                                        'accounts for the difference between the implied $432,000 and the reported '
                                        '$410,000?\n• What is the cash balance [S13]?',
        }
        out = reframe_unreconciled_comparisons(sections, self.ITEMS)
        self.assertEqual(out['zelda_advantage'], 'Zelda checked three claims.')
        self.assertEqual(out['open_concerns'], '• Cash is absent [S13].')
        self.assertEqual(out['risk_assessment'], '1. Cash is absent [S13].\n2. Retention is absent [S14].')
        self.assertEqual(out['questions_for_management'],
                         '• What is the cash balance [S13]?\n' + self.EXPECTED.replace('- ', '• ', 1))

    def test_controls_not_exactly_without_a_computed_figure(self):
        for text in ('The $2.4 million in gross bookings [S9] is not exactly comparable to the 18% commission [S6].',
                     'Revenue of $410,000 [S9] is not fully explained by the deck [S6].',
                     'The gap between gross bookings and net revenue is unexplained [S9].'):
            self.assertEqual(reframe_unreconciled_comparisons({'risk_assessment': text}, self.ITEMS)
                             ['risk_assessment'], text)


    def test_an_advantage_that_was_only_the_comparison_reports_the_recorded_checks(self):
        text = ('The evidence pass identified that the stated 18% commission rate [S6] applied to Q3 2026 gross bookings '
                'of $2.4 million [S9] yields approximately $432,000—a figure that does not precisely match the stated '
                'net revenue of $410,000 [S1, C3].')
        out = reframe_unreconciled_comparisons({'zelda_advantage': text}, self.ITEMS)['zelda_advantage']
        self.assertTrue(out.startswith('Zelda checked three claims from the deck against public sources: employee '
                                       'count of 31 [C1], revenue of $1.1 million [C2], revenue of $410,000 [C3].'), out)
        none = [i for i in self.ITEMS if i.kind != 'claim']
        self.assertEqual(reframe_unreconciled_comparisons({'zelda_advantage': text}, none)['zelda_advantage'],
                         'No claims were submitted for external checking in this document.')


class Fixture5590e26Tests(SimpleTestCase):
    """Fixture orders f61ed9f2 (Brindle), cc33a860 (Pallet), 2fe2005b (Harborline) at 5590e26."""

    BRINDLE = Fixture073e4daTests.ITEMS
    PALLET = [item('S2', 'Annual recurring revenue (ARR): $840,000 as of September 30, 2026', 'Revenue'),
              item('S3', '2025 revenue: $310,000', 'Revenue'),
              item('S4', 'Revenue, January–September 2026: $560,000', 'Revenue'),
              item('S6', '11 paying customers across 23 warehouse sites', 'Traction'),
              item('S10', 'Annual subscription: $6,000 per warehouse site per year', 'Revenue'),
              item('S12', 'Gross margin, January–September 2026: 71%', 'Financials'),
              item('S13', '2025 net loss: $1.2 million', 'Financials'),
              claim('C4', 'Revenue, January–September 2026: $560,000', 'revenue')]

    def test_an_implied_rate_with_one_figure_is_still_a_comparison(self):
        sections = {'zelda_advantage': 'The pass also flagged that the implied effective take-rate from the stated gross '
                                       'bookings and net revenue figures for Q3 2026 is inconsistent with the stated '
                                       '18% commission rate [S6, S9], a reconciliation gap.',
                    'open_concerns': '• The gap is unexplained [S9, S6]; the implied effective take-rate is well below '
                                     '18%, and no reconciliation is given.'}
        out = reframe_unreconciled_comparisons(sections, self.BRINDLE)
        self.assertTrue(out['zelda_advantage'].startswith('Zelda checked three claims'), out['zelda_advantage'])
        self.assertEqual(out['open_concerns'], '')
        self.assertIn('Do these figures share the same period, scope and accounting basis',
                      out['questions_for_management'])

    def test_a_computed_figure_set_against_a_stated_one_is_a_question(self):
        text = ('• The company states 23 warehouse sites at a stated annual subscription of $6,000 per site [S6][S10], '
                'which would imply approximately $138,000 in annualized subscription revenue from those sites, yet the '
                'company states $840,000 ARR as of September 30, 2026 [S2] — the basis requires clarification.')
        out = reframe_unreconciled_comparisons({'open_concerns': text}, self.PALLET)
        self.assertEqual(out['open_concerns'], '')
        self.assertIn('[S6]', out['questions_for_management'])
        self.assertIn('[S10]', out['questions_for_management'])
        self.assertIn('[S2]', out['questions_for_management'])

    def test_controls_arithmetic_without_a_contrast_stays(self):
        for text in ('The company states 11 paying customers across 23 sites [S6], implying an average of approximately '
                     'two sites per customer.',
                     'The company states 23 sites at $6,000 per site per year [S6][S10], which would imply '
                     'approximately $138,000 in annual subscription revenue.'):
            self.assertEqual(reframe_unreconciled_comparisons({'business_model_analysis': text}, self.PALLET)
                             ['business_model_analysis'], text)

    def test_growth_a_shorter_period_does_not_establish_is_two_figures(self):
        brindle = [item('S2', 'Net revenue for calendar 2025 was $1.1 million', 'Revenue'),
                   item('S9', 'Net revenue for Q3 2026 (July through September) was $410,000', 'Revenue')]
        text = ('Disclosed: The company states net revenue growth from $1.1 million in calendar 2025 to $410,000 in '
                'Q3 2026 [S2, S9].')
        self.assertEqual(strip_unsupported_wording(text, brindle),
                         'Disclosed: The company states net revenue of $1.1 million in calendar 2025 and $410,000 in '
                         'Q3 2026 [S2, S9].')
        # More revenue in less time is still a comparison across unequal periods (fixture order 22f96ee4): the two
        # figures stay with their periods and no growth is read off them.
        more_in_less = ('Disclosed: The company states revenue growth from a deck-reported $310,000 in 2025 to $560,000 '
                        'in the first nine months of 2026 [S3][S4].')
        self.assertEqual(strip_unsupported_wording(more_in_less, self.PALLET),
                         'Disclosed: The company states revenue of a deck-reported $310,000 in 2025 and $560,000 in the '
                         'first nine months of 2026 [S3][S4].')

    def test_not_independently_checked_is_not_called_checked(self):
        text = '3. Gross margin and net loss figures are deck-reported and were not independently checked [S12][S13].'
        found = problems({'risk_assessment': text}, self.PALLET, datetime.date(2026, 12, 14))
        self.assertNotIn('checked', [p.kind for p in found])
        wrong = '3. Gross margin and net loss were checked but nothing could be concluded [S12][S13].'
        self.assertIn('checked', [p.kind for p in problems({'risk_assessment': wrong}, self.PALLET,
                                                           datetime.date(2026, 12, 14))])


class Fixture729511aTests(SimpleTestCase):
    """Fixture orders 2b2d0e9a (Brindle), 200a34c4 (Harborline), abd1927d (Pallet) at 729511a."""

    BRINDLE = Fixture073e4daTests.ITEMS + [
        item('S2', 'Net revenue for calendar 2025 was $1.1 million', 'Revenue'),
        item('S10', 'We have served 9,800 students since launch', 'Reach'),
        item('S11', '1,340 tutors were active on the platform as of October 1, 2026.', 'Supply'),
        item('S12', 'We signed our first two school-district contracts in 2026.', 'Contracts')]
    QUESTION = ('- The deck states \u201cWe take an 18% commission on every booked session\u201d [S6]; \u201cGross bookings '
                'reached $2.4 million in Q3 2026 (July through September). Net revenue for the same quarter was '
                '$410,000\u201d [S9]. Do these figures share the same period, scope and accounting basis, and how does '
                'management reconcile them before any comparison is drawn?')
    BASE = ('Disclosed: The company states net revenue of $1.1 million for calendar 2025 [S2] and $410,000 for Q3 2026 '
            '(July through September) [S9] on gross bookings of $2.4 million for that same quarter [S9], {} the stated '
            '18% commission model [S6]; 1,340 active tutors as of October 1, 2026 [S11].')

    def test_consistent_with_an_unestablished_rate_keeps_the_facts_and_asks(self):
        out = reframe_unreconciled_comparisons({'base_scenario': self.BASE.format('consistent with')}, self.BRINDLE)
        self.assertEqual(out['base_scenario'],
                         'Disclosed: The company states net revenue of $1.1 million for calendar 2025 [S2] and $410,000 '
                         'for Q3 2026 (July through September) [S9] on gross bookings of $2.4 million for that same '
                         'quarter [S9]; the deck separately states the 18% commission model [S6]; 1,340 active tutors as '
                         'of October 1, 2026 [S11].')
        self.assertEqual(out['questions_for_management'], self.QUESTION)

    def test_inconsistent_with_an_unestablished_rate_keeps_the_facts_and_asks(self):
        out = reframe_unreconciled_comparisons({'base_scenario': self.BASE.format('inconsistent with')}, self.BRINDLE)
        self.assertIn('; the deck separately states the 18% commission model [S6];', out['base_scenario'])
        self.assertNotIn('consistent', out['base_scenario'])
        self.assertEqual(out['questions_for_management'], self.QUESTION)

    def test_a_comparison_whose_bases_are_established_stands(self):
        rate = item('S20', 'Take rate for Q3 2026: 17% of gross bookings', 'Revenue')
        for word in ('consistent with', 'inconsistent with'):
            text = self.BASE.format(word).replace('the stated 18% commission model [S6]',
                                                  'the stated Q3 2026 take rate of 17% of gross bookings [S20]')
            out = reframe_unreconciled_comparisons({'base_scenario': text}, self.BRINDLE + [rate])
            self.assertEqual(out['base_scenario'], text)
            self.assertNotIn('questions_for_management', out)

    def test_controls_no_rate_comparison(self):
        for text in ('The company states an 18% commission on every booked session [S6].',
                     'The company states gross bookings of $2.4 million and net revenue of $410,000 for Q3 2026 [S9]; '
                     'the company states an 18% commission [S6].',
                     'The 18% commission [S6] is consistent with the marketplace model the company describes.'):
            self.assertEqual(reframe_unreconciled_comparisons({'business_model_analysis': text}, self.BRINDLE)
                             ['business_model_analysis'], text)

    def test_students_served_is_not_a_customer_count(self):
        text = ('\u2022 Customer count: The company states it has served 9,800 students since launch; no date is given '
                'for this figure [S10].\n\u2022 Contracts: two signed in 2026 [S12].')
        self.assertEqual(relabel_usage_counts(text, self.BRINDLE),
                         '\u2022 Students served since launch: The company states it has served 9,800 students since '
                         'launch; no date is given for this figure [S10].\n\u2022 Contracts: two signed in 2026 [S12].')
        paying = item('S30', '212 dental practices on paid plans', 'Traction')
        kept = '\u2022 Customer count: The company states 212 dental practices on paid plans [S30].'
        self.assertEqual(relabel_usage_counts(kept, self.BRINDLE + [paying]), kept)
        both = '\u2022 Customer count: 9,800 students served [S10] and two district contracts [S12].'
        self.assertEqual(relabel_usage_counts(both, self.BRINDLE), both)

    def test_inline_check_references_stay_beside_their_claims(self):
        text = ('3. All key financial and operational figures are uncorroborated: Customer count [C2], revenue '
                '[C4, C5], employee count [C3], and prior funding [C1] were each checked but could not be confirmed due '
                'to absence of external evidence.')
        out = fix_check_tallies(text, HARBORLINE_CHECKS)
        self.assertIn('Customer count [C2], revenue [C4, C5], employee count [C3], and prior funding [C1]', out)
        self.assertIn('(five of the six checked claims)', out)

    def test_a_trailing_summary_group_still_gets_the_checks_it_names(self):
        text = ('- Every key financial and operational metric — ARR, period revenue, customer count, employee count, and '
                'prior funding — was checked against external sources, and nothing could be concluded for any of them '
                '[C1, C2, C4, C5, C6]; the entire quantitative case rests on deck-reported figures alone.')
        self.assertIn('[C1, C2, C3, C4, C5, C6];', fix_check_tallies(text, FixtureCa16ca2Tests.PALLET))

    def test_nrr_reads_over_the_trailing_12_months(self):
        items = [item('S16', 'Net revenue retention: 118% (trailing 12 months)', 'Traction')]
        for text in ('The company states 118% net revenue retention for the trailing 12 months [S16].',
                     'The company states 118% net revenue retention over the trailing 12 months [S16].'):
            self.assertEqual(strip_unsupported_wording(text, items),
                             'The company states 118% net revenue retention over the trailing 12 months [S16].')
        quoted = 'The company states \u201cNet revenue retention: 118% (trailing 12 months)\u201d [S16].'
        self.assertEqual(strip_unsupported_wording(quoted, items), quoted)


class Fixture37dd657Tests(SimpleTestCase):
    """Fixture order 47679f4c (Brindle Bay) at 37dd657."""

    ITEMS = Fixture729511aTests.BRINDLE + [
        item('S13', 'This deck does not include our current cash balance or monthly burn', 'Disclosure gaps'),
        item('S14', 'Tutor retention and student cohort data are not included in this deck', 'Disclosure gaps')]
    UPSIDE = ('Disclosed: The company states gross bookings of $2.4 million in Q3 2026 against calendar 2025 net revenue '
              'of $1.1 million [S9, S2]. It states 1,340 active tutors as of October 1, 2026 [S11].\nMissing: Gross '
              'margin and burn rate are not disclosed [S13, S14]; without these, the financial sustainability of the '
              'bookings growth cannot be assessed.')

    def test_a_quarter_of_bookings_and_a_year_of_revenue_stay_separate_cited_facts(self):
        self.assertEqual(strip_unsupported_wording(self.UPSIDE, self.ITEMS),
                         'Disclosed: The company states gross bookings of $2.4 million in Q3 2026 [S9] and calendar '
                         '2025 net revenue of $1.1 million [S2]. It states 1,340 active tutors as of October 1, 2026 '
                         '[S11].\nMissing: Gross margin and burn rate are not disclosed [S13, S14]; without these, the '
                         'financial sustainability of the stated bookings cannot be assessed.')

    def test_like_for_like_bookings_growth_stands(self):
        items = [item('S30', 'Gross bookings reached $2.0 million in Q2 2026', 'Bookings'),
                 item('S31', 'Gross bookings reached $2.4 million in Q3 2026', 'Bookings')]
        for text in ('The company states gross bookings of $2.4 million in Q3 2026 against $2.0 million in Q2 2026 '
                     '[S31, S30], and the bookings growth is stated by quarter.',
                     'Bookings growth from $2.0 million in Q2 2026 to $2.4 million in Q3 2026 [S30, S31].'):
            self.assertEqual(strip_unsupported_wording(text, items), text)

    def test_controls_a_net_loss_against_revenue_for_one_year_stays(self):
        items = [item('S13', '2025 net loss: $1.2 million', 'Financials'), item('S3', '2025 revenue: $310,000', 'Revenue')]
        text = 'The company states a 2025 net loss of $1.2 million against 2025 revenue of $310,000 [S13, S3].'
        self.assertEqual(strip_unsupported_wording(text, items), text)

    def test_a_false_traction_absence_goes_and_the_risk_gap_stays(self):
        text = ('4. The statements extracted from the deck do not include a traction statement or risk statement, as '
                'noted in this review gaps, leaving growth trajectory and identified business risks unaddressed in the '
                'materials reviewed.')
        self.assertEqual(strip_unsupported_wording(strip_process_wording(text), self.ITEMS),
                         '4. The statements extracted from the deck do not include a risk statement, leaving identified '
                         'business risks unaddressed in the materials reviewed.')

    def test_controls_traction_absence_without_traction_records_and_non_absence_mentions(self):
        bare = [item('S5', 'Raising a seed round to scale manufacturing and sales', 'Funding')]
        text = '4. The deck does not include a traction statement or risk statement, leaving traction unaddressed.'
        self.assertEqual(strip_unsupported_wording(text, bare), text)
        checked = ('Every checked financial and traction figure [C2, C3] returned no external evidence; the deck has no '
                   'risk statement.')
        self.assertEqual(strip_unsupported_wording(checked, self.ITEMS), checked)


class Fixture0bbd71bTests(SimpleTestCase):
    """Fixture orders 4cda0c46 (Brindle) and a8dc31f9 (Harborline) at 0bbd71b."""

    def test_any_adverb_before_match_is_still_a_comparison(self):
        text = ('The evidence pass identified that the implied take rate from stated Q3 2026 gross bookings of $2.4 '
                'million and net revenue of $410,000 [S9] is approximately 17%, which does not straightforwardly match '
                'the stated 18% commission [S6] without further reconciliation. Additionally, the pass confirmed that '
                'the revenue figures [C2, C3] were checked.')
        out = reframe_unreconciled_comparisons({'zelda_advantage': text}, Fixture729511aTests.BRINDLE)
        self.assertEqual(out['zelda_advantage'],
                         'Additionally, the pass confirmed that the revenue figures [C2, C3] were checked.')
        self.assertIn('Do these figures share the same period, scope and accounting basis',
                      out['questions_for_management'])

    def test_unchecked_as_an_adjective_takes_its_noun(self):
        text = ('Disclosed: All financial and traction figures are unchecked deck assertions [C1, C2, C4, C5]; the CTO is '
                'unnamed [S16].')
        self.assertEqual(fix_check_tallies(text, HARBORLINE_CHECKS),
                         'Disclosed: All financial and traction figures were checked against external sources; no '
                         'external evidence was found [C1, C2, C4, C5]; the CTO is unnamed [S16].')
        never = 'The 64% gross margin [S10] is an unchecked deck assertion.'
        self.assertEqual(fix_check_tallies(never, HARBORLINE_CHECKS), never)


class Fixture4127d41Tests(SimpleTestCase):
    """Fixture orders a7b4e6eb (Brindle) and eae50a85 (Pallet) at 4127d41."""

    BRINDLE = Fixture729511aTests.BRINDLE
    PALLET = PALLET_CHECKS + [item('S6', '11 paying customers across 23 warehouse sites', 'Traction'),
                              item('S12', 'Gross margin: 71% (January–September 2026)', 'Financials')]

    def test_full_year_to_a_quarter_with_a_citation_between_is_two_facts(self):
        text = ('Disclosed: The company states net revenue grew from $1.1 million for full-year 2025 [S2] to $410,000 in '
                'a single quarter (Q3 2026) [S9], and reports 1,340 active tutors [S11].')
        self.assertEqual(strip_unsupported_wording(text, self.BRINDLE),
                         'Disclosed: The company states net revenue of $1.1 million for full-year 2025 [S2] and $410,000 '
                         'in a single quarter (Q3 2026) [S9], and reports 1,340 active tutors [S11].')

    def test_same_basis_growth_with_citations_between_stands(self):
        items = [item('S30', 'Net revenue for Q2 2026 was $350,000', 'Revenue'),
                 item('S31', 'Net revenue for Q3 2026 was $410,000', 'Revenue')]
        text = 'The company states net revenue grew from $350,000 in Q2 2026 [S30] to $410,000 in Q3 2026 [S31].'
        self.assertEqual(strip_unsupported_wording(text, items), text)
        self.assertNotIn('conclusion', kinds('base_scenario', text, items))

    def test_bookings_to_revenue_is_not_growth(self):
        text = 'Gross bookings grew from $1.1 million in 2025 [S2] to $2.4 million in Q3 2026 [S9].'
        items = [item('S2', 'Gross bookings for calendar 2025 were $1.1 million', 'Bookings'),
                 item('S9', 'Net revenue for Q3 2026 was $2.4 million', 'Revenue')]
        self.assertEqual(strip_unsupported_wording(text, items),
                         'Gross bookings of $1.1 million in 2025 [S2] and $2.4 million in Q3 2026 [S9].')

    def test_named_checks_keep_their_references(self):
        for key, text in (
                ('risk_assessment', '1. Revenue, ARR, and customer count were checked against external sources and no '
                                    'external evidence was found to establish any of them [C2, C4, C5, C6]; gross '
                                    'margin and net loss are deck-reported figures [S12, S13] that were not checked.'),
                ('open_concerns', '- Revenue for two periods, ARR, and customer count were checked against external '
                                  'sources and no external evidence was found to establish any of them [C2, C4, C5, '
                                  'C6]; the pre-seed funding raised was checked with no external evidence found [C1].')):
            self.assertNotIn('stray_ref', kinds(key, text, self.PALLET), key)
            out, changes = apply_fallbacks({key: text}, self.PALLET, REPORT_DATE)
            self.assertIn('[C2, C4, C5, C6]', out[key])

    def test_control_an_unnamed_check_reference_still_goes(self):
        text = 'Customer count was checked and no external evidence was found [C2, C7].'
        self.assertIn('stray_ref', kinds('risk_assessment', text, self.PALLET))

    def test_mixed_recorded_outcomes_are_rendered_separately(self):
        checks = [claim('C2', '11 paying customers across 23 warehouse sites', 'customers'),
                  claim('C6', 'Annual recurring revenue (ARR): $840,000 as of September 30, 2026', 'revenue',
                        status='VERIFIED')]
        text = '1. ARR and customer count were checked and no external evidence was found [C2, C6].'
        out = fix_check_tallies(text, checks)
        self.assertTrue(out.startswith('1. Checked against public sources, with different results: '), out)
        self.assertIn('[C6]: corroborated by a public source', out)
        self.assertIn('[C2]: no external evidence was found', out)
        same = '1. ARR and customer count were checked and no external evidence was found [C2, C6].'
        self.assertEqual(fix_check_tallies(same, PALLET_CHECKS), same)

    def test_one_question_per_comparison_naming_its_figures(self):
        single = ('- The deck states \u201cWe take an 18% commission on every booked session\u201d [S6]. Do these '
                  'figures share the same period, scope and accounting basis, and how does management reconcile them '
                  'before any comparison is drawn?')
        other = '- What is the current cash balance [S13]?'
        qs = '\n'.join([other, Fixture729511aTests.QUESTION, single, Fixture729511aTests.QUESTION])
        out = reframe_unreconciled_comparisons({'questions_for_management': qs}, self.BRINDLE)
        self.assertEqual(out['questions_for_management'], '\n'.join([other, Fixture729511aTests.QUESTION]))


class Fixture1420632Tests(SimpleTestCase):
    """Fixture orders c42a7b35 (Brindle) and f27dcb62 (Pallet) at 1420632."""

    BRINDLE = Fixture729511aTests.BRINDLE
    CONCERN = ('\u2022 The gap between the deck-reported gross bookings of $2.4 million and net revenue of $410,000 for '
               'Q3 2026 [S9] implies a take rate close to but not exactly equal to the stated 18% commission [S6]; the '
               'reconciliation is not explained, and a consistency question arises as to whether other deductions '
               'account for the residual difference.')
    ADVANTAGE = ('Zelda checked three claims from the deck against public sources. Additionally, the Q3 2026 gross '
                 'bookings and net revenue figures [S9] imply a take rate close to but not exactly equal to the stated '
                 '18% commission [S6], a consistency point that warrants clarification.')

    def test_close_to_but_not_exactly_keeps_the_facts_and_asks_once(self):
        out = reframe_unreconciled_comparisons({'open_concerns': self.CONCERN, 'zelda_advantage': self.ADVANTAGE,
                                                'questions_for_management': '\u2022 What is the burn rate [S13]?'},
                                               self.BRINDLE)
        self.assertEqual(out['open_concerns'],
                         '\u2022 The deck states \u201cGross bookings reached $2.4 million in Q3 2026 (July through '
                         'September). Net revenue for the same quarter was $410,000\u201d [S9]; \u201cWe take an 18% '
                         'commission on every booked session\u201d [S6], and does not state how these figures relate.')
        self.assertEqual(out['zelda_advantage'], 'Zelda checked three claims from the deck against public sources.')
        questions = out['questions_for_management'].split('\n')
        self.assertEqual(len(questions), 2)
        self.assertIn('[S6]', questions[1])
        self.assertIn('[S9]', questions[1])
        for text in out.values():
            self.assertNotRegex(text, r'deduction|leakage|close to but|residual')
        # A second pass changes nothing.
        self.assertEqual(reframe_unreconciled_comparisons(out, self.BRINDLE), out)

    def test_same_basis_rate_comparison_stands(self):
        items = [item('S40', 'Our take rate on Q3 2026 gross bookings was 17%', 'Revenue'),
                 item('S41', 'Gross bookings reached $2.4 million in Q3 2026', 'Bookings')]
        text = ('Q3 2026 gross bookings of $2.4 million [S41] imply a take rate close to but not exactly equal to the '
                'stated 17% take rate on Q3 2026 gross bookings [S40].')
        out = reframe_unreconciled_comparisons({'open_concerns': text}, items)
        self.assertEqual(out['open_concerns'], text)
        self.assertNotIn('questions_for_management', out)

    PALLET = PALLET_CHECKS + [item('S3', '2025 revenue: $310,000', 'Revenue'),
                              item('S4', 'January–September 2026 revenue: $560,000', 'Revenue'),
                              item('S12', 'Gross margin: 71% (January–September 2026)', 'Financials')]
    PICTURE = ('Audited or CPA-reviewed financial statements for 2025 and the January–September 2026 period would '
               'independently establish or challenge the revenue, net loss, and gross margin figures the deck reports '
               'as deck-reported, which are currently the foundation of the entire financial narrative and remain '
               'uncorroborated.')

    def test_proposed_diligence_is_not_completed_verification(self):
        self.assertNotIn('checked', kinds('what_would_change_the_picture', self.PICTURE, self.PALLET))
        out, changes = apply_fallbacks({'what_would_change_the_picture': self.PICTURE}, self.PALLET, REPORT_DATE)
        self.assertIn('would independently establish or challenge', out['what_would_change_the_picture'])

    def test_control_an_audit_that_already_confirmed_is_rejected(self):
        text = ('An audit already confirmed the revenue, net loss, and gross margin figures for 2025 and '
                'January–September 2026 [S3, S13, S12].')
        self.assertIn('checked', kinds('what_would_change_the_picture', text, self.PALLET))
        out, changes = apply_fallbacks({'what_would_change_the_picture': text}, self.PALLET, REPORT_DATE)
        self.assertNotIn('already confirmed', out['what_would_change_the_picture'])


class Fixture6fe9c1aTests(SimpleTestCase):
    """Fixture orders 92d3c8b4 (Harborline) and 87f3f4ff (Brindle) at 6fe9c1a."""

    HARBORLINE = HARBORLINE_CHECKS + [item('S3', 'Fiscal 2025 revenue: $890,000', 'Revenue'),
                                      item('S10', 'Gross margin: 64% (fiscal 2025)', 'Financials'),
                                      item('S11', 'Net loss for fiscal 2025: $2.3 million', 'Financials')]
    PICTURE = ("Audited financial statements for fiscal 2025, combined with a confirmed current cash balance and burn "
               "rate, would allow independent assessment of whether the deck-reported revenue, gross margin, net loss, "
               "and cash figures [S3, S10, S11, S12, S13] reflect the company's actual financial position \u2014 MRR "
               "and fiscal 2025 revenue were checked against external sources but nothing could be concluded [C4, C5], "
               "and the remaining financial figures are deck-reported with no external check attempted.")

    def test_a_recommendation_dashed_to_completed_checks_is_two_sentences(self):
        self.assertNotIn('checked', kinds('what_would_change_the_picture', self.PICTURE, self.HARBORLINE))
        out = strip_unsupported_wording(self.PICTURE, self.HARBORLINE)
        self.assertEqual(out,
                         "Audited financial statements for fiscal 2025, combined with a confirmed current cash balance "
                         "and burn rate, would allow independent assessment of whether the deck-reported revenue, gross "
                         "margin, net loss, and cash figures [S3, S10, S11, S12, S13] reflect the company's actual "
                         "financial position. MRR and fiscal 2025 revenue were checked against external sources but "
                         "nothing could be concluded [C4, C5], and the remaining financial figures are deck-reported "
                         "with no external check attempted.")
        fixed, _ = apply_fallbacks({'what_would_change_the_picture': out}, self.HARBORLINE, REPORT_DATE)
        self.assertEqual(fixed['what_would_change_the_picture'], out)

    def test_control_a_dashed_claim_that_an_audit_confirmed_is_rejected(self):
        text = ('The figures are settled \u2014 an audit already confirmed the gross margin and net loss for fiscal 2025 '
                '[S10, S11].')
        self.assertIn('checked', kinds('what_would_change_the_picture', text, self.HARBORLINE))
        self.assertEqual(strip_unsupported_wording(text, self.HARBORLINE), text)

    BRINDLE = Fixture729511aTests.BRINDLE

    def test_a_figure_two_records_state_resolves_to_the_cited_record(self):
        text = ('Disclosed: The company states Q3 2026 net revenue of $410,000 against calendar 2025 net revenue of $1.1 '
                'million [S2, S9], states 1,340 active tutors as of October 1, 2026 [S11].')
        self.assertEqual(strip_unsupported_wording(text, self.BRINDLE),
                         'Disclosed: The company states Q3 2026 net revenue of $410,000 [S9] and calendar 2025 net '
                         'revenue of $1.1 million [S2], states 1,340 active tutors as of October 1, 2026 [S11].')

    def test_ambiguous_owners_still_give_standalone_facts(self):
        text = 'Q3 2026 net revenue of $410,000 against calendar 2025 net revenue of $1.1 million.'
        self.assertEqual(strip_unsupported_wording(text, self.BRINDLE),
                         'Q3 2026 net revenue of $410,000 and calendar 2025 net revenue of $1.1 million.')

    def test_control_like_for_like_against_stands(self):
        items = [item('S30', 'Net revenue for Q2 2026 was $350,000', 'Revenue'),
                 item('S31', 'Net revenue for Q3 2026 was $410,000', 'Revenue')]
        text = 'Q3 2026 net revenue of $410,000 against Q2 2026 net revenue of $350,000 [S31, S30].'
        self.assertEqual(strip_unsupported_wording(text, items), text)

    def test_since_launch_stays_cumulative(self):
        risk = ("4. The '9,800 students served since launch' figure [S10] lacks a launch date and a definition of "
                "'served,' making it impossible to interpret as an active, repeat, or cumulative user metric.")
        self.assertEqual(strip_unsupported_wording(risk, self.BRINDLE),
                         "4. The '9,800 students served since launch' figure [S10] lacks a launch date and a definition "
                         "of 'served,' making it impossible to interpret as an active or repeat user metric.")
        line = ('\u2022 Students served: The company states it has served 9,800 students since launch [S10]. The deck '
                'does not define whether this figure is cumulative or active, nor does it disclose a paying customer '
                'count.')
        self.assertEqual(strip_unsupported_wording(line, self.BRINDLE),
                         '\u2022 Students served: The company states it has served 9,800 students since launch [S10]. The '
                         'deck does not define whether this figure is active, nor does it disclose a paying customer '
                         'count.')

    def test_control_cumulative_stays_open_without_a_cumulative_record(self):
        items = [item('S20', '4,000 students used the platform', 'Reach')]
        text = 'The 4,000 students figure [S20] is not defined as active, repeat, or cumulative.'
        self.assertEqual(strip_unsupported_wording(text, items), text)


class Fixture982209aTests(SimpleTestCase):
    """Fixture orders 9189f100 (Harborline), a665a73e (Brindle) and 6a0f2931 (Pallet) at 982209a."""

    HARBORLINE = HARBORLINE_CHECKS + [item('S1', '$3.2 billion addressable market (company estimate)', 'Market'),
                                      item('S16', 'Co-founder & CTO: name to be announced', 'Team')]
    BRINDLE = Fixture729511aTests.BRINDLE + [
        item('S14', 'Tutor retention and student cohort data are not included in this deck', 'Disclosure gaps')]
    DAY = datetime.date(2026, 12, 15)

    def test_a_later_clause_does_not_change_an_earlier_count(self):
        text = ('Disclosed: All financial metrics were checked and no external evidence could confirm them [C1, C2, C4, '
                'C5]; the CTO is unnamed [S16]; the market size is a company estimate with no independent source '
                '[S1, C6].')
        out = fix_check_tallies(text, self.HARBORLINE)
        self.assertIn('All financial metrics (four of the six checked claims) were checked', out)
        self.assertIn('[C1, C2, C4, C5]; the CTO is unnamed [S16]', out)
        self.assertIn('[S1, C6].', out)
        self.assertNotIn('five of the six', out)

    def test_disclosure_gaps_are_not_a_verification_count(self):
        text = ('Audited financial statements covering at least the most recent completed year, including gross '
                'margin, cash balance as of a stated date, and monthly burn rate, would most change what is known, as '
                'the deck omits all three figures by its own acknowledgment [S13] and no external source was available '
                'to assess the revenue claims [C2, C3].')
        self.assertEqual(fix_check_tallies(text, self.BRINDLE), text)

    def test_control_a_summary_of_its_own_checks_is_still_counted(self):
        text = 'All key revenue figures were checked and nothing could be concluded [C2, C3].'
        self.assertIn('(two of the three checked claims)', fix_check_tallies(text, self.BRINDLE))

    def test_no_trajectory_between_a_year_and_a_quarter(self):
        text = ('Missing: Gross margin, customer acquisition cost, cohort retention, and the revenue contribution of '
                'district contracts are not disclosed, so whether the implied quarterly trajectory reflects durable '
                'unit economics cannot be assessed from the available material [S14].')
        self.assertEqual(strip_unsupported_wording(text, self.BRINDLE),
                         'Missing: Gross margin, customer acquisition cost, cohort retention, and the revenue '
                         'contribution of district contracts are not disclosed, so whether the stated revenue reflects '
                         'durable unit economics cannot be assessed from the available material [S14].')

    def test_trend_stands_when_stated_or_like_for_like(self):
        text = 'Whether the quarterly revenue trajectory continues is unknown [S30, S31].'
        quarters = [item('S30', 'Net revenue for Q2 2026 was $350,000', 'Revenue'),
                    item('S31', 'Net revenue for Q3 2026 was $410,000', 'Revenue')]
        self.assertEqual(strip_unsupported_wording(text, quarters), text)
        stated = [item('S32', 'Revenue grew 40% year over year in 2025', 'Revenue')]
        self.assertEqual(strip_unsupported_wording(text, stated), text)

    PALLET = PALLET_CHECKS + [item('S5', '9 full-time employees as of September 2026', 'Team'),
                              item('S4', 'January–September 2026 revenue: $560,000', 'Revenue'),
                              item('S20', 'Use of funds: 45% engineering, 35% sales and marketing, 20% working capital',
                                   'Funding')]

    def test_an_as_of_headcount_keeps_its_date(self):
        text = ('Disclosed: The company states January–September 2026 revenue of $560,000 [S4] and a 2025 net loss of '
                '$1.2 million [S13]; the company states 9 full-time employees as of September 2026 [S5]; and the '
                'company states plans to allocate 35% of seed proceeds to sales and marketing [S20].')
        found = problems({'base_scenario': text}, self.PALLET, self.DAY)
        self.assertNotIn('past_date', [p.kind for p in found])
        out, changes = apply_fallbacks({'base_scenario': text}, self.PALLET, self.DAY)
        self.assertIn('9 full-time employees as of September 2026 [S5]', out['base_scenario'])
        self.assertNotIn('took place', out['base_scenario'])

    def test_control_a_past_due_milestone_is_still_flagged(self):
        items = [item('S30', 'We plan to launch district pilots in September 2026', 'Milestones')]
        text = 'The company plans to launch district pilots in September 2026 [S30].'
        self.assertIn('past_date', [p.kind for p in problems({'base_scenario': text}, items, self.DAY)])


class Fixture55c330cTests(SimpleTestCase):
    """Fixture order dcdee771 (Brindle Bay) at 55c330c: What Would Change the Picture was emptied."""

    BRINDLE = [claim('C1', 'We employ 31 people full time', 'employees'),
               claim('C2', 'Net revenue for calendar 2025 was $1.1 million', 'revenue'),
               claim('C3', 'Net revenue for the same quarter was $410,000.', 'revenue'),
               item('S2', 'Net revenue for calendar 2025 was $1.1 million', 'Revenue'),
               item('S13', 'This deck does not include our current cash balance or monthly burn', 'Disclosure gaps'),
               item('S14', 'Tutor retention and student cohort data are not included in this deck', 'Disclosure gaps')]
    DAY = datetime.date(2026, 12, 15)
    SAVED = ("Audited or reviewed financial statements covering calendar 2025 and the first three quarters of 2026 "
             "would most change what is known, as the deck's core revenue claims remain uncorroborated [C2, C3] and "
             "gross margin, cash balance, and monthly burn are deck-reported figures that the company itself states "
             "are absent from the deck [S13].")

    def test_the_saved_recommendation_survives_the_repair_step(self):
        self.assertEqual(problems({'what_would_change_the_picture': self.SAVED}, self.BRINDLE, self.DAY), [])
        out, changes = apply_fallbacks({'what_would_change_the_picture': self.SAVED}, self.BRINDLE, self.DAY)
        self.assertEqual(changes, [])
        self.assertIn('Audited or reviewed financial statements covering calendar 2025 and the first three quarters '
                      'of 2026 would most change what is known', out['what_would_change_the_picture'])

    def test_checks_and_omitted_figures_render_apart(self):
        out = strip_unsupported_wording(self.SAVED, self.BRINDLE)
        self.assertEqual(out, "Audited or reviewed financial statements covering calendar 2025 and the first three "
                              "quarters of 2026 would most change what is known, as the deck's core revenue claims "
                              "remain uncorroborated [C2, C3]. The company states the deck does not include cash "
                              "balance or monthly burn [S13]; gross margin is not found in the statements extracted "
                              "from the deck.")
        self.assertEqual(problems({'what_would_change_the_picture': out}, self.BRINDLE, self.DAY), [])
        self.assertEqual(strip_unsupported_wording(out, self.BRINDLE), out)

    def test_control_an_unchecked_figure_called_checked_is_still_flagged(self):
        for text in ('Revenue, gross margin, and cash balance were checked but could not be confirmed [C2, C3].',
                     'We checked revenue [C2, C3], gross margin and monthly burn, and none could be confirmed.',
                     'The core revenue claims remain uncorroborated [C2, C3] and gross margin was checked as well.'):
            with self.subTest(text=text):
                self.assertIn('checked', [p.kind for p in problems({'risk_assessment': text}, self.BRINDLE, self.DAY)])


class Fixture9389f0fTests(SimpleTestCase):
    """Fixture order 390ea2dd (Brindle Bay) at 9389f0f: the 18% commission was applied to gross bookings, and three
    listed checks were counted as one."""

    BRINDLE = Fixture55c330cTests.BRINDLE + [
        item('S6', 'We take an 18% commission on every booked session', 'Business model'),
        item('S9', 'Gross bookings reached $2.4 million in Q3 2026 (July through September). Net revenue for the same '
                   'quarter was $410,000', 'Bookings')]
    DAY = datetime.date(2026, 12, 15)

    def reframe(self, key, text, items=None):
        return reframe_unreconciled_comparisons({key: text}, items or self.BRINDLE)

    def test_business_model_keeps_the_facts_without_a_commission_base(self):
        text = ('Revenue is generated through an 18% commission on every booked session [S6], applied to gross booking '
                'volume. The company states gross bookings of $2.4 million and net revenue of $410,000 in Q3 2026 [S9]; '
                'the deck does not explain the gap between those two figures in the context of the stated commission '
                'rate [S6].')
        self.assertEqual(self.reframe('business_model_analysis', text)['business_model_analysis'],
                         'Revenue is generated through an 18% commission on every booked session [S6]. The company '
                         'states gross bookings of $2.4 million and net revenue of $410,000 in Q3 2026 [S9]; the deck '
                         'does not explain how those two figures and the stated commission rate relate [S6].')

    def test_risk_and_open_concern_ask_how_the_figures_relate(self):
        risk = ('4. The company states gross bookings of $2.4 million in Q3 2026 and net revenue of $410,000 for the same '
                'quarter [S9], and separately states an 18% commission on every booked session [S6]; the deck does not '
                'explain why net revenue is below the amount that applying 18% to gross bookings would imply.')
        self.assertEqual(self.reframe('risk_assessment', risk)['risk_assessment'],
                         '4. The company states gross bookings of $2.4 million in Q3 2026 and net revenue of $410,000 '
                         'for the same quarter [S9], and separately states an 18% commission on every booked session '
                         '[S6]; the deck does not explain how net revenue, gross bookings and the stated 18% commission '
                         'relate.')
        concern = ('- The company states gross bookings of $2.4 million and net revenue of $410,000 for Q3 2026 [S9], '
                   'alongside a stated 18% commission on every booked session [S6]; the statements extracted from the '
                   'deck contain no explanation for why the net revenue figure differs from what applying that rate to '
                   'gross bookings would imply, and a clarification is needed.')
        out = self.reframe('open_concerns', concern)['open_concerns']
        self.assertIn('no explanation for how the net revenue figure, gross bookings and the stated commission relate, '
                      'and a clarification is needed.', out)
        self.assertEqual(problems({'open_concerns': out}, self.BRINDLE, self.DAY), [])

    def test_base_question_stays_a_neutral_question(self):
        text = ('A reviewer could ask: Can the company provide a dated cash balance, monthly burn rate, and an '
                'explanation of why net revenue of $410,000 is below the amount implied by applying 18% to gross '
                'bookings of $2.4 million [S6, S9, S13]?')
        out = self.reframe('base_scenario', text)['base_scenario']
        self.assertEqual(out, 'A reviewer could ask: Can the company provide a dated cash balance, monthly burn rate, '
                              'and an explanation of how net revenue of $410,000, gross bookings of $2.4 million and the '
                              'stated 18% commission relate [S6, S9, S13]?')
        self.assertEqual(problems({'base_scenario': out}, self.BRINDLE, self.DAY), [])

    def test_advantage_drops_the_numerical_gap_and_the_question_is_asked(self):
        text = ('Zelda checked three claims from the deck against public sources [C1, C2, C3]. Additionally, comparing '
                'the deck-reported 18% commission rate [S6] against the deck-reported Q3 2026 gross bookings and net '
                'revenue [S9] surfaces an internal numerical gap that the statements extracted from the deck do not '
                'address and that a plain summary reading would likely overlook.')
        out = reframe_unreconciled_comparisons({'zelda_advantage': text, 'questions_for_management': ''}, self.BRINDLE)
        self.assertEqual(out['zelda_advantage'], 'Zelda checked three claims from the deck against public sources '
                                                 '[C1, C2, C3].')
        self.assertIn('[S6]; “Gross bookings reached $2.4 million', out['questions_for_management'])
        self.assertIn('Do these figures share the same period, scope and accounting basis', out['questions_for_management'])

    def test_recommendation_sets_the_figures_out_without_reconciling_them(self):
        text = ('Audited or independently reviewed financial statements reconciling gross bookings [S9], the 18% '
                'commission rate [S6], and net revenue for calendar 2025 and Q3 2026 would transform the three '
                'unverifiable claims [C1, C2, C3] into confirmable or contradicted facts.')
        out = self.reframe('what_would_change_the_picture', text)['what_would_change_the_picture']
        self.assertEqual(out, 'Audited or independently reviewed financial statements setting out, on a stated period '
                              'and basis, gross bookings [S9], the 18% commission rate [S6], and net revenue for '
                              'calendar 2025 and Q3 2026 would transform the three unverifiable claims [C1, C2, C3] into '
                              'confirmable or contradicted facts.')

    def test_control_a_stated_base_and_matching_period_keep_the_comparison(self):
        items = [item('S30', 'In Q3 2026 we took an 18% commission on gross bookings', 'Business model'),
                 item('S31', 'Gross bookings reached $2.4 million in Q3 2026. Net revenue for Q3 2026 was $432,000',
                      'Bookings')]
        text = ('Revenue is an 18% commission [S30], applied to gross booking volume. The deck does not explain why net '
                'revenue is below the amount that applying 18% to gross bookings would imply [S30, S31].')
        self.assertEqual(self.reframe('business_model_analysis', text, items)['business_model_analysis'], text)

    def test_a_dashed_list_of_three_checks_counts_three(self):
        text = ('- All three checked claims — 2025 net revenue of $1.1 million [C2], Q3 2026 net revenue of $410,000 '
                '[C3], and 31 full-time employees [C1] — could not be confirmed or contradicted because no external '
                'evidence was found.')
        out = fix_check_tallies(text, self.BRINDLE)
        self.assertIn('All three checked claims — 2025 net revenue of $1.1 million [C2]', out)
        self.assertNotIn('One of the three', out)

    def test_control_a_stated_gap_about_bookings_is_still_a_false_gap(self):
        found = problems({'financial_analysis': '• Gross bookings: Not disclosed in pitch deck.'}, self.BRINDLE, self.DAY)
        self.assertIn('false_gap', [p.kind for p in found])


class Fixture8e304dbTests(SimpleTestCase):
    """Fixture orders 55c34f77 (Harborline) and 0f26f991 (Pallet) at 8e304db."""

    HARBORLINE = HARBORLINE_CHECKS + [item('S1', '$3.2 billion (company estimate)', 'Market'),
        item('S2', 'Monthly recurring revenue (MRR): $95,000 as of August 31, 2026', 'Revenue'),
        item('S5', '212 dental practices on paid plans', 'Traction'),
        item('S7', 'Seeking $6 million Series A, priced round', 'Funding'),
        item('S8', 'Subscription: $299 per practice per month', 'Revenue'),
        item('S17', 'Logo churn: 1.4% per month (trailing 6 months)', 'Traction')]
    PALLET = PALLET_CHECKS + [item('S1', '$4.1 billion', 'Market'),
        item('S8', 'Raising $4.0 million seed round on a SAFE', 'Funding'),
        item('S9', 'Incumbent warehouse management system vendors with add-on modules', 'Risk')]
    DAY = datetime.date(2026, 12, 15)

    def test_the_churn_question_loses_the_unstated_tier_premise(self):
        text = ('- How does the 1.4% monthly logo churn rate over the trailing 6 months translate into dollar-based net '
                'revenue retention, given that practices vary by size and subscription tier [S17, S8]?')
        self.assertEqual(strip_unsupported_wording(text, self.HARBORLINE),
                         '- How does the 1.4% monthly logo churn rate over the trailing 6 months translate into '
                         'dollar-based net revenue retention [S17]?')

    def test_control_a_stated_tier_keeps_the_premise(self):
        items = self.HARBORLINE + [item('S30', 'Three subscription tiers by practice size', 'Revenue')]
        text = ('- How does churn translate into dollar-based retention, given that practices vary by size and '
                'subscription tier [S17, S30]?')
        self.assertEqual(strip_unsupported_wording(text, items), text)

    def test_dated_cash_and_burn_keep_both_citations(self):
        for text in ('A reviewer could ask: If the Series A does not close in the near term, what contingency plan does '
                     'the company have given the stated burn rate and the June 30, 2026 cash balance [S12, S13]?',
                     '- What is the current cash balance and monthly burn rate, given the last stated figures of $1.8 '
                     'million as of June 30, 2026 and $210,000 average monthly burn in H1 2026 [S12, S13]?'):
            with self.subTest(text=text):
                self.assertEqual(problems({'downside_scenario': text}, self.HARBORLINE, self.DAY), [])
                out, changes = apply_fallbacks({'downside_scenario': text}, self.HARBORLINE, self.DAY)
                self.assertEqual((out['downside_scenario'], changes), (text, []))

    def test_control_a_citation_sharing_one_unrelated_word_is_still_stray(self):
        text = 'The CTO is to be announced and the company states a $1.8 million cash balance [S12, S20].'
        self.assertIn('stray_ref', [p.kind for p in problems({'team_assessment': text}, self.HARBORLINE, self.DAY)])

    def test_valuation_and_competitors_are_stated_gaps(self):
        fin = add_missing_financials('• Current raise: Seeking $6 million Series A [S7].', self.HARBORLINE)
        self.assertIn('• Valuation: The deck states \u201cSeeking $6 million Series A, priced round\u201d [S7] but does '
                      'not state a pre-money valuation.', fin)
        safe = add_missing_financials('• Current raise: $4.0 million SAFE [S8].', self.PALLET)
        self.assertIn('[S8] but does not state a valuation cap or discount.', safe)
        self.assertEqual(add_competitor_gap('Market size is a company estimate [S1].', self.HARBORLINE),
                         'Market size is a company estimate [S1]. The deck does not name any competitors.')
        self.assertEqual(add_competitor_gap('The company states a $4.1 billion market [S1].', self.PALLET),
                         'The company states a $4.1 billion market [S1]. The deck refers to \u201cIncumbent warehouse '
                         'management system vendors with add-on modules\u201d [S9] but names no competitor.')

    def test_controls_stated_terms_and_named_competitors_add_nothing(self):
        items = self.HARBORLINE + [item('S31', 'Pre-money valuation: $24 million', 'Funding'),
                                   item('S32', 'We compete with Dentrix Ascend and Weave', 'Competition')]
        fin = '• Current raise: Seeking $6 million Series A [S7].'
        self.assertNotIn('Valuation:', add_missing_financials(fin, items))
        self.assertEqual(add_competitor_gap('Market text [S1].', items), 'Market text [S1].')

    def test_an_unnamed_check_leaves_the_citation(self):
        text = ('Missing: Independently established financials, current cash balance, burn rate, customer acquisition '
                'cost, and the basis for the $4.1 billion market size estimate [C2, C7].')
        self.assertEqual(strip_unsupported_wording(text, self.PALLET),
                         'Missing: Independently established financials, current cash balance, burn rate, customer '
                         'acquisition cost, and the basis for the $4.1 billion market size estimate [C7].')

    def test_controls_named_or_summarised_checks_keep_their_citations(self):
        for text in ('The customer count and the market size were checked but nothing could be concluded [C2, C7].',
                     'All key figures were checked and no external evidence was found [C1, C2, C4, C5, C6].',
                     'Customer count: 11 paying customers across 23 sites [S6, C2].'):
            with self.subTest(text=text):
                self.assertEqual(strip_unsupported_wording(text, self.PALLET + [
                    item('S6', '11 paying customers across 23 warehouse sites', 'Traction')]), text)


class Fixture78279f9Tests(SimpleTestCase):
    """Fixture orders e3cb954c (Harborline) and 1ea948ff (Pallet) at 78279f9: each exact excerpt, a differently
    worded variant, and the controls that must stand."""

    HARBORLINE = HARBORLINE_CHECKS + [
        item('S2', 'Monthly recurring revenue (MRR): $95,000 as of August 31, 2026', 'Revenue'),
        item('S5', '212 dental practices on paid plans', 'Traction'),
        item('S8', 'Subscription: $299 per practice per month', 'Revenue'),
        item('S11', 'Net loss for fiscal 2025: $2.3 million', 'Financials'),
        item('S16', 'Co-founder & CTO: name to be announced', 'Team'),
        item('S17', 'Logo churn: 1.4% per month (trailing 6 months)', 'Traction')]
    PALLET = PALLET_CHECKS + [
        item('S2', 'Annual recurring revenue (ARR): $840,000 as of September 30, 2026', 'Revenue'),
        item('S6', '11 paying customers across 23 warehouse sites', 'Traction'),
        item('S12', 'Gross margin: 71% for January–September 2026', 'Revenue'),
        item('S16', 'Net revenue retention: 118% (trailing 12 months)', 'Traction'),
        item('S17', 'Logo churn: 1.4% per month (trailing 6 months)', 'Traction')]
    DAY = datetime.date(2026, 12, 15)
    NEUTRAL = 'How do the 212 dental practices, the $299 monthly list price and the reported MRR relate'

    # 1. pricing, MRR and paid practices
    def test_an_mrr_question_presuming_a_relation_is_asked_neutrally(self):
        for text in ('- The stated MRR of $95,000 as of August 31, 2026 [S2] and 212 practices at $299 per month [S5, S8] '
                     'imply an average monthly revenue per practice above the stated subscription price. Can management '
                     'explain the composition of MRR, including the contribution of implementation fees or other '
                     'revenue components?',
                     '- At $299 a month, 212 practices would bring in less than the $95,000 MRR the deck reports '
                     '[S2, S5, S8]; why?'):
            with self.subTest(text=text):
                out = ensure_mrr_reconciliation('- Who is the CTO [S16]?\n' + text, self.HARBORLINE)
                self.assertNotIn(text, out)
                self.assertIn(self.NEUTRAL, out)
                self.assertTrue(out.startswith('- Who is the CTO [S16]?\n'))

    def test_control_stated_billing_terms_keep_the_question(self):
        items = self.HARBORLINE + [item('S30', 'All 212 practices are billed $299 per month; MRR also includes '
                                               'support fees', 'Revenue')]
        text = ('- The stated MRR of $95,000 [S2] and 212 practices at $299 per month [S5, S8] imply an average above '
                'the subscription price. What are the support fees [S30]?')
        self.assertEqual(ensure_mrr_reconciliation(text, items), text)

    # 2. burn set against revenue
    RISK3 = ('3. Burn rate materially exceeds revenue: The company states H1 2026 average monthly burn of $210,000 [S13] '
             'against $95,000 MRR as of August 31, 2026 [S2], and states a net loss for fiscal 2025 of $2.3 million '
             '[S11]. The gap between burn and recurring revenue is a disclosed financial pressure, though the runway '
             'calculation depends on the June 30, 2026 cash balance [S12] and the H1 2026 burn rate [S13] as of those '
             'dates.')

    def test_burn_and_mrr_become_separately_dated_facts_and_a_question(self):
        out = reframe_unreconciled_comparisons({'risk_assessment': self.RISK3, 'questions_for_management': '- Who is '
                                                'the CTO [S16]?'}, self.HARBORLINE)
        self.assertEqual(out['risk_assessment'],
                         '3. Burn and revenue figures: The company states “Average monthly burn: $210,000 in H1 '
                         '2026” [S13]; “Monthly recurring revenue (MRR): $95,000 as of August 31, 2026” '
                         '[S2]; “Net loss for fiscal 2025: $2.3 million” [S11]. The burn and revenue figures '
                         'are dated differently, and the deck does not relate them. The runway calculation depends on '
                         'the June 30, 2026 cash balance [S12] and the H1 2026 burn rate [S13] as of those dates.')
        self.assertIn('- The deck states “Cash on hand: $1.8 million as of June 30, 2026” [S12] and '
                      '“Average monthly burn: $210,000 in H1 2026” [S13]. What are the current cash balance '
                      'and monthly burn?', out['questions_for_management'])
        self.assertEqual(problems(out, self.HARBORLINE, self.DAY), [])

    def test_a_differently_worded_comparison_is_separated_too(self):
        text = 'Monthly burn of $210,000 [S13] is more than twice the $95,000 MRR [S2].'
        cash_q = '- What are the current cash balance and burn [S12, S13]?'
        out = reframe_unreconciled_comparisons({'downside_scenario': text, 'questions_for_management': cash_q},
                                               self.HARBORLINE)
        self.assertNotIn('twice', out['downside_scenario'])
        self.assertIn('[S13]; “Monthly recurring revenue (MRR): $95,000 as of August 31, 2026” [S2]',
                      out['downside_scenario'])
        self.assertEqual(out['questions_for_management'], cash_q)        # already asked: not asked twice

    def test_control_burn_and_revenue_for_one_period_may_be_compared(self):
        items = [item('S40', 'Average monthly burn: $210,000 in Q3 2026', 'Financials'),
                 item('S41', 'Monthly revenue: $95,000 in Q3 2026', 'Revenue')]
        text = 'Monthly burn of $210,000 [S40] exceeds monthly revenue of $95,000 [S41] in Q3 2026.'
        out = reframe_unreconciled_comparisons({'risk_assessment': text, 'questions_for_management': ''}, items)
        self.assertEqual(out['risk_assessment'], text)

    # 3. a disclosed figure without independent confirmation is not an omitted figure
    def test_missing_confirmation_is_not_a_missing_figure(self):
        for text in ('Missing: Independent confirmation of customer count and revenue figures is absent [C2, C5]; the '
                     'technical co-founder has not been identified [S16]; and no customer acquisition cost or lifetime '
                     'value data is disclosed.',
                     'Missing: third-party verification of the customer count is missing [C2].',
                     'No external validation of the customer count is provided [C2].'):
            with self.subTest(text=text):
                self.assertNotIn('false_gap', [p.kind for p in problems({'upside_scenario': text}, self.HARBORLINE,
                                                                        self.DAY)])
        out, changes = apply_fallbacks({'upside_scenario': 'Disclosed: 212 practices [S5].\nMissing: Independent '
                                        'confirmation of customer count and revenue figures is absent [C2, C5].'},
                                       self.HARBORLINE, self.DAY)
        self.assertEqual(changes, [])

    def test_control_an_omitted_figure_the_deck_states_is_still_a_false_gap(self):
        self.assertIn('false_gap', [p.kind for p in problems({'financial_analysis': '• Customer count: Not disclosed.'},
                                                             self.HARBORLINE, self.DAY)])

    def test_revenue_figures_keep_the_mrr_check(self):
        text = 'Missing: Independent confirmation of customer count and revenue figures is absent [C2, C5].'
        self.assertEqual(strip_unsupported_wording(text, self.HARBORLINE), text)

    # 4. a check sentence gets its recorded check
    def test_the_arr_check_is_rendered_from_its_record(self):
        for text, ref in (('• ARR: The company states $840,000 ARR as of September 30, 2026 [S2]. This figure was '
                           'checked against an external source but nothing could be concluded.', 'C6'),
                          ('• Customer count: The company states 11 paying customers across 23 warehouse sites [S6]. '
                           'It was checked, but no conclusion could be reached.', 'C2')):
            with self.subTest(ref=ref):
                out = strip_unsupported_wording(text, self.PALLET)
                self.assertTrue(out.endswith('This figure was checked against public sources: no external evidence '
                                             f'was found, so no conclusion could be drawn [{ref}].'), out)

    def test_control_a_figure_no_check_covers_gets_no_check_reference(self):
        text = '• Gross margin: The company states 71% for January–September 2026 [S12]. This figure was checked.'
        self.assertEqual(strip_unsupported_wording(text, self.PALLET), text)

    # 5. prose outside citation brackets
    def test_prose_leaves_the_citation_bracket(self):
        text = ('- No customer acquisition cost, sales cycle length, or churn rate is disclosed [S16 states net revenue '
                'retention but not its components], leaving the cost and repeatability of growth undescribed.')
        self.assertEqual(strip_unsupported_wording(text, self.PALLET),
                         '- No customer acquisition cost, sales cycle length, or churn rate is disclosed; the deck '
                         'states net revenue retention [S16] but not its components, leaving the cost and '
                         'repeatability of growth undescribed.')
        self.assertEqual(strip_unsupported_wording('Revenue churn is not given [S17: gives logo churn only].',
                                                   self.PALLET),
                         'Revenue churn is not given; the deck gives logo churn only [S17].')

    def test_control_valid_multi_source_citations_are_unchanged(self):
        text = 'The company states ARR of $840,000 and 11 paying customers [S2, S6, C2, C6].'
        self.assertEqual(strip_unsupported_wording(text, self.PALLET), text)

    # 6. "all" or "six of the seven" from the count
    def test_a_universal_about_the_checks_becomes_the_count(self):
        out = fix_check_tallies('All checked claims returned insufficient evidence [C1, C2, C3, C4, C5, C6].',
                                self.PALLET)
        self.assertEqual(out, 'Six of the seven checked claims returned insufficient evidence [C1, C2, C3, C4, C5, '
                              'C6].')
        out = fix_check_tallies('- Every checked figure — prior funding, customer count, MRR, and annual revenue — was '
                                'examined and no external evidence was available [C1, C2, C4, C5].', self.HARBORLINE)
        self.assertEqual(out, '- Four of the six checked claims — prior funding, customer count, MRR, and annual '
                              'revenue — were examined and no external evidence was available [C1, C2, C4, C5].')

    def test_controls_topic_universals_and_complete_counts(self):
        out = fix_check_tallies('All key financial and operational figures—ARR, revenue, customer count, employee '
                                'count, and prior funding—were checked [C1, C2, C3, C4, C5, C6].', self.PALLET)
        self.assertIn('All key financial and operational figures (six of the seven checked claims)', out)
        text = 'All checked claims returned insufficient evidence [C1, C2, C3, C4, C5, C6, C7].'
        self.assertEqual(fix_check_tallies(text, self.PALLET), text)


class FixtureE5769ebTests(SimpleTestCase):
    """Fixture orders 9d03c36d (Pallet) and 03593351 (Harborline) at e5769eb: what the deck states, omits and had
    checked is rendered from the records; each exact excerpt, a differently worded variant, and controls."""

    PALLET = PALLET_CHECKS + [
        item('S2', 'Annual recurring revenue (ARR): $840,000 as of September 30, 2026', 'Revenue'),
        item('S3', '2025 revenue: $310,000', 'Revenue'),
        item('S4', 'January–September 2026 revenue: $560,000', 'Revenue'),
        item('S6', '11 paying customers across 23 warehouse sites', 'Traction'),
        item('S10', 'Annual subscription: $6,000 per warehouse site per year', 'Revenue'),
        item('S12', 'Gross margin: 71% for January–September 2026', 'Revenue'),
        item('S16', 'Net revenue retention: 118% (trailing 12 months)', 'Traction'),
        item('S17', 'Mid-size 3PL warehouses lose an estimated 2.1% of shipped inventory value to mis-picks', 'Problem'),
        item('S18', 'Mis-picks cause chargebacks from retail customers averaging $180 per incident', 'Problem'),
        item('S21', 'Goal: reach $2.5 million ARR by end of 2027', 'Targets')]
    HARBORLINE = HARBORLINE_CHECKS + [
        item('S2', 'Monthly recurring revenue (MRR): $95,000 as of August 31, 2026', 'Revenue'),
        item('S3', 'Fiscal 2025 revenue: $890,000', 'Revenue'),
        item('S5', '212 dental practices on paid plans', 'Traction'),
        item('S8', 'Subscription: $299 per practice per month', 'Revenue'),
        item('S10', 'Gross margin: 64% for fiscal 2025', 'Revenue'),
        item('S11', 'Net loss for fiscal 2025: $2.3 million', 'Financials'),
        item('S17', 'Logo churn: 1.4% per month (trailing 6 months)', 'Traction'),
        item('S18', 'Problem: Independent dental practices lose an average of $48,000 a year to unbilled procedures '
                    '(company estimate)', 'Problem'),
        item('S22', 'Front-desk staff reconcile claims by hand', 'Problem')]
    DAY = datetime.date(2026, 12, 15)

    def render(self, text, items):
        from .memo_synthesis import render_evidence_picture
        return render_evidence_picture(text, items)

    # 1. What Would Change the Picture
    PALLET_WWCTP = ('Audited financial statements for 2025 and an interim balance sheet dated September 30, 2026 — '
                    'showing actual cash on hand and a detailed cost breakdown — would allow independent assessment of '
                    'the revenue, net loss, gross margin, and burn figures the deck reports, and would enable a runway '
                    'calculation that is currently impossible from the available evidence [S2].')

    def test_pallet_figures_are_cited_to_their_own_records_and_burn_is_missing(self):
        out = self.render(self.PALLET_WWCTP, self.PALLET)
        self.assertEqual(out,
                         'Audited financial statements for 2025 and an interim balance sheet dated September 30, 2026 '
                         '— showing actual cash on hand and a detailed cost breakdown — would allow independent '
                         'assessment of the revenue, net loss, gross margin, and burn figures, and would enable a runway '
                         'calculation. The deck states “2025 revenue: $310,000” [S3], “January–September '
                         '2026 revenue: $560,000” [S4], “2025 net loss: $1.2 million” [S13], and '
                         '“Gross margin: 71% for January–September 2026” [S12]. It does not state cash on '
                         'hand, burn, or runway. Revenue of $560,000 [C4] and revenue of $310,000 [C5] were checked '
                         'against public sources: no external evidence was found, so no conclusion could be drawn.')
        self.assertEqual(self.render(out, self.PALLET), out)        # rendered once
        self.assertEqual(problems({'what_would_change_the_picture': out}, self.PALLET, self.DAY), [])

    def test_a_differently_worded_pallet_recommendation(self):
        out = self.render('Audited statements would let a reviewer test the revenue, burn and gross margin figures the '
                          'company reports [S2].', self.PALLET)
        self.assertTrue(out.startswith('Audited statements would let a reviewer test the revenue, burn and gross '
                                       'margin figures. The deck states “2025 revenue: $310,000” [S3]'), out)
        self.assertIn('It does not state burn.', out)
        self.assertNotIn('[S2]', out)
        self.assertNotIn('[S21]', self.render('Audited statements would confirm the ARR the deck reports [S2].',
                                              self.PALLET))         # a goal is not a stated figure

    HARBORLINE_WWCTP = ('Audited financial statements for FY2025 and an independently verified customer count as of a '
                        'stated date would do most to change what is known, as every material financial and traction '
                        'figure in the deck was checked but had no external evidence available to confirm or '
                        'contradict it [C2].')

    def test_harborline_names_only_recorded_checks_with_their_own_references(self):
        out = self.render(self.HARBORLINE_WWCTP, self.HARBORLINE)
        self.assertTrue(out.startswith('Audited financial statements for FY2025 and an independently verified customer '
                                       'count as of a stated date would do most to change what is known. The deck '
                                       'states “212 dental practices on paid plans” [S5]. '), out)
        self.assertIn('Funding raised of $1.5 million [C1], customer count of 212 [C2], revenue of $890,000 [C4], and '
                      'MRR of $95,000 [C5] were checked against public sources: no external evidence was found', out)
        self.assertIn('“Gross margin: 64% for fiscal 2025” [S10], “Net loss for fiscal 2025: $2.3 '
                      'million” [S11]', out)
        self.assertTrue(out.endswith('these were not checked.'), out)
        self.assertNotIn('every material', out)
        self.assertEqual(problems({'what_would_change_the_picture': out}, self.HARBORLINE, self.DAY), [])

    def test_a_differently_worded_overstatement_of_the_checks(self):
        out = self.render('A verified customer count would matter most, since all key figures in the deck were '
                          'checked and none could be confirmed [C2].', self.HARBORLINE)
        self.assertTrue(out.startswith('A verified customer count would matter most. '), out)
        self.assertIn('customer count of 212 [C2]', out)
        self.assertIn('checked against public sources: no external evidence was found', out)
        self.assertNotIn('none could be confirmed', out)

    def test_controls_a_recommendation_alone_and_a_cited_one_stay(self):
        for text in ('Audited financial statements for FY2025 would most change what is known.',
                     'Pilot outcome data for the three vineyards [S4], combined with an achieved hardware cost [S7], '
                     'would most change what is known.',
                     'Audited statements would either establish or challenge every major financial claim in the deck, '
                     'and would allow a reviewer to calculate burn rate, runway, and the basis for the stated 71% gross '
                     'margin [S12, S13, S3, S4].'):
            with self.subTest(text=text):
                self.assertEqual(self.render(text, self.PALLET), text)

    # 2. Pallet Upside: a growth mechanism the deck does not state
    def test_growth_through_site_additions_becomes_a_question(self):
        for text in ('The stated multi-site customer structure (23 sites, 11 customers) [S6] and the per-site '
                     'subscription model [S10] together define a path to ARR growth through site additions within '
                     'existing accounts.',
                     'The 23 sites across 11 customers [S6] and per-site pricing [S10] give the company a built-in '
                     'route to expand ARR by adding sites at existing customers.'):
            with self.subTest(text=text):
                out = strip_unsupported_wording(text, self.PALLET)
                self.assertTrue(out.startswith('The company states “11 paying customers across 23 warehouse '
                                               'sites” [S6]; “Annual subscription: $6,000 per warehouse site '
                                               'per year” [S10]. The deck does not establish '), out)
                self.assertTrue(out.endswith('; that is a question for management.'), out)
        self.assertIn('Disclosed: The company states “11 paying',
                      strip_unsupported_wording('Disclosed: 23 sites, 11 customers [S6] and per-site pricing [S10] '
                                                'together define a path to ARR growth through site additions.',
                                                self.PALLET))

    def test_control_a_stated_expansion_mechanism_stays(self):
        items = self.PALLET + [item('S30', '7 of 11 customers added sites in 2026', 'Traction')]
        text = ('The 23 sites across 11 customers [S6] and 7 customers that added sites in 2026 [S30] together define '
                'a path to ARR growth through site additions within existing accounts.')
        self.assertEqual(strip_unsupported_wording(text, items), text)

    # 3. Harborline: each reference with the part it supports
    def test_company_estimate_goes_only_with_the_record_that_says_it(self):
        expected = ('The company states that independent dental practices lose an average of $48,000 a year to unbilled '
                    'procedures, described as a company estimate [S18], and that front-desk staff reconcile claims by '
                    'hand [S22].')
        for aside in (' — both figures described as company estimates [S18, S22].',
                      ', both characterised as company estimates [S18, S22].'):
            with self.subTest(aside=aside):
                text = ('The company states that independent dental practices lose an average of $48,000 a year to '
                        'unbilled procedures, and that front-desk staff reconcile claims by hand' + aside)
                self.assertEqual(strip_unsupported_wording(text, self.HARBORLINE), expected)

    def test_controls_a_shared_qualifier_all_records_state_and_distinct_parts(self):
        items = self.HARBORLINE + [item('S30', 'Average claim backlog: 40 hours a month (company estimate)', 'Problem')]
        text = ('Practices lose $48,000 a year to unbilled procedures and spend 40 hours a month on backlog — both '
                'described as company estimates [S18, S30].')
        self.assertEqual(strip_unsupported_wording(text, items), text)
        text = ('The company states that mid-size 3PL warehouses lose an estimated 2.1% of shipped inventory value to '
                'mis-picks, and that mis-picks cause chargebacks from retail customers averaging $180 per incident '
                '[S17][S18].')
        self.assertEqual(strip_unsupported_wording(text, self.PALLET), text)
        self.assertEqual(problems({'problem_solution': text}, self.PALLET, self.DAY), [])

    def test_the_price_is_not_cited_for_a_churn_question(self):
        from .memo_synthesis import _stray_refs
        for text in ('- What is the customer acquisition cost and average contract length, and how are these reflected '
                     'in the stated 1.4% monthly logo churn over the trailing 6 months [S17, S8]?',
                     '- Which of these are reflected in the 1.4% monthly logo churn over the trailing 6 months '
                     '[S8, S17]?'):
            with self.subTest(text=text):
                self.assertEqual([r for r, _ in _stray_refs(text, self.HARBORLINE)], ['S8'])
                out, _ = apply_fallbacks({'questions_for_management': text}, self.HARBORLINE, self.DAY)
                self.assertIn('[S17]?', out['questions_for_management'])

    def test_controls_valid_multi_source_citations_stay(self):
        from .memo_synthesis import _stray_refs
        items = self.PALLET + [item('S8', 'Raising $4.0 million seed round on a SAFE', 'Funding'),
                               item('S20', 'Use of funds: 45% engineering, 35% sales and marketing, 20% working '
                                           'capital', 'Funding')]
        for text in ('Audited statements would establish or challenge every major financial claim in the deck and the '
                     'stated 71% gross margin [S12, S13, S3, S4].',
                     'What does the company expect to have achieved at the point those funds are deployed [S8, S20]?',
                     'How do these figures compare: ARR of $840,000 and 2025 revenue of $310,000 [S2, S3]?'):
            with self.subTest(text=text):
                self.assertEqual(_stray_refs(text, items), [])


class Fixture9bf5c22Tests(SimpleTestCase):
    """Fixture orders 9e193988 (Pallet) and ed7ae99c (Harborline) at 9bf5c22. The model text was not captured; each
    broken sentence is reproduced exactly from a reconstructed original through the guard that broke it."""

    PALLET = FixtureE5769ebTests.PALLET
    HARBORLINE = FixtureE5769ebTests.HARBORLINE + [
        item('S20', 'Use of funds: 60% go-to-market, 25% product, 15% compliance', 'Funding')]

    # 1. Pallet Business Model: "[S16], which, but the driver of that expansion"
    def test_nrr_stays_a_complete_sentence_and_the_driver_is_asked_separately(self):
        from .memo_synthesis import strip_unsupported_inferences
        for text, expected in (
                ('The company states net revenue retention of 118% over the trailing 12 months [S16], which is '
                 'consistent with expansion within existing accounts, but the driver of that expansion (additional '
                 'sites, upsells, or price increases) is not found in the statements extracted from the deck.',
                 'The company states net revenue retention of 118% over the trailing 12 months [S16]. The driver of '
                 'that figure (additional sites, upsells, or price increases) is not found in the statements '
                 'extracted from the deck.'),
                ('Net revenue retention is 118% over the trailing 12 months [S16], which is indicative of expansion '
                 'among existing customers, while the source of that growth is not described.',
                 'Net revenue retention is 118% over the trailing 12 months [S16]. The source of that figure is not '
                 'described.')):
            with self.subTest(text=text):
                out = strip_unsupported_inferences(text, self.PALLET)
                self.assertEqual(out, expected)
                self.assertNotIn('which,', out)

    # 2. Pallet Business Model: a distribution read off two totals
    def test_two_totals_do_not_state_how_customers_are_spread(self):
        from .memo_synthesis import strip_unsupported_inferences
        for text in ('Revenue scales with the number of warehouse sites under contract; the company states 23 sites '
                     'across 11 customers [S6], implying multi-site customers are the norm, though the statements '
                     'extracted from the deck do not describe an explicit land-and-expand motion.',
                     'The company states 11 paying customers across 23 warehouse sites [S6], suggesting most customers '
                     'operate several sites.'):
            with self.subTest(text=text):
                out = strip_unsupported_inferences(text, self.PALLET)
                self.assertNotRegex(out, r'norm|most customers')
                self.assertIn('[S6]', out)

    def test_control_a_stated_customer_distribution_stays(self):
        from .memo_synthesis import strip_unsupported_inferences
        items = self.PALLET + [item('S30', '8 of 11 customers operate more than one site', 'Traction')]
        text = ('The company states 23 sites across 11 customers [S6] and that 8 of 11 customers operate more than one '
                'site [S30], indicating multi-site customers are the norm.')
        self.assertEqual(strip_unsupported_inferences(text, items), text)

    # 3. Harborline Open Concerns: "view of business or operational — a gap"
    def test_a_shared_risk_noun_survives_the_compliance_narrowing(self):
        from .memo_synthesis import qualify_compliance_absence
        note = ' The only compliance reference in the deck is a 15% use-of-funds allocation to compliance [S20].'
        for text, expected in (
                ("- No risk statement was found in the statements extracted from the deck, meaning the statements "
                 "extracted from the deck do not include the company's view of business, operational, or regulatory "
                 "risks — a gap that leaves a reviewer without the company's own risk framing.",
                 "- No risk statement was found in the statements extracted from the deck, meaning the statements "
                 "extracted from the deck do not include the company's view of business or operational risks — a gap "
                 "that leaves a reviewer without the company's own risk framing." + note),
                ('The deck does not cover legal, financial, or regulatory considerations.',
                 'The deck does not cover legal or financial considerations.' + note)):
            with self.subTest(text=text):
                self.assertEqual(qualify_compliance_absence(text, self.HARBORLINE), expected)

    def test_control_conjuncts_with_their_own_nouns_take_no_extra_noun(self):
        from .memo_synthesis import qualify_compliance_absence
        out = qualify_compliance_absence('The deck did not disclose risks, competitive threats, or regulatory '
                                         'considerations.', self.HARBORLINE)
        self.assertTrue(out.startswith('The deck did not disclose risks or competitive threats. The only compliance'),
                        out)

    # 4. The full-chain replay: a universal with examples, "funding", and the counted subject's own verb
    def test_a_universal_with_examples_keeps_every_cited_check(self):
        text = ('Disclosed: All claims checked externally returned insufficient results, meaning no figure in the '
                'deck — including funding raised, customer count, revenue, and MRR — has been independently confirmed '
                '[C1, C2, C3, C4, C5, C6].')
        self.assertEqual(strip_unsupported_wording(text, self.HARBORLINE), text)

    def test_control_a_named_subset_still_drops_an_unnamed_check(self):
        out = strip_unsupported_wording('Customer count and revenue were checked [C2, C3, C4].', self.HARBORLINE)
        self.assertEqual(out, 'Customer count and revenue were checked [C2, C4].')

    def test_funding_names_the_funding_check(self):
        text = 'Funding and customers were checked but nothing could be concluded [C1, C2].'
        self.assertEqual(strip_unsupported_wording(text, self.HARBORLINE), text)

    def test_the_count_changes_only_the_verb_its_subject_governs(self):
        out = fix_check_tallies('Every checked figure (funding, customers, employees, revenue, ARR) returned '
                                'insufficient results because the source was unavailable [C1, C2, C3, C4, C5, C6].',
                                self.PALLET)
        self.assertTrue(out.startswith('Six of the seven checked claims (funding, customers, employees, revenue, ARR) '
                                       'returned insufficient results because '), out)
        self.assertNotRegex(out, r'\bwere\b')        # the later clause keeps its own verb
        out = fix_check_tallies('Every checked figure (funding, customers, employees, revenue, ARR) returned nothing, and '
                                'the deck was the only source [C1, C2, C3, C4, C5, C6].', self.PALLET)
        self.assertIn('the deck was the only source', out)
        out = fix_check_tallies('Every checked figure — funding, customers, employees, revenue, ARR — was examined '
                                '[C1, C2, C3, C4, C5, C6].', self.PALLET)
        self.assertIn('— were examined', out)


class MemoCaptureTests(SimpleTestCase):
    """Opt-in capture of each generation stage, written only for a SQLite database with DEBUG on."""

    def run_capture(self, env, **settings):
        import os
        import tempfile
        from unittest import mock
        from django.test import override_settings
        from .memo_capture import capture
        from .memo_synthesis import Problem
        with tempfile.TemporaryDirectory() as root, \
                mock.patch.dict(os.environ, {'ZELDA_MEMO_CAPTURE_DIR': root if env else ''}), \
                override_settings(**settings):
            path = capture(7, 'sent_to_repair', {'open_concerns': 'text', 'score': 3},
                           problems=[Problem('stray_ref', 'open_concerns', 'text', 'cites [S8]')])
            written = sorted(os.listdir(os.path.join(root, 'doc7'))) if os.path.isdir(os.path.join(root, 'doc7')) else []
            content = open(path, encoding='utf-8').read() if path else ''
        return path, written, content

    SQLITE = {'default': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': ':memory:'}}
    POSTGRES = {'default': {'ENGINE': 'django.db.backends.postgresql', 'NAME': 'x'}}

    def test_a_fixture_run_writes_each_stage(self):
        path, written, content = self.run_capture(True, DEBUG=True, DATABASES=self.SQLITE)
        self.assertEqual(written, ['02_sent_to_repair.json'])
        self.assertIn('"open_concerns": "text"', content)
        self.assertIn('"kind": "stray_ref"', content)
        self.assertNotIn('score', content)          # section text only

    def test_nothing_is_written_unless_every_condition_holds(self):
        for env, settings in ((False, {'DEBUG': True, 'DATABASES': self.SQLITE}),
                              (True, {'DEBUG': False, 'DATABASES': self.SQLITE}),
                              (True, {'DEBUG': True, 'DATABASES': self.POSTGRES})):
            with self.subTest(env=env, settings=settings):
                path, written, _ = self.run_capture(env, **settings)
                self.assertIsNone(path)
                self.assertEqual(written, [])


class Fixture7090e1cTests(SimpleTestCase):
    """Fixture order ff8a4880 (Pallet) at 7090e1c, replayed from its capture: the repair reply was right and the
    fallback removed it. Base Scenario lost "Disclosed:" and both dated revenue figures to a growth word the
    sentence denies, and Risk Assessment lost a true statement that two deck-reported figures were never checked."""

    PALLET = FixtureE5769ebTests.PALLET + [
        item('S5', '9 full-time employees as of September 2026', 'Team')]
    DAY = datetime.date(2026, 12, 15)

    BASE = ('Disclosed: The company states full-year 2025 revenue of $310,000 [S3] and January–September 2026 revenue '
            'of $560,000 [S4], which cover different periods and cannot be directly compared as a growth rate; the '
            'company separately states ARR of $840,000 as of September 30, 2026 [S2], a 2025 net loss of $1.2 million '
            '[S13], and 9 full-time employees as of September 2026 [S5].')
    RISK = ('4. The deck-reported gross margin of 71% [S12] and net revenue retention of 118% [S16] are stated without '
            'supporting methodology or audited financials, and neither figure was checked against an external source.')
    # Stage 1 of the same capture: the growth claim the repair was asked to remove.
    INITIAL = ('Disclosed: The company states revenue grew from $310,000 in 2025 [S3] to $560,000 in January–September '
               '2026 [S4], with ARR of $840,000 as of September 30, 2026 [S2], a 2025 net loss of $1.2 million [S13], '
               'and 9 full-time employees as of September 2026 [S5].')

    def kinds(self, key, text):
        return [p.kind for p in problems({key: text}, self.PALLET, self.DAY)]

    def kept(self, key, text):
        out, changes = apply_fallbacks({key: text}, self.PALLET, self.DAY)
        return out[key], changes

    # 1. Base Scenario: a denied growth reading is not a growth claim
    def test_a_denied_growth_reading_keeps_the_label_and_both_dated_figures(self):
        alternate = ('Disclosed: The company states 2025 revenue of $310,000 [S3] and January–September 2026 revenue of '
                     '$560,000 [S4], periods of different length that do not establish growth; separately, ARR is '
                     '$840,000 as of September 30, 2026 [S2].')
        for text in (self.BASE, alternate):
            with self.subTest(text=text):
                self.assertEqual(self.kinds('base_scenario', text), [])
                self.assertEqual(self.kept('base_scenario', text), (text, []))

    def test_control_an_asserted_growth_claim_on_two_bases_is_still_flagged(self):
        # Since 22f96ee4 the guard itself lists two figures of unequal periods, so this growth claim is rewritten,
        # not sent to the repair.
        self.assertEqual(strip_unsupported_wording(self.INITIAL, self.PALLET),
                         'Disclosed: The company states revenue of $310,000 in 2025 [S3] and $560,000 in January–'
                         'September 2026 [S4], with ARR of $840,000 as of September 30, 2026 [S2], a 2025 net loss of '
                         '$1.2 million [S13], and 9 full-time employees as of September 2026 [S5].')
        # Growth between a run rate and a year's revenue the guard cannot list still goes to the repair.
        text = 'Disclosed: Revenue grew from $310,000 in 2025 [S3] to $840,000 ARR as of September 30, 2026 [S2].'
        self.assertIn('conclusion', self.kinds('base_scenario', text))
        # A negation in an earlier stretch of the sentence does not govern the growth word.
        text = ('Although no cash balance is disclosed, revenue grew from $310,000 in 2025 [S3] to ARR of $840,000 as of '
                'September 30, 2026 [S2].')
        self.assertIn('conclusion', self.kinds('risk_assessment', text))

    def test_control_dropping_a_growth_clause_keeps_the_scenario_label(self):
        text = ('Disclosed: Revenue grew from $310,000 in 2025 [S3] to $840,000 of ARR as of September 30, 2026 [S2]; '
                'the company separately states a 2025 net loss of $1.2 million [S13].')
        out, changes = self.kept('base_scenario', text)
        self.assertEqual(out, 'Disclosed: The company separately states a 2025 net loss of $1.2 million [S13].')
        self.assertEqual([c[0] for c in changes], ['removed'])

    # 2. Risk Assessment: a denial the records bear out stays
    def test_a_denial_the_records_bear_out_stays(self):
        alternate = 'None of these figures was checked against an outside source [S12, S16].'
        for text in (self.RISK, alternate):
            with self.subTest(text=text):
                self.assertEqual(self.kinds('risk_assessment', text), [])
                self.assertEqual(self.kept('risk_assessment', text), (text, []))

    def test_control_unchecked_figures_called_checked_are_still_flagged(self):
        text = ('The gross margin of 71% [S12] and net revenue retention of 118% [S16] were checked against external '
                'sources but could not be confirmed.')
        self.assertIn('checked', self.kinds('risk_assessment', text))

    def test_control_a_denial_a_check_record_contradicts_is_flagged(self):
        for text, refs in (('Revenue of $560,000 [S4] and ARR of $840,000 [S2] were not checked against an external '
                            'source.', '[S4, S2]'),
                           ('Neither revenue figure was checked against another source [S3, S4].', '[S3, S4]'),
                           ('The customer count is unchecked [C2].', '[C2]')):
            with self.subTest(text=text):
                found = [p for p in problems({'open_concerns': text}, self.PALLET, self.DAY) if p.kind == 'checked']
                self.assertEqual(len(found), 1)
                self.assertIn(f'says {refs} was not checked', found[0].detail)

    def test_control_a_check_that_found_nothing_may_say_not_verified(self):
        for text in ('ARR of $840,000 [S2] has not been independently verified [C6].',
                     'Revenue was checked [C4] but gross margin [S12] was not checked.'):
            with self.subTest(text=text):
                self.assertEqual(self.kinds('open_concerns', text), [])


class Fixture1447ed4Tests(SimpleTestCase):
    """Fixture order 22f96ee4 (Pallet) at 1447ed4, replayed from its capture. The model's stage-3 text was sound
    except for one presupposed expansion; the post-repair guards broke two passages (stage 5)."""

    PALLET = Fixture7090e1cTests.PALLET + [
        item('S19', 'Software that reads existing ceiling cameras and flags a wrong item before the carton is sealed',
             'Product'),
        item('S22', 'No new hardware: installs on a site in under two weeks', 'Product')]

    # 1. What Would Change the Picture: the recommendation stays a sentence
    WWCTP = ('Audited or reviewed financial statements for 2025 and the nine months ended September 30, 2026 would allow '
             'independent confirmation of the revenue, net loss, ARR, and gross margin figures that are currently '
             'entirely deck-reported and could not be verified, and would materially change what is known about the '
             "company's financial position.")

    def test_the_recommendation_loses_its_assertion_whole(self):
        from .memo_synthesis import _recommendation
        self.assertEqual(_recommendation(self.WWCTP),
                         'Audited or reviewed financial statements for 2025 and the nine months ended September 30, 2026 '
                         'would allow independent confirmation of the revenue, net loss, ARR, and gross margin figures, '
                         "and would materially change what is known about the company's financial position.")
        alternate = ('A dated balance sheet would let a reviewer test the revenue figures, which remain deck-reported and '
                     'unverified, against cash.')
        self.assertEqual(_recommendation(alternate), 'A dated balance sheet would let a reviewer test the revenue '
                                                     'figures against cash.')

    def test_control_a_deck_reported_figure_named_in_the_recommendation_stays(self):
        from .memo_synthesis import _recommendation
        text = 'Bank statements would corroborate the deck-reported revenue of $560,000 for January–September 2026.'
        self.assertEqual(_recommendation(text), 'Bank statements would corroborate the revenue of $560,000 for '
                                                'January–September 2026.')

    # 2. Business Model: removing a premise takes what rests on it
    def test_a_back_reference_keeps_its_noun(self):
        text = ('The company states net revenue retention of 118% for the trailing 12 months [S16], which the deck '
                'presents as an expansion indicator, though no breakdown of the expansion source (additional sites per '
                'customer versus price increases) is provided.')
        self.assertEqual(strip_unsupported_inferences(text, self.PALLET),
                         'The company states net revenue retention of 118% for the trailing 12 months [S16]. No '
                         'breakdown of the source of that figure (additional sites per customer versus price '
                         'increases) is provided.')
        alternate = ('Net revenue retention is 118% [S16], which suggests upsell into existing accounts, but the growth '
                     'drivers are not described.')
        self.assertEqual(strip_unsupported_inferences(alternate, self.PALLET),
                         'Net revenue retention is 118% [S16]. The drivers of that figure are not described.')

    def test_a_clause_about_the_removed_claim_goes_with_it(self):
        text = ('The company states its product works with existing ceiling cameras and requires no new hardware [S22], '
                'which the deck presents as reducing a barrier to adoption, though no customer acquisition cost data is '
                'provided to substantiate that claim.')
        self.assertEqual(strip_unsupported_inferences(text, self.PALLET),
                         'The company states its product works with existing ceiling cameras and requires no new '
                         'hardware [S22].')
        alternate = ('Installation takes under two weeks [S22], suggesting a short sales cycle, but no data supports '
                     'this assertion.')
        self.assertEqual(strip_unsupported_inferences(alternate, self.PALLET), 'Installation takes under two weeks [S22].')

    def test_control_valid_dependent_clauses_stay(self):
        # No inference removed: "that claim" points at the cited fact.
        text = ('The company states no new hardware is required [S22], though no installation data is provided to '
                'substantiate that claim.')
        self.assertEqual(strip_unsupported_inferences(text, self.PALLET), text)
        # An inference removed, and a clause after it that does not rest on it.
        text = ('Installation takes under two weeks [S22], suggesting a short sales cycle, though customer acquisition '
                'cost is not disclosed.')
        self.assertEqual(strip_unsupported_inferences(text, self.PALLET),
                         'Installation takes under two weeks [S22], though customer acquisition cost is not disclosed.')
        # A supported inference keeps its clause and the clause after it.
        items = self.PALLET + [item('S30', 'Existing customers expanded from 15 to 23 sites in 2026', 'Traction')]
        text = ('The company states 23 sites [S6] after existing customers expanded from 15 sites [S30], indicating '
                'that existing customers expanded, though the drivers of that expansion are not described.')
        self.assertEqual(strip_unsupported_inferences(text, items), text)

    # 3. Scenarios: a presupposed expansion becomes the question
    UPSIDE = ('Missing: Independent confirmation of ARR, customer count, and gross margin; customer acquisition cost and '
              'payback period; a confirmed cash balance and burn rate; and evidence that the multi-site expansion '
              'pattern observed in existing customers is repeatable at scale.')

    def test_a_presupposed_expansion_is_asked_not_assumed(self):
        self.assertEqual(strip_unsupported_inferences(self.UPSIDE, self.PALLET),
                         'Missing: Independent confirmation of ARR, customer count, and gross margin; customer '
                         'acquisition cost and payback period; a confirmed cash balance and burn rate; and evidence of '
                         'whether existing customers add sites, and under what conditions.')
        alternate = 'A reviewer could ask: Is it known whether the expansion trend seen among current customers will last?'
        self.assertEqual(strip_unsupported_inferences(alternate, self.PALLET),
                         'A reviewer could ask: Is it known whether current customers expand their use, and under what '
                         'conditions?')

    def test_control_an_expansion_the_deck_states_stays(self):
        items = self.PALLET + [item('S30', 'Existing customers added 12 sites in 2026', 'Traction')]
        self.assertEqual(strip_unsupported_inferences(self.UPSIDE, items), self.UPSIDE)

    BASE = ('Disclosed: The company states January–September 2026 revenue of $560,000, up from 2025 full-year revenue '
            'of $310,000 [S4, S3], with a 2025 net loss of $1.2 million [S13] and 11 paying customers across 23 '
            'warehouse sites [S6].')

    def test_two_periods_of_different_length_are_listed_not_compared(self):
        self.assertEqual(strip_unsupported_wording(self.BASE, self.PALLET),
                         'Disclosed: The company states January–September 2026 revenue of $560,000 and 2025 full-year '
                         'revenue of $310,000 [S4, S3], with a 2025 net loss of $1.2 million [S13] and 11 paying '
                         'customers across 23 warehouse sites [S6].')
        text = ('The company states $560,000 of revenue for January–September 2026 [S4] compared with $310,000 for 2025 '
                '[S3], showing year-on-year growth, though neither figure was confirmed by an external source.')
        self.assertEqual(strip_unsupported_wording(text, self.PALLET),
                         'The company states $560,000 of revenue for January–September 2026 [S4] and $310,000 for 2025 '
                         '[S3], though neither figure was confirmed by an external source.')

    def test_control_equal_periods_may_still_be_compared(self):
        items = self.PALLET + [item('S30', '2024 revenue: $150,000', 'Revenue')]
        text = 'The company states 2025 revenue of $310,000, up from 2024 revenue of $150,000 [S3, S30].'
        self.assertEqual(strip_unsupported_wording(text, items), text)


class FixtureFecf1fdTests(SimpleTestCase):
    """Fixture order 3f15b454 (Pallet) at fecf1fd, replayed from its capture. The model read a growth story off two
    totals and attributed an expansion reading to the deck (stage 1, never caught), and the unnamed-check rule dropped
    [C2] from two statements about customer figures (stage 5)."""

    PALLET = Fixture1447ed4Tests.PALLET
    EXPANDS = item('S30', 'Existing customers added 12 sites in 2026', 'Traction')

    # 1. Growth drivers and the site distribution are open questions unless the deck states them
    BM = ('Growth appears to be driven by adding both new enterprise customers and additional warehouse sites per '
          'customer: the company states 11 paying customers across 23 warehouse sites [S6], implying an average of '
          'approximately two sites per customer as stated in the deck, though the deck itself does not calculate or '
          'state that average.')
    QUESTION = 'The deck does not state whether growth comes from new customers, additional sites at existing customers, or both.'
    AVERAGE = ('(calculated from the stated totals: about 2.1 sites per customer; the deck does not state how sites are '
               'spread across customers)')

    def test_a_growth_story_read_off_two_totals_becomes_a_question_and_a_labelled_calculation(self):
        self.assertEqual(strip_unsupported_inferences(self.BM, self.PALLET),
                         f'{self.QUESTION} The company states 11 paying customers across 23 warehouse sites [S6] '
                         f'{self.AVERAGE}.')

    def test_growth_driver_variants(self):
        for text, expected in (
                ('Revenue growth is driven primarily by site additions at existing customers [S6].',
                 f'{self.QUESTION} The company states “11 paying customers across 23 warehouse sites” [S6].'),
                ('ARR is $840,000 as of September 30, 2026 [S2], with growth driven by new logos and site expansion.',
                 f'ARR is $840,000 as of September 30, 2026 [S2]. {self.QUESTION}'),
                ('Disclosed: Growth is driven by site additions: the company states 23 warehouse sites across 11 '
                 'customers [S6].',
                 f'Disclosed: {self.QUESTION} The company states 23 warehouse sites across 11 customers [S6].')):
            with self.subTest(text=text):
                self.assertEqual(strip_unsupported_inferences(text, self.PALLET), expected)

    def test_a_calculated_average_is_labelled_and_a_typical_customer_is_not_claimed(self):
        text = ('The company states 11 paying customers across 23 warehouse sites [S6], which works out to an average of '
                '2 sites per customer.')
        self.assertEqual(strip_unsupported_inferences(text, self.PALLET),
                         f'The company states 11 paying customers across 23 warehouse sites [S6] {self.AVERAGE}.')
        text = 'The company states 11 paying customers across 23 warehouse sites [S6], implying the typical customer runs two sites.'
        self.assertEqual(strip_unsupported_inferences(text, self.PALLET),
                         'The company states 11 paying customers across 23 warehouse sites [S6].')

    def test_controls_growth_the_deck_states_stays(self):
        items = self.PALLET + [self.EXPANDS]
        self.assertEqual(strip_unsupported_inferences(self.BM.split(':', 1)[0] + ' [S30].', items),
                         self.BM.split(':', 1)[0] + ' [S30].')
        spread = [i for i in self.PALLET if i.ref != 'S6'] + [
            item('S6', '11 paying customers across 23 warehouse sites; 8 of 11 customers operate more than one site',
                 'Traction')]
        text = ('The company states 11 paying customers across 23 warehouse sites [S6], implying an average of about two '
                'sites per customer.')
        self.assertEqual(strip_unsupported_inferences(text, spread), text)

    # 2. "which it presents as" is an attribution like "which the company presents as"
    def test_an_attribution_by_pronoun_is_removed_and_the_figure_stays(self):
        for text in ('The company states 118% net revenue retention over the trailing 12 months [S16], which it presents '
                     'as an indicator of expansion within existing accounts.',
                     'The company states 118% net revenue retention over the trailing 12 months [S16], which they '
                     'describe as evidence of upsell into existing accounts.'):
            with self.subTest(text=text):
                for guard in (strip_unsupported_inferences, strip_unsupported_wording):
                    self.assertEqual(guard(text, self.PALLET), 'The company states 118% net revenue retention over the '
                                                               'trailing 12 months [S16].')

    def test_control_an_attribution_the_deck_supports_stays(self):
        items = self.PALLET + [item('S31', 'Expansion: existing customers added 12 sites in 2026', 'Traction')]
        text = 'Retention is 118% over the trailing 12 months [S16], which it presents as evidence of expansion [S31].'
        self.assertEqual(strip_unsupported_inferences(text, items), text)

    # 3. A statement about customer figures keeps the customer-count check
    def test_customer_figures_keep_the_customer_check(self):
        for text in ('2. All revenue, customer, ARR, and funding figures were checked against external sources and no '
                     'external evidence could be found to confirm or contradict any of them [C1, C2, C4, C5, C6].',
                     'Disclosed: The 2025 net loss of $1.2 million against $310,000 in 2025 revenue [S13, S3] indicates '
                     'operating costs well in excess of revenues; burn rate and cash on hand are not disclosed; no '
                     'external evidence corroborates any financial or customer metric [C2, C4, C5, C6]; the patent is '
                     'only pending [S23].',
                     'No external source confirmed any financial or traction figure [C1, C2, C4].'):
            with self.subTest(text=text):
                self.assertEqual(strip_unsupported_wording(text, self.PALLET), text)

    def test_control_a_financial_only_statement_loses_the_customer_check(self):
        for text, expected in (
                ('All revenue, ARR, and funding figures were checked against external sources [C1, C2, C4, C5, C6].',
                 'All revenue, ARR, and funding figures were checked against external sources [C1, C4, C5, C6].'),
                ('No external evidence confirmed any financial figure [C1, C2, C4].',
                 'No external evidence confirmed any financial figure [C1, C4].'),
                ('Revenue and customer acquisition cost figures were checked [C2, C4].',
                 'Revenue and customer acquisition cost figures were checked [C4].')):
            with self.subTest(text=text):
                self.assertEqual(strip_unsupported_wording(text, self.PALLET), expected)


class Fixture5920778Tests(SimpleTestCase):
    """Fixture order d01220fd (Pallet) at 5920778, replayed from its capture. Stage 5 turned the model's "it is not
    stated as the as-of date" about a round's close date into "not found in the statements extracted from the deck as
    the as-of date", and the stage-4 fallback deleted three valid sentences as false disclosure gaps: a missing sales
    hiring plan read as the headcount, "no external evidence" read as no customer count, and "requires no new hardware
    ... a specific, stated commercial structure" read as no setup fee."""

    PALLET = FixtureFecf1fdTests.PALLET + [
        item('S7', '$750,000 pre-seed from angel investors, closed June 2024', 'Funding'),
        item('S8', 'Raising $4.0 million seed round on a SAFE', 'Funding'),
        item('S11', 'One-time setup fee: $1,500 per site', 'Revenue'),
        item('S20', 'Use of funds: 45% engineering, 35% sales and marketing, 20% working capital', 'Funding'),
        item('S23', 'Patent pending', 'Product')]
    DAY = datetime.date(2026, 12, 15)

    # 1. The round's close date, rendered from the record (Financial Analysis, stage 1 through stage 5)
    FUNDING = ('• Funding previously reported: The company states a $750,000 pre-seed from angel investors, described as '
               'closed June 2024 [S7]. This figure was checked but no external evidence was found [C1]. The deck states '
               'that June 2024 date but it is not stated as the as-of date for the amount.')
    CLOSED = 'The deck states that the $750,000 pre-seed round closed in June 2024 [S7].'

    def stage5(self, text):
        return narrow_absences(cite_stated_figures(render_close_dates(text, self.PALLET), self.PALLET), self.PALLET, False)

    def test_stage5_keeps_the_cited_close_date_in_a_complete_sentence(self):
        out = self.stage5(self.FUNDING)
        self.assertEqual(out, self.FUNDING.rsplit(' The deck', 1)[0] + ' ' + self.CLOSED)
        self.assertNotIn('as-of', out)
        self.assertNotIn('not found in the statements extracted', out)
        self.assertEqual(self.stage5(out), out)

    def test_close_date_remark_variants(self):
        lead = 'The company states a $750,000 pre-seed from angel investors [S7]. '
        for remark in ('June 2024 is given as the closing date, not as an as-of date for the amount.',
                       'That date is not stated as the as-of date for the $750,000.',
                       'The June 2024 date is the close date, not the reporting date of the amount [S7].',
                       'The deck gives June 2024 but not as the as-of date for the round [C1].'):
            with self.subTest(remark=remark):
                self.assertEqual(self.stage5(lead + remark), lead + self.CLOSED)

    def test_controls_an_as_of_date_for_a_balance_or_metric_stays(self):
        cash = self.PALLET + [item('S9', 'Cash on hand: $1.9 million as of June 2024', 'Financials')]
        for text in (
                # A balance's own as-of date, in the month the round closed.
                'The company states cash on hand of $1.9 million as of June 2024 [S9]; that as-of date is more than '
                'two years before the report date.',
                # A metric's reporting date.
                'ARR of $840,000 is stated as of September 30, 2026 [S2], the as-of date the deck gives for the figure.',
                # A round with no close date.
                'The company is raising a $4.0 million seed round on a SAFE [S8]; no as-of date applies to it.'):
            with self.subTest(text=text):
                self.assertEqual(render_close_dates(text, cash), text)
        # "not stated as" describes; a missing figure is still narrowed to what extraction read.
        self.assertEqual(narrow_absences('Cash on hand is not stated.', self.PALLET, False),
                         'Cash on hand is not found in the statements extracted from the deck.')
        self.assertEqual(narrow_absences('The figure is not stated as audited.', self.PALLET, False),
                         'The figure is not stated as audited.')

    # 2. The three stage-4 deletions (captured lines, 03_repair_response)
    BM = ('The company states 9 full-time employees as of September 2026 [S5]; the stated use of proceeds for the current '
          'raise allocates 35% to sales and marketing and 45% to engineering [S20], but customer acquisition cost and '
          'sales headcount plans are not disclosed.')
    POINT = ('- The company states that its product requires no new hardware and installs on a site in under two weeks '
             '[S22], and that the annual subscription is $6,000 per warehouse site per year with a one-time setup fee of '
             '$1,500 per site [S10, S11], providing a specific, stated commercial and deployment structure.')
    CONCERN = ('- No external evidence was found for any of the key figures checked—ARR, revenues, customer count, '
               'employee count, and prior funding [C1, C2, C3, C4, C5, C6]—meaning the entire financial and operational '
               'picture rests solely on deck-stated figures with no independent corroboration.')

    def gaps(self, key, text):
        return [(p.kind, p.detail) for p in problems({key: text}, self.PALLET, self.DAY) if p.kind == 'false_gap']

    def test_the_three_captured_lines_are_not_false_gaps(self):
        for key, text in (('business_model_analysis', self.BM), ('supported_points', self.POINT),
                          ('open_concerns', self.CONCERN)):
            with self.subTest(key=key):
                self.assertEqual(self.gaps(key, text), [])
                out, _ = apply_fallbacks({key: text}, self.PALLET, self.DAY)
                self.assertEqual(out[key], text)

    def test_the_supported_point_keeps_its_claims_and_citations_when_rebuilt(self):
        out = render_supported_points(self.POINT, self.PALLET)
        self.assertEqual(out, '- The company states “No new hardware: installs on a site in under two weeks” [S22]; '
                              '“Annual subscription: $6,000 per warehouse site per year” [S10]; “One-time setup fee: '
                              '$1,500 per site” [S11].')

    def test_the_restored_concern_counts_its_checks_after_the_participle(self):
        self.assertEqual(fix_check_tallies(self.CONCERN, self.PALLET), self.CONCERN.replace(
            'key figures checked—', 'key figures checked (six of the seven checked claims)—'))

    def test_controls_a_genuine_false_disclosure_gap_is_still_flagged(self):
        for text, topic in (
                ('Headcount is not disclosed.', 'headcount'),
                ("The company's total headcount is not disclosed in the deck.", 'headcount'),
                ('Employee count is not disclosed, and no external evidence was found [C3].', 'headcount'),
                ('No customer count is disclosed.', 'customer count'),
                ('No customer count or employee count is provided, so no external evidence could be sought.',
                 'customer count'),
                ('Neither the setup fee nor the subscription price is stated.', 'setup fee')):
            with self.subTest(text=text):
                self.assertIn(topic, ' '.join(d for _, d in self.gaps('business_model_analysis', text)))

    def test_controls_confirmation_and_plans_are_not_disclosure(self):
        for text in ('No independent confirmation of the customer count or headcount is available [C2, C3].',
                     'No external evidence was found for the customer count or employee count [C2, C3].',
                     'Hiring plans and engineering headcount by function are not disclosed [S20].',
                     'Headcount targets for 2027 are not stated [S5].',
                     'All figures are deck-stated and no customer count was confirmed externally [C2].'):
            with self.subTest(text=text):
                self.assertEqual(self.gaps('open_concerns', text), [])


class Fixture039e2abTests(SimpleTestCase):
    """Fixture order c4b8a5fa (Pallet) at 039e2ab, replayed from its capture. Stage 5 removed an expansion reading
    together with the list items after it ([S6], [S2], [S3]); stage 4 cited gross margin to the retention slide because
    an earlier uncited clause named retention, and deleted a true gap for the January–September 2026 net loss because
    slide 8 states the 2025 one. A second pass changed the Downside check count once adjacent groups merged."""

    PALLET = Fixture5920778Tests.PALLET + [
        item('S21', 'Goal: reach $2.5 million ARR by end of 2027', 'Targets'),
        item('S30', 'Q2 2026 revenue: $200,000', 'Revenue'), item('S31', 'Q3 2026 revenue: $250,000', 'Revenue')]
    DAY = datetime.date(2026, 12, 15)

    def stage5(self, text):
        return strip_unsupported_wording(strip_unsupported_inferences(text, self.PALLET), self.PALLET)

    # 1. Upside: the inferences go, the cited facts stay, ARR and period revenue are separate metrics
    UPSIDE = ('Disclosed: The company states 118% net revenue retention (trailing 12 months) [S16], 23 warehouse sites '
              'across 11 customers suggesting multi-site expansion [S6], and ARR of $840,000 as of September 30, 2026 [S2] '
              'against 2025 revenue of $310,000 [S3], implying significant year-on-year growth in deck-reported figures.')

    def test_removing_the_readings_keeps_every_cited_fact(self):
        self.assertEqual(self.stage5(self.UPSIDE),
                         'Disclosed: The company states 118% net revenue retention over the trailing 12 months [S16], 23 '
                         'warehouse sites across 11 customers [S6], and ARR of $840,000 as of September 30, 2026 [S2] and '
                         '2025 revenue of $310,000 [S3].')

    def test_an_expansion_reading_in_a_list_keeps_the_next_item(self):
        out = self.stage5('The company states a 71% gross margin for January–September 2026 [S12], 23 warehouse sites '
                          'across 11 customers indicating multi-site expansion [S6], and 118% net revenue retention over '
                          'the trailing 12 months [S16].')
        self.assertNotIn('expansion', out)
        for ref in ('[S12]', '[S6]', '[S16]'):
            self.assertIn(ref, out)
        self.assertIn('118% net revenue retention', out)

    def test_control_a_reading_does_not_move_its_citation_onto_another_fact(self):
        out = strip_unsupported_inferences('Revenue was $560,000 for January–September 2026 [S4] across nine months, '
                                           'suggesting accelerating demand from enterprise logistics buyers [S21].', self.PALLET)
        self.assertNotIn('[S21]', out)
        self.assertIn('$560,000 for January–September 2026 [S4]', out)

    def test_a_date_numeral_is_not_an_amount(self):
        from .memo_synthesis import _figure_tokens
        self.assertEqual(_figure_tokens('ARR of $840,000 as of September 30, 2026'), ['840000'])
        self.assertEqual(_figure_tokens('cash of $1.8 million at 30 June 2026'), ['1.8'])
        self.assertEqual(_figure_tokens('installed on the 15th of March 2026 at 30 sites'), ['30'])
        self.assertEqual(_figure_tokens('23 warehouse sites across 11 customers'), ['23', '11'])

    def test_run_rate_and_period_revenue_are_separate_metrics(self):
        self.assertEqual(strip_unsupported_wording('ARR of $840,000 as of September 30, 2026 [S2] against 2025 revenue of '
                                                   '$310,000 [S3].', self.PALLET),
                         'ARR of $840,000 as of September 30, 2026 [S2] and 2025 revenue of $310,000 [S3].')
        # Control: one metric over periods of one length is a valid comparison and stays.
        text = 'Q3 2026 revenue of $250,000 [S31] against Q2 2026 revenue of $200,000 [S30].'
        self.assertEqual(strip_unsupported_wording(text, self.PALLET), text)

    # 2. Citations stay with their own clause; a gap for another period is true
    MISSING = ('Missing: Independent confirmation of ARR, revenue, and net revenue retention figures; customer acquisition '
               'cost and sales cycle data; and evidence that the 71% gross margin [S12] is sustainable at scale.')
    NET_LOSS = ('• Net loss: The company states a 2025 net loss of $1.2 million [S13]. No net loss figure for the '
                'January–September 2026 period is stated in the deck.')

    def kinds(self, key, text):
        return [(p.kind, p.detail) for p in problems({key: text}, self.PALLET, self.DAY)]

    def test_gross_margin_keeps_its_own_citation(self):
        self.assertEqual(self.kinds('upside_scenario', self.MISSING), [])
        out, _ = apply_fallbacks({'upside_scenario': self.MISSING}, self.PALLET, self.DAY)
        self.assertEqual(out['upside_scenario'], self.MISSING)

    def test_citation_controls(self):
        # A word cited in its own clause to an item that does not state it is still caught.
        found = self.kinds('upside_scenario', 'ARR of $840,000 and net revenue retention of 118% [S2].')
        self.assertTrue(any(k == 'citation' and 'S16' in d for k, d in found), found)
        # Valid multi-source citations raise nothing.
        for text in ('The company states 118% net revenue retention and a 71% gross margin [S16, S12].',
                     'The company states 118% net revenue retention [S16]; gross margin is 71% for January–September '
                     '2026 [S12].'):
            with self.subTest(text=text):
                self.assertEqual([k for k, _ in self.kinds('upside_scenario', text) if k == 'citation'], [])

    def test_a_gap_for_another_period_is_kept(self):
        self.assertEqual(self.kinds('financial_analysis', self.NET_LOSS), [])
        out, _ = apply_fallbacks({'financial_analysis': self.NET_LOSS}, self.PALLET, self.DAY)
        self.assertEqual(out['financial_analysis'], self.NET_LOSS)

    def test_control_a_gap_the_same_period_contradicts_is_flagged(self):
        for text in ('No net loss figure for 2025 is stated in the deck.', 'Net loss is not disclosed.'):
            with self.subTest(text=text):
                self.assertTrue(any(k == 'false_gap' and 'S13' in d for k, d in self.kinds('financial_analysis', text)))

    # 3. The Downside count and citations are the same on every pass
    DOWNSIDE = ('Disclosed: The company states a 2025 net loss of $1.2 million on $310,000 of revenue [S13][S3]; no burn '
                'rate, cash on hand, or runway figure was found in the statements extracted from the deck; and all checked '
                'financial claims returned no external evidence [C1][C2][C4][C5][C6].')

    def passes(self, text):
        return fix_check_tallies(expand_ref_ranges(strip_unsupported_wording(text, self.PALLET)), self.PALLET)

    def test_the_downside_count_is_stable_and_matches_its_scope(self):
        once = self.passes(self.DOWNSIDE)
        self.assertIn('all checked financial claims (four of the seven checked claims) returned no external evidence '
                      '[C1, C4, C5, C6].', once)
        self.assertEqual(self.passes(once), once)
        merged = self.DOWNSIDE.replace('[C1][C2][C4][C5][C6]', '[C1, C2, C4, C5, C6]')
        self.assertEqual(self.passes(merged).split('; and ')[-1], once.split('; and ')[-1])

    def test_control_customer_count_in_scope_keeps_c2(self):
        text = self.DOWNSIDE.replace('financial claims', 'financial and customer-count claims')
        once = self.passes(text)
        self.assertIn('(five of the seven checked claims) returned no external evidence [C1, C2, C4, C5, C6].', once)
        self.assertEqual(self.passes(once), once)


class Fixture82f7a8aTests(SimpleTestCase):
    """Fixture order 52478ad9 (Pallet) at 82f7a8a, replayed from its capture. The model cited the checks as "[C1–C6]"
    for "Revenue, ARR, and customer count figures"; ranges were expanded only after the rule that drops checks the
    text does not name, so [C1] (funding) and [C3] (headcount) stayed. And Risk 5 and Open Concerns said the 2.1% and
    $180 problem figures had "no source cited" where slide 2 gives the 2.1% figure's source as the company's survey."""

    SURVEY = 'Pallet Ledger survey of 40 warehouse operators, May 2026'
    PALLET = [i for i in Fixture039e2abTests.PALLET if i.ref not in ('S1', 'S17', 'S18')] + [
        replace(item('S17', 'Mid-size 3PL warehouses lose an estimated 2.1% of shipped inventory value to mis-picks',
                     'Problem'), stated_source=SURVEY),
        item('S18', 'Mis-picks cause chargebacks from retail customers averaging $180 per incident', 'Problem'),
        item('S1', '$4.1 billion', 'Market')]
    DAY = datetime.date(2026, 12, 15)

    def passes(self, text):
        return fix_check_tallies(expand_ref_ranges(strip_unsupported_wording(text, self.PALLET)), self.PALLET)

    # 1. Ranges, adjacent brackets and explicit lists are one citation
    CHECKS = ('1. No external validation of any financial figure: Revenue, ARR, and customer count figures were checked '
              'against external sources; no external evidence was found for any of them {refs}. Gross margin [S12] and net '
              'loss [S13] are deck-reported figures that were not checked.',
              '- Revenue, ARR, and customer count figures were checked against external sources and no corroboration was '
              'found {refs}; gross margin [S12] and net loss [S13] are deck-reported and were not checked.',
              'Disclosed: Revenue, ARR, and customer count figures were checked and no external evidence was found for any '
              'of them {refs}; gross margin [S12] and net loss [S13] are deck-reported and unchecked.')
    FORMS = ('[C1–C6]', '[C1][C2][C3][C4][C5][C6]', '[C1, C2, C3, C4, C5, C6]')

    def test_checks_the_text_does_not_name_are_dropped_whatever_the_citation_form(self):
        for template in self.CHECKS:
            outs = [self.passes(template.format(refs=form)) for form in self.FORMS]
            with self.subTest(template=template[:40]):
                self.assertEqual(len(set(outs)), 1, outs)
                self.assertIn('[C2, C4, C5, C6]', outs[0])
                self.assertNotIn('C1', outs[0])
                self.assertEqual(self.passes(outs[0]), outs[0])

    def test_ranges_are_read_before_validation(self):
        text = 'Disclosed: Revenue figures were checked [C1–C6].'
        out, _ = apply_fallbacks({'downside_scenario': text}, self.PALLET, self.DAY)
        self.assertNotIn('–', out['downside_scenario'])
        self.assertEqual([p for p in problems({'downside_scenario': text}, self.PALLET, self.DAY)
                          if p.kind == 'unknown_ref'], [])

    def test_controls_funding_and_headcount_named_keep_their_checks(self):
        for form in self.FORMS:
            text = (f'Revenue, ARR, customer count, funding raised, and headcount figures were checked and no external '
                    f'evidence was found {form}.')
            with self.subTest(form=form):
                self.assertIn('[C1, C2, C3, C4, C5, C6]', self.passes(text))
        # A heading is the scope when the statement after it names no check.
        text = 'Financial checks: none was corroborated [C1–C6].'
        self.assertIn('[C1, C4, C5, C6]', self.passes(text))

    # 2. Each figure keeps the source the deck gives it
    SLIDE_2 = ('Problem\nMid-size 3PL warehouses lose an estimated 2.1% of shipped inventory value to\nmis-picks\n'
               'Source: Pallet Ledger survey of 40 warehouse operators, May 2026\n'
               'Mis-picks cause chargebacks from retail customers averaging $180 per incident\n')

    def test_slide_2_source_belongs_to_the_line_above_it(self):
        from .deck_lines import stated_source
        self.assertEqual(stated_source(self.SLIDE_2, self.PALLET[-3].statement), self.SURVEY)
        self.assertEqual(stated_source(self.SLIDE_2, self.PALLET[-2].statement), '')
        inline = 'Market\nThe market is worth $4.1 billion (Source: Gartner, 2025)\n'
        self.assertEqual(stated_source(inline, 'The market is worth $4.1 billion'), 'Gartner, 2025')
        self.assertEqual(stated_source('Traction\n11 paying customers\nLargest customer: 31% of ARR\n',
                                       '11 paying customers across 23 warehouse sites'), '')

    RENDERED = ('The deck attributes “Mid-size 3PL warehouses lose an estimated 2.1% of shipped inventory value to '
                'mis-picks” [S17] to “Pallet Ledger survey of 40 warehouse operators, May 2026”, the company\'s own survey, '
                'which is not independent confirmation; no source for “Mis-picks cause chargebacks from retail customers '
                'averaging $180 per incident” [S18] was found in the statements extracted from the deck.')

    def attribute(self, text):
        from .memo_synthesis import attribute_stated_sources
        return attribute_stated_sources(text, self.PALLET, 'Pallet Ledger, Inc.')

    def test_a_blanket_no_source_is_rendered_per_figure(self):
        for text, lead in (
                ('5. Unverified problem-size claims: The 2.1% inventory loss rate and $180 average chargeback figure are '
                 'deck-reported with no source cited [S17, S18], meaning the scale of the problem the product addresses '
                 'rests on unverified assertions.', '5. Unverified problem-size claims: '),
                ('- The 2.1% inventory mis-pick loss rate and $180 chargeback average [S17, S18], which underpin the '
                 'product\'s value proposition, are deck-reported with no cited source, leaving the problem-scale framing '
                 'unverifiable from available evidence.', '- '),
                ('The source of the mis-pick loss estimate (2.1% of shipped inventory value) and chargeback average ($180 '
                 'per incident) is not found in the statements extracted from the deck; both figures are deck-reported '
                 '[S17, S18].', '')):
            with self.subTest(text=text[:40]):
                self.assertEqual(self.attribute(text), lead + self.RENDERED)

    def test_controls_no_stated_source_and_independent_confirmation_stay(self):
        for text in ('The company states a market size of $4.1 billion [S1] with no stated source.',
                     'The $180 chargeback figure [S18] is unsourced.',
                     'The 2.1% figure [S17] has no third-party source, and no independent check was run.',
                     'Which source supports the 2.1% loss estimate [S17] beyond the company survey?'):
            with self.subTest(text=text):
                self.assertEqual(self.attribute(text), text)

    def test_control_figures_with_different_sources_are_attributed_separately(self):
        from .memo_synthesis import attribute_stated_sources
        items = self.PALLET + [replace(item('S40', 'Mid-size 3PL market: $4.1 billion', 'Market'),
                                       stated_source='Gartner Logistics Report, 2025')]
        out = attribute_stated_sources('Both the 2.1% loss rate [S17] and the market size [S40] have no cited source.',
                                       items, 'Pallet Ledger, Inc.')
        self.assertIn('[S17] to “Pallet Ledger survey of 40 warehouse operators, May 2026”, the company\'s own survey', out)
        self.assertIn('[S40] to “Gartner Logistics Report, 2025”; that source was not checked', out)

    def test_supported_points_carry_the_stated_source(self):
        out = render_supported_points('- The company states a 2.1% loss rate [S17].', self.PALLET)
        self.assertIn('[S17] (source stated in the deck: “Pallet Ledger survey of 40 warehouse operators, May 2026”)', out)


class Fixture3efb174Tests(SimpleTestCase):
    """Fixture order 2e86bcad (Pallet) at 3efb174, replayed from its capture. From the initial draft: Business Model
    said the 118% net revenue retention [S16] was something "which the company states indicates expansion within
    existing customers" (slide 4 states only the figure), and Base spoke of "the stated revenue growth" where slide 8
    gives revenue for two different periods. Both survived every guard: an NRR record counted as stating expansion, and
    the ARR run rate counted as a second year of revenue."""

    # Without the two quarterly revenue records an earlier control adds (S30, S31): those are comparable periods.
    PALLET = [i for i in Fixture82f7a8aTests.PALLET
              if i.ref not in ('S2', 'S3', 'S4', 'S6', 'S13', 'S16', 'S30', 'S31')] + [
        item('S2', 'Annual recurring revenue (ARR): $840,000 as of September 30, 2026', 'Revenue'),
        item('S3', '2025 revenue: $310,000', 'Revenue'),
        item('S4', 'January–September 2026 revenue: $560,000', 'Revenue'),
        item('S6', '11 paying customers across 23 warehouse sites', 'Traction'),
        item('S13', '2025 net loss: $1.2 million', 'Financials'),
        item('S16', 'Net revenue retention: 118% (trailing 12 months)', 'Traction')]

    def wording(self, text, items=None):
        return strip_unsupported_wording(text, items or self.PALLET)

    def assertStable(self, out, items=None):
        self.assertEqual(self.wording(out, items), out)

    # 1. An interpretation attributed to the company only where its record states it
    BUSINESS = ('The company states 23 warehouse sites across 11 customers [S6]. Growth would depend on adding customers '
                'and sites; the company states a 118% net revenue retention rate over the trailing 12 months [S16], which '
                'the company states indicates expansion within existing customers, though no item defines this metric\'s '
                'methodology.')

    def test_the_exact_business_model_excerpt(self):
        out = self.wording(self.BUSINESS)
        self.assertIn('the company states a 118% net revenue retention rate over the trailing 12 months [S16], though no '
                      'item defines this metric\'s methodology. The deck does not explain what drove retention.', out)
        self.assertNotIn('expansion', out)
        self.assertNotIn('indicates', out)
        self.assertStable(out)

    def test_variants_of_an_unstated_reading_are_dropped(self):
        for text in (
                'The company states 118% net revenue retention [S16], which the company says shows expansion within '
                'existing accounts.',
                'The company states 118% net revenue retention [S16], and the company states this reflects customers '
                'adding warehouse sites.',
                'The company states 118% net revenue retention, which management believes demonstrates strong upsell '
                '[S16].',
                'The company states 118% net revenue retention [S16], which the deck claims is evidence of product-led '
                'expansion.',
                'The company states 118% net revenue retention [S16], indicating multi-site expansion.'):
            with self.subTest(text=text):
                out = self.wording(text)
                self.assertIn('118% net revenue retention', out)
                self.assertIn('[S16]', out)
                for word in ('expansion', 'upsell', 'adding', 'reflects', 'shows', 'demonstrates', 'multi-site'):
                    self.assertNotIn(word, out)
                self.assertStable(out)

    def test_control_an_interpretation_the_record_states_is_kept(self):
        items = self.PALLET + [item('S40', 'Net revenue retention: 125%, driven by customers adding warehouse sites',
                                    'Traction')]
        text = ('The company states 125% net revenue retention [S40], which the company states is driven by customers '
                'adding warehouse sites.')
        self.assertEqual(self.wording(text, items), text)

    def test_control_a_reading_that_is_not_attributed_to_the_company_is_left_to_its_own_rule(self):
        text = 'The company states 11 paying customers across 23 warehouse sites [S6], which the company states.'
        self.assertEqual(self.wording(text), text)

    def test_management_is_asked_what_drove_retention_once(self):
        from .memo_synthesis import ask_unstated_drivers
        sections = {'business_model_analysis': self.wording(self.BUSINESS),
                    'questions_for_management': '- How is the 118% net revenue retention calculated [S16]?'}
        out = ask_unstated_drivers(sections['questions_for_management'], sections, self.PALLET)
        self.assertEqual(out, '- How is the 118% net revenue retention calculated [S16]?\n'
                              '- What drove the reported 118% NRR over the trailing 12 months [S16]?')
        self.assertNotIn('site', out.split('\n')[-1])
        self.assertEqual(ask_unstated_drivers(out, dict(sections, questions_for_management=out), self.PALLET), out)
        # No question where the memo states no unstated driver, or one already asks what drove it.
        self.assertEqual(ask_unstated_drivers('- Q?', {'business_model_analysis': 'Text [S16].'}, self.PALLET), '- Q?')
        asked = '- What drove the 118% retention [S16]?'
        self.assertEqual(ask_unstated_drivers(asked, dict(sections, questions_for_management=asked), self.PALLET), asked)

    # 2. Revenue for two periods is not stated growth
    BASE = ('Missing: Verified financials, current cash on hand, burn rate, and a disclosed customer acquisition cost; '
            'without these, the relationship between the stated revenue growth and the stated losses cannot be fully '
            'assessed.')
    FIGURES = '($310,000 for full-year 2025 [S3]; $560,000 for January–September 2026 [S4])'

    def test_the_exact_base_scenario_excerpt(self):
        out = self.wording(self.BASE)
        self.assertEqual(out, self.BASE.replace('the stated revenue growth',
                                                f'the stated revenue figures {self.FIGURES}'))
        self.assertStable(out)

    def test_growth_premises_in_scenarios_and_questions(self):
        for text, expected in (
                ('Base: the reported revenue increase does not offset the losses.',
                 f'Base: the stated revenue figures {self.FIGURES} does not offset the losses.'),
                ('A reviewer could ask: how is the growth in revenue funded given the 2025 net loss [S13]?',
                 f'A reviewer could ask: how is the stated revenue figures {self.FIGURES} funded given the 2025 net loss '
                 '[S13]?'),
                ('- How does the company plan to sustain its revenue growth while narrowing the 2025 net loss of $1.2 '
                 'million [S13]?',
                 f'- How does the company plan to sustain its revenue figures {self.FIGURES} while narrowing the 2025 '
                 'net loss of $1.2 million [S13]?'),
                ('- What explains the growing revenue alongside the 2025 net loss [S13]?',
                 f'- What explains the stated revenue figures {self.FIGURES} alongside the 2025 net loss [S13]?')):
            with self.subTest(text=text):
                out = self.wording(text)
                self.assertEqual(out, expected)
                self.assertNotRegex(out, r'(?i)\bgrowth|growing|increase\b')
                self.assertStable(out)

    def test_control_a_growth_mechanism_is_not_a_premise(self):
        for text in ('Growth in revenue is therefore a function of the number of warehouse sites contracted.',
                     'Revenue increase would come from adding warehouse sites at $6,000 per site per year [S10].'):
            with self.subTest(text=text):
                self.assertEqual(self.wording(text), text)

    def test_control_a_neutral_revenue_and_losses_question_is_unchanged(self):
        text = ('- The 2025 net loss of $1.2 million [S13] is roughly four times the stated 2025 revenue of $310,000 [S3]; '
                'what were the primary cost drivers, and how has the cost structure changed in 2026?')
        self.assertEqual(self.wording(text), text)

    def test_control_a_trend_the_deck_reports_is_kept(self):
        items = self.PALLET + [item('S41', 'Revenue grew 81% from 2024 to 2025', 'Revenue')]
        text = 'Missing: the relationship between the stated revenue growth [S41] and the stated losses.'
        self.assertEqual(self.wording(text, items), text)

    def test_control_two_full_years_of_revenue_keep_the_comparison(self):
        items = self.PALLET + [item('S42', '2024 revenue: $120,000', 'Revenue')]
        text = 'Missing: the relationship between the revenue growth and the stated losses.'
        self.assertEqual(self.wording(text, items), text)

    # 3. The citation-range and survey-attribution fixes still hold on this fixture
    def test_ranges_and_sources_still_hold(self):
        checks = Fixture82f7a8aTests('test_checks_the_text_does_not_name_are_dropped_whatever_the_citation_form')
        checks.test_checks_the_text_does_not_name_are_dropped_whatever_the_citation_form()
        sources = Fixture82f7a8aTests('test_a_blanket_no_source_is_rendered_per_figure')
        sources.test_a_blanket_no_source_is_rendered_per_figure()


class Fixture6bbe35fTests(SimpleTestCase):
    """Fixture order 997863e9 (Pallet) at 6bbe35f, replayed from 01_initial. Five statements from the initial draft
    assigned evidence to the wrong claim: the 40-operator survey (slide 2's Source line, under the 2.1% figure only)
    claimed for the $180 chargeback figure too; ARR $840,000 and $6,000 a site called consistent with 23 sites (it is
    140 at that price); $4.1 billion called the addressable market (slide 5: "U.S. warehouse management software
    market"); ARR labelled "Revenue (annual)"; and gross margin and net loss grouped under the revenue and ARR checks
    [C4, C5, C6]. Each is now rendered from the figure's own record."""

    SURVEY = 'Pallet Ledger survey of 40 warehouse operators, May 2026'
    MARKET = 'U.S. warehouse management software market: $4.1 billion'
    PALLET = [i for i in Fixture3efb174Tests.PALLET
              if i.ref not in ('S1', 'S10', 'S12', 'S17', 'S18', 'C2', 'C4', 'C5', 'C6', 'C7')] + [
        item('S1', MARKET, 'Market'),
        item('S10', 'Annual subscription: $6,000 per warehouse site per year', 'Revenue'),
        item('S12', 'Gross margin: 71% for January–September 2026', 'Revenue'),
        replace(item('S17', 'Mid-size 3PL warehouses lose an estimated 2.1% of shipped inventory value to mis-picks',
                     'Problem'), stated_source=SURVEY),
        item('S18', 'Mis-picks cause chargebacks from retail customers averaging $180 per incident', 'Problem'),
        item('C2', '11 paying customers across 23 warehouse sites', 'customers', kind='claim', status='INSUFFICIENT'),
        item('C4', 'January–September 2026 revenue: $560,000', 'revenue', kind='claim', status='INSUFFICIENT'),
        item('C5', '2025 revenue: $310,000', 'revenue', kind='claim', status='INSUFFICIENT'),
        item('C6', 'Annual recurring revenue (ARR): $840,000 as of September 30, 2026', 'revenue', kind='claim',
             status='INSUFFICIENT'),
        item('C7', MARKET, 'market_size', kind='claim', status='INSUFFICIENT')]
    DAY = datetime.date(2026, 12, 16)

    def wording(self, text, items=None):
        return strip_unsupported_wording(text, items or self.PALLET)

    def sources(self, text, items=None):
        from .memo_synthesis import attribute_stated_sources
        return attribute_stated_sources(text, items or self.PALLET, 'Pallet Ledger, Inc.')

    PER_FIGURE = ('The deck attributes “Mid-size 3PL warehouses lose an estimated 2.1% of shipped inventory value to '
                  'mis-picks” [S17] to “Pallet Ledger survey of 40 warehouse operators, May 2026”, the company\'s own '
                  'survey, which is not independent confirmation; no source for “Mis-picks cause chargebacks from retail '
                  'customers averaging $180 per incident” [S18] was found in the statements extracted from the deck')

    # 1. Source, metric and scope from the record
    def test_the_survey_is_not_claimed_for_the_180_figure(self):
        for text, tail in (
                ('4. The mis-pick loss estimate of 2.1% and the $180-per-incident chargeback figure [S17, S18] both '
                 'originate from the company\'s own survey; no independent source was found in the statements extracted '
                 'from the deck for either problem-definition metric, leaving the problem\'s scale unverified.',
                 '; no independent source was found in the statements extracted from the deck for either '
                 'problem-definition metric, leaving the problem\'s scale unverified.'),
                ('- The two problem-definition figures — 2.1% inventory loss to mis-picks [S17] and $180 average '
                 'chargeback per incident [S18] — both originate from a Pallet Ledger-conducted survey of 40 operators; '
                 'no independent source is cited for either, leaving the scale of the problem unverified.',
                 '; no independent source is cited for either, leaving the scale of the problem unverified.'),
                ('- The mis-pick loss rate of 2.1% and $180 chargeback figure [S17, S18] both derive from a Pallet Ledger '
                 'survey of 40 operators; can the survey methodology and respondent characteristics be shared?',
                 '; can the survey methodology and respondent characteristics be shared?'),
                ('The $180 chargeback figure [S18] is based on the company\'s survey of 40 operators.', '.')):
            with self.subTest(text=text[:50]):
                out = self.sources(text)
                lead = re.match(r'\s*(?:\d+[.)]\s+|[-•]\s+)?', text).group(0)
                if '[S17' in text:
                    self.assertEqual(out, lead + self.PER_FIGURE + tail)
                else:
                    self.assertEqual(out, 'No source for “Mis-picks cause chargebacks from retail customers averaging '
                                          '$180 per incident” [S18] was found in the statements extracted from the deck.')
                self.assertEqual(self.sources(out), out)

    def test_controls_a_correct_or_shared_attribution_is_kept(self):
        problem = ('The company states that mid-size 3PL warehouses lose an estimated 2.1% of shipped inventory value to '
                   'mis-picks, based on a Pallet Ledger survey of 40 warehouse operators conducted in May 2026 [S17], and '
                   'that mis-picks cause chargebacks from retail customers averaging $180 per incident [S18].')
        self.assertEqual(self.sources(problem), problem)
        items = self.PALLET + [replace(item('S50', 'Re-pick rate: 3.4% of orders', 'Problem'), stated_source=self.SURVEY)]
        shared = 'Both the 2.1% loss rate [S17] and the 3.4% re-pick rate [S50] originate from the company\'s survey.'
        self.assertEqual(self.sources(shared, items), shared)
        derived = 'The 2.1 sites per customer is derived from the stated totals [S6].'
        self.assertEqual(self.sources(derived), derived)

    def test_arr_is_labelled_as_arr(self):
        self.assertEqual(self.wording('• Revenue (annual): The company states ARR of $840,000 as of September 30, 2026 '
                                      '[S2].'),
                         '• ARR: The company states ARR of $840,000 as of September 30, 2026 [S2].')
        self.assertEqual(self.wording('The company reports annual revenue of $840,000 [S2].'),
                         'The company reports ARR of $840,000 [S2].')
        for text in ('• Revenue (periodic): The company states January–September 2026 revenue of $560,000 [S4] and 2025 '
                     'revenue of $310,000 [S3].',
                     'The company reports annual revenue of $310,000 for 2025 [S3].'):
            with self.subTest(text=text):
                self.assertEqual(self.wording(text), text)

    def test_the_market_keeps_the_scope_its_record_states(self):
        for text, expected in (
                ('The company states the addressable market is $4.1 billion [S1].',
                 'The company states the U.S. warehouse management software market is $4.1 billion [S1].'),
                ('The deck sizes a total addressable market (TAM) of $4.1 billion [S1].',
                 'The deck sizes the U.S. warehouse management software market of $4.1 billion [S1].'),
                ('The TAM of $4.1 billion [S1] is unsourced.',
                 'The U.S. warehouse management software market of $4.1 billion [S1] is unsourced.')):
            with self.subTest(text=text):
                out = self.wording(text)
                self.assertEqual(out, expected)
                self.assertEqual(self.wording(out), out)
        tam = [i for i in self.PALLET if i.ref != 'S1'] + [item('S1', 'Total addressable market: $4.1 billion', 'Market')]
        text = 'The company states the addressable market is $4.1 billion [S1].'
        self.assertEqual(self.wording(text, tam), text)
        # A record without its market's name says nothing about scope: the text is left as written.
        bare = [i for i in self.PALLET if i.ref != 'S1'] + [item('S1', '$4.1 billion', 'Market')]
        self.assertEqual(self.wording(text, bare), text)

    # 2. Calculations and check outcomes from the records
    UNIT = ('The stated ARR of $840,000 as of September 30, 2026 [S2] and the stated annual subscription of $6,000 per site '
            '[S10] imply a site count consistent with the 23 sites stated [S6], though a reconciliation of these figures is '
            'not found in the statements extracted from the deck.')
    STATED_THREE = ('The company states “Annual recurring revenue (ARR): $840,000 as of September 30, 2026” [S2], “Annual '
                    'subscription: $6,000 per warehouse site per year” [S10] and “11 paying customers across 23 warehouse '
                    'sites” [S6]; how these figures relate is not stated in the deck.')

    def test_an_unsupported_consistency_claim_becomes_the_stated_figures(self):
        out = self.wording(self.UNIT)
        self.assertEqual(out, self.STATED_THREE)
        self.assertEqual(self.wording(out), out)
        self.assertEqual(self.wording('The company states $840,000 ARR [S2], which matches 23 sites [S6] at $6,000 per '
                                      'site [S10].'), self.STATED_THREE)

    def test_management_is_asked_how_the_three_figures_relate(self):
        from .memo_synthesis import ask_figure_relation
        sections = {'business_model_analysis': self.STATED_THREE, 'questions_for_management': '- What is the burn?'}
        out = ask_figure_relation(sections['questions_for_management'], sections, self.PALLET)
        self.assertEqual(out.split('\n')[-1],
                         '- How do “Annual recurring revenue (ARR): $840,000 as of September 30, 2026” [S2], “Annual '
                         'subscription: $6,000 per warehouse site per year” [S10] and “11 paying customers across 23 '
                         'warehouse sites” [S6] relate, and does every site pay the same subscription?')
        self.assertNotRegex(out, r'(?i)consistent|uniform|140')
        self.assertEqual(ask_figure_relation(out, dict(sections, questions_for_management=out), self.PALLET), out)

    def test_controls_a_supported_calculation_and_a_correct_mismatch_are_kept(self):
        supported = [i for i in self.PALLET if i.ref != 'S2'] + [
            item('S2', 'Annual recurring revenue (ARR): $138,000 as of September 30, 2026', 'Revenue')]
        text = ('The stated ARR of $138,000 [S2] and the annual subscription of $6,000 per site [S10] are consistent with '
                'the 23 sites stated [S6].')
        self.assertEqual(self.wording(text, supported), text)
        mismatch = ('The stated ARR of $840,000 [S2] is not consistent with 23 sites [S6] at $6,000 per site [S10], which '
                    'would give $138,000.')
        self.assertEqual(self.wording(mismatch), mismatch)
        average = ('The company states 23 warehouse sites across 11 customers [S6] (calculated from the stated totals: '
                   'about 2.1 sites per customer).')
        self.assertEqual(self.wording(average), average)
        computed = ('The deck states 212 dental practices [S5] and MRR of $95,000 as of August 31, 2026 [S2]; at $299 per '
                    'practice per month [S8], 212 dental practices would imply approximately $63,388 MRR.')
        harborline = self.PALLET + [item('S5', '212 dental practices on paid plans', 'Traction'),
                                    item('S8', 'Subscription: $299 per practice per month', 'Revenue')]
        harborline = [i for i in harborline if i.ref != 'S2'] + [
            item('S2', 'Monthly recurring revenue (MRR): $95,000 as of August 31, 2026', 'Revenue')]
        self.assertEqual(self.wording(computed, harborline), computed)

    WWCTP = ('Audited or independently reviewed financial statements for the periods covered by the stated revenue figures '
             '($310,000 for 2025 and $560,000 for January–September 2026 [S3, S4]) would be the single most important '
             'addition, as they would either confirm or challenge the ARR, gross margin, and net loss figures on which the '
             'entire traction narrative rests, all of which currently lack any external evidence [C4, C5, C6].')

    def test_each_check_keeps_its_figure_and_unchecked_metrics_are_stated(self):
        from .memo_synthesis import render_evidence_picture
        out = render_evidence_picture(self.wording(self.WWCTP), self.PALLET)
        self.assertEqual(out, self.WWCTP.split(', all of which')[0] + '. Revenue of $560,000 [C4], revenue of $310,000 '
                         '[C5], and ARR of $840,000 [C6] were checked against public sources: no external evidence was '
                         'found, so no conclusion could be drawn. The deck also states “Gross margin: 71% for '
                         'January–September 2026” [S12] and “2025 net loss: $1.2 million” [S13]; these were not checked.')
        self.assertEqual(render_evidence_picture(self.wording(out), self.PALLET), out)

    def test_controls_correctly_scoped_check_citations_are_kept(self):
        for text in ('Missing: A cash balance and burn rate dated after June 30, 2026; audited financials; customer '
                     'acquisition cost; and any independent corroboration of the financial figures [C4, C5].',
                     'The mis-pick figures [S17, S18] come from a Pallet Ledger survey of 40 operators and an unsourced '
                     'claim, respectively.','- Revenue, ARR, and customer count figures were checked against external sources and no '
                     'corroboration was found [C2, C4, C5, C6]; gross margin [S12] and net loss [S13] are deck-reported '
                     'and were not checked.',
                     'The ARR figure, which was checked against public sources with no external evidence found [C6], '
                     'stands beside a gross margin [S12] that was not checked.'):
            with self.subTest(text=text[:40]):
                self.assertEqual(self.wording(text), text)

    def test_the_validator_and_the_wording_pass_read_financial_checks_alike(self):
        base = {'base_scenario': 'Missing: Burn rate, current cash balance, and customer concentration data are not found '
                                 'in the deck; no external evidence was located for any checked financial figure '
                                 '[C2, C4, C5, C6].'}
        self.assertEqual([p for p in problems(base, self.PALLET, self.DAY) if p.kind == 'stray_ref'], [])
        out, _ = apply_fallbacks(base, self.PALLET, self.DAY)
        self.assertIn('[C4, C5, C6]', self.wording(out['base_scenario']))

    def test_the_market_line_keeps_its_scope_at_extraction(self):
        from .deck_lines import deck_sentences
        from .intelligence_pipeline import ZeldaIntelligencePipelineV2
        slide = 'Market\nU.S. warehouse management software market: $4.1 billion\nWe believe we can reach 1,000 sites by 2030'
        sentences = [s for s, _ in deck_sentences(slide) if s.strip()]
        self.assertIn(self.MARKET, sentences)
        pipeline = ZeldaIntelligencePipelineV2.__new__(ZeldaIntelligencePipelineV2)
        self.assertEqual(pipeline._extract_clean_value('Market', self.MARKET), self.MARKET)
        # Control: a sentence still ends at its period, and a revenue line is read as before.
        self.assertEqual([s.strip() for s, _ in deck_sentences('Traction\nWe have 11 customers. ARR is $840,000')
                          if s.strip()], ['Traction: We have 11 customers', 'ARR is $840,000'])


class Fixture3758d22Tests(SimpleTestCase):
    """Fixture order 33c39b90 (Pallet) at 3758d22. From the initial draft (stage 01): the survey claimed for the $180
    figure as "company-conducted or company-cited research"; a retention rate and two totals read as customers adding
    sites or contract value; a question multiplying 23 sites by the $6,000 list price. At the fallbacks (stage 04): [S6]
    and [S2] dropped as stray where "site count" and "the ARR figure" name them. In the final memo (stage 05): gross margin
    and net loss cited in What Would Change the Picture without their unchecked status; Zelda Advantage left with "both
    figures" after its comparison moved to the questions. Each passage is now rendered from the records."""

    SURVEY = Fixture6bbe35fTests.SURVEY
    PALLET = Fixture6bbe35fTests.PALLET + [item('S9', 'Incumbent warehouse management system vendors with add-on modules',
                                                'Competition')]
    DAY = datetime.date(2026, 12, 16)
    ARR = '“Annual recurring revenue (ARR): $840,000 as of September 30, 2026” [S2]'
    SITES = '“11 paying customers across 23 warehouse sites” [S6]'
    PRICE = '“Annual subscription: $6,000 per warehouse site per year” [S10]'
    RELATION = f'how do {ARR}, {SITES} and {PRICE} relate, including whether every site is billed at that price'

    def wording(self, text, items=None):
        return strip_unsupported_wording(text, items or self.PALLET)

    def sources(self, text, items=None):
        from .memo_synthesis import attribute_stated_sources
        return attribute_stated_sources(text, items or self.PALLET, 'Pallet Ledger, Inc.')

    def strays(self, section, text, items=None):
        return [p for p in problems({section: text}, items or self.PALLET, self.DAY) if p.kind == 'stray_ref']

    # stage 01: source
    def test_research_is_not_claimed_for_the_180_figure(self):
        text = ('- The primary problem-quantification figures — the 2.1% inventory loss rate and the $180 chargeback per '
                'incident — both originate from company-conducted or company-cited research [S17, S18], and no '
                'independent validation of either is disclosed, limiting confidence in the addressable pain point as '
                'characterised.')
        self.assertEqual(self.sources(text), '- ' + Fixture6bbe35fTests.PER_FIGURE + '.')
        for claim in ('both come from a third-party study [S17, S18].', 'are both drawn from industry research [S17, S18].'):
            with self.subTest(claim=claim):
                self.assertIn('no source for “Mis-picks', self.sources(f'The two problem figures {claim}'))

    def test_controls_a_shared_source_a_source_question_and_the_company_as_origin_are_kept(self):
        both = self.PALLET + [replace(item('S30', 'Mid-size 3PL warehouses report 3 mis-picks per 1,000 orders',
                                           'Problem'), stated_source=self.SURVEY)]
        for text, items in (
                ('Both problem figures originate from company-conducted research [S17, S30].', both),
                ('- What is the source for the 2.1% inventory mis-pick loss rate and $180 average chargeback figure '
                 '[S17, S18] — are these derived from the company\'s own customer data or a third-party study?', None),
                ('Both figures originate with the company itself, not an independent source [S17, S18].', None)):
            with self.subTest(text=text[:40]):
                self.assertEqual(self.sources(text, items), text)

    # stage 01: growth mechanism
    def test_retention_and_counts_are_kept_without_an_assumed_mechanism(self):
        nrr = ('The company states net revenue retention of 118% over the trailing 12 months [S16], which would imply '
               'existing customers are expanding their site counts or contract values, though the mechanism is not '
               'described in the deck.')
        self.assertEqual(self.wording(nrr), 'The company states net revenue retention of 118% over the trailing 12 '
                                            'months [S16]. The deck does not explain what drove retention.')
        sites = ('The company states 11 paying customers across 23 warehouse sites [S6], meaning an average of roughly '
                 '2.1 sites per customer, though the statements extracted from the deck do not describe how customers '
                 'expand to additional sites or what drives that expansion.')
        self.assertEqual(self.wording(sites), 'The company states 11 paying customers across 23 warehouse sites [S6], '
                                              'meaning an average of roughly 2.1 sites per customer.')
        for text in ('The company states a net revenue retention of 118% over the trailing 12 months [S16], which the '
                     'deck does not decompose into upsell versus new-site expansion.',
                     'The company states net revenue retention of 118% over the trailing 12 months [S16], which, but the '
                     'driver of that expansion (additional sites, upsells, or price increases) is not stated.'):
            with self.subTest(text=text[-50:]):
                self.assertEqual(self.wording(text), 'The company states net revenue retention of 118% over the '
                                                     'trailing 12 months [S16]. The deck does not explain what drove '
                                                     'retention.'
                                 .replace('states net', 'states a net' if 'a net' in text else 'states net'))
        from .memo_synthesis import ask_unstated_drivers
        asked = ask_unstated_drivers('- What is the churn rate?', {'business_model_analysis': self.wording(nrr)},
                                     self.PALLET)
        self.assertTrue(asked.endswith('- What drove the reported 118% NRR over the trailing 12 months [S16]?'))

    def test_controls_a_stated_mechanism_and_gaps_listed_as_absent_are_kept(self):
        stated = [i for i in self.PALLET if i.ref != 'S16'] + [
            item('S16', 'Net revenue retention: 118% (trailing 12 months), driven by customers adding sites', 'Traction')]
        text = ('The company states net revenue retention of 118% over the trailing 12 months [S16], which reflects '
                'existing customers adding sites.')
        self.assertEqual(self.wording(text, stated), text)
        for text in ('Logo churn is stated at 1.4% per month on a trailing 6-month basis [S16], but no expansion '
                     'revenue, upsell, or net revenue retention figures are disclosed.',
                     'The company states 23 warehouse sites across 11 customers [S6], though the statements extracted '
                     'from the deck do not describe an explicit land-and-expand motion.',
                     'The company states 11 paying customers and 23 warehouse sites [S6], though no explicit expansion '
                     'policy is described.'):
            with self.subTest(text=text[-40:]):
                self.assertEqual(self.wording(text), text)

    # stage 01: the list price is not assumed for every site
    def test_a_question_multiplying_sites_by_the_list_price_asks_how_the_figures_relate(self):
        downside = ('A reviewer could ask: Given the 2025 net loss of $1.2 million and the absence of a disclosed cash '
                    'balance or burn rate, how many months of runway does the company currently have, and what is the '
                    'basis for the ARR figure given that 23 sites at $6,000 per year implies a materially lower run-rate '
                    '[S13, S2, S6, S10]?')
        self.assertEqual(self.wording(downside), 'A reviewer could ask: Given the 2025 net loss of $1.2 million and the '
                         'absence of a disclosed cash balance or burn rate, how many months of runway does the company '
                         f'currently have [S13], and {self.RELATION}?')
        upside = ('A reviewer could ask: Can the company provide audited financials or a customer-by-customer revenue '
                  'schedule that reconciles the $840,000 ARR with 23 warehouse sites at $6,000 per site, and what '
                  'milestones is the $4.0 million seed raise intended to fund [S8]?')
        self.assertEqual(self.wording(upside), f'A reviewer could ask: H{self.RELATION[1:]}, and what milestones is the '
                                               '$4.0 million seed raise intended to fund [S8]?')
        for text in (downside, upside):
            once = self.wording(text)
            self.assertEqual(self.wording(once), once)

    def test_controls_a_question_whose_three_references_each_support_a_distinct_fact(self):
        question = f'- H{self.RELATION[1:]}?'
        self.assertEqual(self.wording(question), question)
        self.assertEqual(self.strays('questions_for_management', question), [])
        stated = ('The stated ARR of $840,000 as of September 30, 2026 [S2] is not reconcilable with 23 warehouse sites '
                  'at $6,000 per site per year [S10, S6] using disclosed figures alone.')
        self.assertEqual(self.wording(stated), stated)

    # stage 04: the fallback keeps references the text names
    def test_site_count_and_the_arr_figure_keep_their_references(self):
        for text in ('Disclosed: The ARR figure cannot be reconciled with disclosed site count and per-site pricing '
                     '[S2, S6, S10].',
                     'A reviewer could ask: Given the 2025 net loss of $1.2 million, how many months of runway does the '
                     'company have, and what is the basis for the ARR figure given that 23 sites at $6,000 per year '
                     'implies a materially lower run-rate [S13, S2, S6, S10]?'):
            with self.subTest(text=text[:40]):
                self.assertEqual(self.strays('downside_scenario', text), [])

    def test_controls_a_reference_that_names_nothing_in_the_text_is_still_dropped(self):
        found = self.strays('downside_scenario', 'Disclosed: The ARR figure cannot be reconciled with disclosed site '
                                                 'count and per-site pricing [S2, S6, S10, S16].')
        self.assertEqual([p.ref for p in found], ['S16'])

    # stage 05: unchecked status and dependent sentences
    WWCTP = ('Audited or independently reviewed financial statements for 2025 and the nine months ended September 30, '
             '2026 would independently establish or contradict the revenue, gross margin, and net loss figures. The deck '
             'states “2025 revenue: $310,000” [S3], “January–September 2026 revenue: $560,000” [S4], “Annual recurring '
             'revenue (ARR): $840,000 as of September 30, 2026” [S2], “2025 net loss: $1.2 million” [S13], and “Gross '
             'margin: 71% for January–September 2026” [S12]. Revenue of $560,000 [C4], revenue of $310,000 [C5], and '
             'ARR of $840,000 [C6] were checked against public sources: no external evidence was found, so no '
             'conclusion could be drawn.')
    UNCHECKED = ' The 2025 net loss [S13] and gross margin [S12] were not checked against public sources.'

    def test_cited_margin_and_loss_are_stated_as_unchecked(self):
        from .memo_synthesis import render_evidence_picture, state_unchecked_figures
        out = state_unchecked_figures(self.WWCTP, self.PALLET)
        self.assertEqual(out, self.WWCTP + self.UNCHECKED)
        self.assertEqual(state_unchecked_figures(render_evidence_picture(out, self.PALLET), self.PALLET), out)
        self.assertEqual(fix_check_tallies(out, self.PALLET), out)
        draft = ('Audited statements would establish or contradict the 2025 net loss of $1.2 million [S13] and the 71% '
                 'gross margin [S12].')
        self.assertEqual(state_unchecked_figures(draft, self.PALLET), draft + self.UNCHECKED)

    def test_controls_checked_figures_and_stated_unchecked_status_are_kept(self):
        from .memo_synthesis import state_unchecked_figures
        for text in ('Revenue of $310,000 [S3, C5] was checked against public sources: no external evidence was found.',
                     'The deck also states “2025 net loss: $1.2 million” [S13]; this was not checked.'):
            with self.subTest(text=text[:40]):
                self.assertEqual(state_unchecked_figures(text, self.PALLET), text)

    ADVANTAGE = ('The structured check surfaced a material internal inconsistency: the company states ARR of $840,000 as '
                 'of September 30, 2026 [C6, S2] while also stating 23 warehouse sites [C2, S6] at a subscription price '
                 'of $6,000 per site per year [S10], which implies an annualised subscription run-rate of approximately '
                 '$138,000 — a figure roughly six times smaller than the stated ARR. A plain summary of the deck would '
                 'likely repeat both figures without flagging that they cannot be reconciled using the disclosed pricing '
                 'and site count alone.')

    def test_zelda_advantage_describes_the_checks_that_ran_when_its_comparison_moves(self):
        from .memo_synthesis import recorded_check_summary
        sections = {'zelda_advantage': check_summary(self.ADVANTAGE, self.PALLET),
                    'questions_for_management': '- What is the current monthly cash burn?'}
        out = reframe_unreconciled_comparisons(sections, self.PALLET)
        self.assertEqual(out['zelda_advantage'], recorded_check_summary(self.PALLET))
        self.assertNotIn('both figures', out['zelda_advantage'])
        self.assertIn('[S2]', out['questions_for_management'].split('\n')[-1])

    def test_controls_a_sentence_that_does_not_point_back_is_kept(self):
        advantage = self.ADVANTAGE.replace('A plain summary of the deck would likely repeat both figures without '
                                           'flagging that they cannot be reconciled using the disclosed pricing and site '
                                           'count alone.', 'A plain summary would present the deck figures as stated '
                                                           'facts.')
        out = reframe_unreconciled_comparisons({'zelda_advantage': advantage, 'questions_for_management': ''},
                                               self.PALLET)
        self.assertEqual(out['zelda_advantage'], 'A plain summary would present the deck figures as stated facts.')


class FixtureC226593Tests(SimpleTestCase):
    """Fixture order 1d217604 (Pallet) at c226593. From the initial draft (stage 01): Business Model "do not describe the
    mechanism driving expansion within existing accounts" and a question "what is driving expansion within existing
    accounts" assume expansion slide 4 does not state; Base calls the revenue and the customer count "unchecked" though
    [C4] and [C2] ran. In the repair (stage 02/03): "financial or traction claims" lost the customer-count check [C2], and
    the final tally (stage 05) said four of seven. Verification wording now comes from each figure's recorded check, and a
    question's premise is held to the records like a statement's."""

    PALLET = Fixture3758d22Tests.PALLET
    DAY = datetime.date(2026, 12, 17)
    GAP = 'The deck does not explain what drove retention.'
    ASK = 'What drove the reported 118% NRR over the trailing 12 months [S16]?'

    def wording(self, text, items=None):
        return strip_unsupported_wording(text, items or self.PALLET)

    # 1. retention without an assumed expansion, in statements and questions
    def test_the_retention_gap_is_rendered_without_expansion(self):
        text = ('The company states 118% net revenue retention over the trailing 12 months [S16], but the statements '
                'extracted from the deck do not describe the mechanism driving expansion within existing accounts.')
        out = self.wording(text)
        self.assertEqual(out, 'The company states 118% net revenue retention over the trailing 12 months [S16]. '
                              f'{self.GAP}')
        self.assertEqual(self.wording(out), out)
        from .memo_synthesis import ask_unstated_drivers
        asked = ask_unstated_drivers('- What is the churn rate?', {'business_model_analysis': out}, self.PALLET)
        self.assertEqual(asked, f'- What is the churn rate?\n- {self.ASK}')

    def test_a_question_does_not_take_expansion_as_given(self):
        question = ('- The deck states net revenue retention of 118% over the trailing 12 months [S16] — what is driving '
                    'expansion within existing accounts, and has any customer churned since the company began selling?')
        out = self.wording(question)
        self.assertEqual(out, '- The deck states net revenue retention of 118% over the trailing 12 months [S16] — what '
                              'drove the reported 118% NRR over the trailing 12 months, and has any customer churned '
                              'since the company began selling?')
        self.assertEqual(self.wording(out), out)
        from .memo_synthesis import ask_unstated_drivers
        sections = {'business_model_analysis': f'Text [S16]. {self.GAP}', 'questions_for_management': out}
        self.assertEqual(ask_unstated_drivers(out, sections, self.PALLET), out)

    def test_a_question_premise_is_held_to_the_source_records(self):
        from .memo_synthesis import attribute_stated_sources
        question = ('- The mis-pick loss rate of 2.1% and $180 chargeback per incident are sourced to a Pallet Ledger '
                    'survey of 40 warehouse operators from May 2026 [S17, S18] — can the survey methodology and '
                    'respondent composition be shared?')
        self.assertEqual(attribute_stated_sources(question, self.PALLET, 'Pallet Ledger, Inc.'),
                         '- ' + Fixture6bbe35fTests.PER_FIGURE + ' — can the survey methodology and respondent '
                         'composition be shared?')
        problem = ('The company states that ... lose an estimated 2.1% ... [S17], and that mis-picks cause chargebacks '
                   'averaging $180 per incident [S18]. No source other than the company\'s own survey is cited for these '
                   'figures.')
        out = attribute_stated_sources(problem, self.PALLET, 'Pallet Ledger, Inc.')
        self.assertTrue(out.endswith(Fixture6bbe35fTests.PER_FIGURE + '.'))

    def test_controls_stated_expansion_and_neutral_questions_are_kept(self):
        stated = [i for i in self.PALLET if i.ref != 'S16'] + [
            item('S16', 'Net revenue retention: 118% (trailing 12 months), driven by customers adding sites', 'Traction')]
        question = ('- The deck states 118% net revenue retention over the trailing 12 months, driven by customers adding '
                    'sites [S16] — what is driving expansion within existing accounts?')
        self.assertEqual(self.wording(question, stated), question)
        for text in ('- How many of the 23 warehouse sites [S6] were added in 2026?',
                     '- Has any customer churned since the company began selling [S16]?',
                     '- What is the source for the 2.1% loss rate and the $180 figure [S17, S18] — are these derived '
                     'from the company\'s own customer data or a third-party study?'):
            with self.subTest(text=text[:40]):
                self.assertEqual(self.wording(text), text)

    # 2. per-figure verification status
    BASE = ('Disclosed: The company states $560,000 in revenue for January–September 2026 [S4], a 2025 net loss of $1.2 '
            'million [S13], 11 paying customers across 23 sites [S6], and a gross margin of 71% [S12]; all figures are '
            'deck-reported and unchecked.')

    def test_checked_figures_are_not_called_unchecked(self):
        PALLET = self.PALLET + [item('S4', 'January–September 2026 revenue: $560,000', 'Revenue')]
        out = self.wording(self.BASE, PALLET)
        self.assertEqual(out, 'Disclosed: The company states $560,000 in revenue for January–September 2026 [S4], a '
                              '2025 net loss of $1.2 million [S13], 11 paying customers across 23 sites [S6], and a gross '
                              'margin of 71% [S12]. Revenue of $560,000 [C4] and customer count of 11 [C2] were checked '
                              'against public sources: no external evidence was found, so no conclusion could be drawn. '
                              'The 2025 net loss [S13] and gross margin [S12] were not checked against public sources.')
        self.assertNotIn('23 sites [C2]', out)       # the check is the customer count, not the site count
        self.assertEqual(self.wording(out, PALLET), out)
        self.assertEqual(fix_check_tallies(out, PALLET), out)

    def test_controls_a_blanket_status_that_holds_is_kept(self):
        text = ('Disclosed: The company states a 2025 net loss of $1.2 million [S13] and a gross margin of 71% [S12]; '
                'both figures are deck-reported and unchecked.')
        self.assertEqual(self.wording(text), text)

    # 3. the checks a summary names, and the tally
    DOWNSIDE = ('Disclosed: The 2025 net loss of $1.2 million [S13] against $310,000 in 2025 revenue [S3] shows expenses '
                'running well above revenue; no cash balance or burn rate is disclosed; and no external evidence was '
                'found for any of the financial or traction claims that were checked [C1, C4, C5, C6].')

    def test_financial_or_traction_claims_cite_the_customer_check_and_count_five(self):
        out = self.wording(self.DOWNSIDE)
        self.assertTrue(out.endswith('any of the financial or traction claims that were checked [C1, C2, C4, C5, C6].'))
        tallied = fix_check_tallies(out, self.PALLET)
        self.assertIn('(five of the seven checked claims) [C1, C2, C4, C5, C6]', tallied)
        self.assertEqual(self.wording(tallied), tallied)
        # before the repair: "traction" names the customer check, so the validator keeps [C2]
        found = problems({'downside_scenario': self.DOWNSIDE.replace('[C1, C4', '[C1, C2, C4')}, self.PALLET, self.DAY)
        self.assertNotIn('C2', [p.ref for p in found if p.kind == 'stray_ref'])

    def test_controls_a_financial_only_summary_excludes_the_customer_check(self):
        text = self.DOWNSIDE.replace('financial or traction claims that were checked', 'financial claim')
        self.assertEqual(self.wording(text), text)
        self.assertIn('(four of the seven checked claims) [C1, C4, C5, C6]', fix_check_tallies(text, self.PALLET))
        found = problems({'downside_scenario': text.replace('[C1, C4', '[C1, C2, C4')}, self.PALLET, self.DAY)
        self.assertIn('C2', [p.ref for p in found if p.kind == 'stray_ref'])
        narrative = ('Audited statements would confirm or challenge the ARR figures on which the entire traction '
                     'narrative rests, all of which currently lack any external evidence [C4, C5, C6].')
        self.assertNotIn('C2', self.wording(narrative))


class Fixture51ab19dTests(SimpleTestCase):
    """Fixture order 3648aabe (Pallet) at 51ab19d, every failure present in the initial draft (stage 01). A question's
    premise "[S17, S18] come from a Pallet Ledger-conducted survey of 40 operators—can ..." gave the survey to the $180
    figure: the premise split needed a spaced dash. What Would Change the Picture cited the ARR and revenue checks [C4,
    C6] with no outcome, and named the raise by its raw quote. Market Analysis said no serviceable market figure was
    found; slide 5 states roughly 6,500 serviceable sites, which extraction did not keep."""

    SURVEY = Fixture6bbe35fTests.SURVEY
    RAISE = item('S8', 'Raising $4.0 million seed round on a SAFE', 'Funding')
    SERVICEABLE = item('S24', 'Serviceable market: roughly 6,500 mid-size 3PL sites in the U.S.', 'Market')
    TARGET = item('S25', 'We believe we can reach 1,000 sites by 2030', 'Targets')
    PALLET = Fixture3758d22Tests.PALLET + [RAISE, item('S13', '2025 net loss: $1.2 million', 'Financials')]
    DAY = datetime.date(2026, 12, 17)
    ASKED = ' — can the underlying data or a third-party validation of these figures be provided?'

    def sources(self, text, items=None):
        from .memo_synthesis import attribute_stated_sources
        return attribute_stated_sources(text, items or self.PALLET, 'Pallet Ledger, Inc.')

    # 1. survey attribution in a question premise, however the dash is spaced
    def test_an_unspaced_dash_still_holds_the_premise_to_the_records(self):
        question = ('- The 2.1% inventory loss figure and the $180 chargeback average [S17, S18] come from a Pallet '
                    'Ledger-conducted survey of 40 operators—can the underlying data or a third-party validation of '
                    'these figures be provided?')
        out = self.sources(question)
        self.assertEqual(out, f'- The deck attributes “Mid-size 3PL warehouses lose an estimated 2.1% of shipped '
                              f'inventory value to mis-picks” [S17] to “{self.SURVEY}”, the company\'s own survey, which '
                              f'is not independent confirmation; no source for “Mis-picks cause chargebacks from retail '
                              f'customers averaging $180 per incident” [S18] was found in the statements extracted from '
                              f'the deck{self.ASKED}')
        self.assertEqual(self.sources(out), out)

    def test_control_two_figures_that_share_a_source_keep_the_premise(self):
        shared = [replace(i, stated_source=self.SURVEY) if i.ref == 'S18' else i for i in self.PALLET]
        question = ('- The 2.1% inventory loss figure and the $180 chargeback average [S17, S18] come from a Pallet '
                    'Ledger survey of 40 operators—can the underlying data be provided?')
        self.assertEqual(self.sources(question, shared), question)

    def test_control_a_date_range_is_not_a_premise_split(self):
        question = ('- What did revenue for January–September 2026 [S4] come from, by customer, according to the '
                    'survey?')
        self.assertEqual(self.sources(question), question)

    # 2. What Would Change the Picture: the recommendation stays, each cited figure gets its recorded status
    def test_cited_checks_get_their_recorded_outcome(self):
        from .memo_synthesis import state_unchecked_figures
        text = ('Audited or CPA-reviewed financial statements for the January–September 2026 period, including a dated '
                'cash balance and monthly burn rate, would be the single most important addition: they would allow an '
                'independent check of the stated ARR, revenue, and gross margin figures [C4, C6, S12], and would make '
                'it possible to assess the company\'s cash position in relation to the raise being sought [S8].')
        out = state_unchecked_figures(text, self.PALLET)
        self.assertEqual(out, f'{text} Revenue of $560,000 [C4] and ARR of $840,000 [C6] were checked against public '
                              f'sources: no external evidence was found, so no conclusion could be drawn. The gross '
                              f'margin [S12] and the stated $4.0 million SAFE raise [S8] were not checked against public '
                              f'sources.')
        self.assertEqual(state_unchecked_figures(out, self.PALLET), out)

    def test_control_an_outcome_already_given_is_not_repeated(self):
        from .memo_synthesis import state_unchecked_figures
        text = ('Audited statements would allow an independent check of revenue [C4]; the structured check found no '
                'external evidence for it [C4].')
        self.assertEqual(state_unchecked_figures(text, self.PALLET), text)

    # 3. Market Analysis: a serviceable market the records state is not a gap
    MARKET_GAP = ('No market segmentation, growth rate, or serviceable addressable market figure was found in the '
                  'statements extracted from the deck.')

    def market_problems(self, text, items):
        return [(p.kind, p.ref) for p in problems({'market_analysis': text}, items, self.DAY) if p.kind == 'false_gap']

    def test_a_stated_serviceable_market_is_not_a_gap(self):
        items = self.PALLET + [self.SERVICEABLE, self.TARGET]
        self.assertEqual(self.market_problems(self.MARKET_GAP, items), [('false_gap', 'S24')])

    def test_control_the_gap_holds_when_no_record_states_it(self):
        self.assertEqual(self.market_problems(self.MARKET_GAP, self.PALLET), [])
        self.assertEqual(self.market_problems(self.MARKET_GAP, self.PALLET + [self.TARGET]), [])

    def test_control_the_estimate_and_the_target_stay_apart(self):
        items = self.PALLET + [self.SERVICEABLE, self.TARGET]
        text = ('The company states a serviceable market of roughly 6,500 mid-size 3PL sites in the U.S. [S24] and '
                'separately states a goal of reaching 1,000 sites by 2030 [S25]. No external evidence was found for '
                'the market size [C7].')
        self.assertEqual([p.kind for p in problems({'market_analysis': text}, items, self.DAY)], [])
