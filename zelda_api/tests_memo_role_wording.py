"""
Roles as stated, deck-reported versus checked, slide 8's net loss, slide 3's own
statements, and no "that date has passed" (IC Memo QA order 1f6cb11c).

* The memo called Pallet Ledger's CEO and CTO "both co-founders"; the deck never
  says founder. A founder word is now a problem unless a cited item states it,
  and the fallback gives the role-neutral word.
* It put the deck-reported 71% gross margin [S12] among figures "checked but
  could not be confirmed". Only claim items were checked; a cited statement
  whose figure no claim carries makes that sentence a problem.
* "2025 net loss: $1.2 million" (slide 8) was never read. It is now a Financials
  statement: not revenue, not burn, not cash, not a claim.
* Slide 3's "No new hardware: installs on a site in under two weeks" and "Patent
  pending", and Fernway's "Target hardware cost under $40 per sensor", are
  Product statements in the company's own words.
* Every dated figure gained "— that date has passed"; the remark is removed and
  only an event the deck presents as ahead is listed as a passed date.
"""
from django.test import SimpleTestCase, TestCase

from .grounded_context import SELF_REPORTED, GroundedItem, SourceRef
from .intelligence_pipeline import _EVENT_AHEAD, MEMO_SECTION_INSTRUCTIONS
from .memo_synthesis import apply_fallbacks, problems, strip_passed_remarks
from .tests_memo_figure_labels import cited
from .tests_slide_title_deck import CHUNKS as PALLET_CHUNKS
from .tests_use_of_funds_allocations import FERNWAY_CHUNKS, analyze, readiness

REPORT_DATE = __import__('datetime').date(2026, 12, 13)
NET_LOSS = '2025 net loss: $1.2 million'
NO_HARDWARE = 'No new hardware: installs on a site in under two weeks'
PATENT = 'Patent pending'
TARGET = 'Target hardware cost under $40 per sensor'


def item(ref, statement, kind='statement', category='Team', status=SELF_REPORTED):
    return GroundedItem(ref=ref, kind=kind, category=category, statement=statement, status=status,
                        sources=(SourceRef(document_id=1, page_number=7),))


PALLET_ITEMS = [
    item('S13', 'Maya Okafor, CEO — 8 years as operations director at a regional 3PL'),
    item('S14', 'Daniel Reyes, CTO — 6 years building computer-vision systems'),
    item('S2', 'Annual recurring revenue (ARR): $840,000 as of September 30, 2026', category='Revenue'),
    item('S12', 'Gross margin: 71% for January–September 2026', category='Revenue'),
    item('C6', 'Annual recurring revenue (ARR): $840,000 as of September 30, 2026', kind='claim',
         category='revenue', status='INSUFFICIENT'),
]


def kinds(section_text, items=PALLET_ITEMS):
    return [p.kind for p in problems({'supported_points': section_text}, items, REPORT_DATE)]


class RoleWordingTests(SimpleTestCase):

    CO_FOUNDERS = ('The company names both co-founders — CEO Maya Okafor and CTO Daniel Reyes [S13, S14].')

    def test_co_founders_not_stated_by_the_cited_items_is_a_problem_and_is_reworded(self):
        self.assertIn('role', kinds(self.CO_FOUNDERS))
        sections, changes = apply_fallbacks({'supported_points': self.CO_FOUNDERS}, PALLET_ITEMS, REPORT_DATE)
        self.assertEqual(sections['supported_points'],
                         'The company names both executives — CEO Maya Okafor and CTO Daniel Reyes [S13, S14].')
        self.assertEqual(changes[0][0], 'role')

    def test_a_stated_founder_keeps_the_word(self):
        fernway = [item('S1', 'Priya Nandakumar, Founder & CEO — agricultural engineer')]
        self.assertNotIn('role', kinds('Priya Nandakumar is Founder & CEO [S1].', fernway))

    def test_ceo_and_cto_as_stated_raise_nothing(self):
        self.assertEqual(kinds('The company states Maya Okafor is CEO [S13] and Daniel Reyes is CTO [S14].'), [])


class CheckedWordingTests(SimpleTestCase):

    def test_a_deck_reported_figure_grouped_with_checked_claims_is_a_problem_and_is_removed(self):
        text = 'Revenue, ARR and gross margin were checked but could not be confirmed [C6, S2, S12].'
        found = problems({'risk_assessment': text}, PALLET_ITEMS, REPORT_DATE)
        self.assertEqual([(p.kind, p.ref) for p in found], [('checked', 'S12')])
        sections, _ = apply_fallbacks({'risk_assessment': 'Kept line.\n' + text}, PALLET_ITEMS, REPORT_DATE)
        self.assertEqual(sections['risk_assessment'], 'Kept line.')

    def test_a_checked_claim_and_a_deck_reported_margin_raise_nothing(self):
        self.assertEqual(kinds('ARR was checked but could not be confirmed [S2, C6].'), [])
        self.assertEqual(kinds('The deck reports a gross margin of 71% for January–September 2026 [S12].'), [])


class PassedDateRemarkTests(SimpleTestCase):

    def test_generic_passed_remarks_are_removed(self):
        for before, after in (
                ('ARR of $840,000 as of September 30, 2026 — that date has passed [S2].',
                 'ARR of $840,000 as of September 30, 2026 [S2].'),
                ('Revenue of $560,000 for January–September 2026 — September 2026 has passed.',
                 'Revenue of $560,000 for January–September 2026.'),
                ('Gross margin of 71% for January–September 2026 — that period has passed [S12].',
                 'Gross margin of 71% for January–September 2026 [S12].')):
            self.assertEqual(strip_passed_remarks(before), after)

    def test_an_event_outcome_note_is_kept(self):
        text = 'The deck states an August 2026 launch [S8]; whether it happened has not been verified.'
        self.assertEqual(strip_passed_remarks(text), text)

    def test_only_events_ahead_are_listed_as_passed_dates(self):
        self.assertTrue(_EVENT_AHEAD.search('Goal: reach $2.5 million ARR by end of 2027'))
        self.assertFalse(_EVENT_AHEAD.search('Annual recurring revenue (ARR): $840,000 as of September 30, 2026'))


class InstructionTests(SimpleTestCase):

    def test_roles_checking_targets_and_qualifiers_are_instructed(self):
        for phrase in ('a CEO is not a founder unless stated', 'deck-reported (a statement item)',
                       'A net loss is the\n    result for its period', 'A target or goal is a\n    target',
                       '"patent pending"\n    is pending, not granted'):
            self.assertIn(phrase, MEMO_SECTION_INSTRUCTIONS)


class PalletNetLossAndProductTests(TestCase):

    @classmethod
    def setUpTestData(cls):
        cls.user, cls.doc = analyze('pallet_roles', 'Pallet Ledger, Inc.', 'pallet_ledger.pdf', PALLET_CHUNKS)
        cls.context, cls.lines = readiness(cls.user, cls.doc)

    def test_the_net_loss_is_a_financial_result_citing_slide_8(self):
        self.assertEqual(cited(self.doc, NET_LOSS), ('Financials', 'Extracted from: Financials', [8]))

    def test_the_net_loss_is_not_revenue_burn_cash_or_a_claim(self):
        from zelda_api.truth_delta_models import ClaimedDatapoint
        ref = next(i.ref for i in self.context.items if i.statement == NET_LOSS)
        self.assertNotIn(ref, self.lines['Revenue figure'].refs)
        self.assertFalse(self.lines['Burn, cash or runway figure'].met)
        self.assertNotIn(1200000, ClaimedDatapoint.objects.filter(document=self.doc)
                         .values_list('claimed_value_numeric', flat=True))
        self.assertFalse(self.doc.insights.filter(category='Revenue', insight_text__icontains='net loss').exists())

    def test_slide_3s_own_statements_are_product_evidence_with_pending_kept(self):
        for text in (NO_HARDWARE, PATENT):
            self.assertEqual(cited(self.doc, text), ('Product', 'Extracted from: Solution', [3]), text)


class FernwayTargetTests(TestCase):

    @classmethod
    def setUpTestData(cls):
        cls.user, cls.doc = analyze('fernway_target', 'Fernway Soil Sensors', 'fernway_sparse.pdf', FERNWAY_CHUNKS)
        _, cls.lines = readiness(cls.user, cls.doc)

    def test_the_target_cost_is_a_product_statement_not_a_price(self):
        self.assertEqual(cited(self.doc, TARGET), ('Product', 'Extracted from: Solution', [3]))
        self.assertFalse(self.doc.insights.filter(category='Revenue').exists())
        self.assertFalse(self.lines['Business model stated'].met)

    def test_no_figure_becomes_a_claim(self):
        from zelda_api.truth_delta_models import ClaimedDatapoint
        self.assertFalse(ClaimedDatapoint.objects.filter(document=self.doc).exists())
