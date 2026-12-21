"""
The Interlink Foundry memos had the facts right and the synthesis wrong (QA orders 77639357 / ee93a752).

After the deck-extraction fix both memos named the founder, the $100,000 raise at a
$2.4M pre-money valuation, the traction slide and the use of funds, each with its
slide. What they concluded from those facts was not in the deck:

  dates       the deck's "August 2026 launch", read on 2026-12-10, became "an August
              2026 target launch date", "a planned launch date", "if the platform
              launches", "ahead of the August 2026 launch" and "pre-launch"
  forecasts   "the most likely near-term outcome is an early-stage product with limited
              initial customers, requiring a subsequent raise"; "membership revenue funds
              the next raise"; "a replicable revenue base before requiring a larger
              institutional round"
  topics      "legally compliant", "applicable regulations", "regulatory constraints":
              the deck never mentions regulation
  judgments   "the entire investment case rests on ...", "its materiality to the
              investment thesis", "a defined entry point for discussion"
  citations   "benchmarking" cited to [S3]; only [S7] (slide 3) says it
  readiness   "Score: 18/100", chosen by the model, with no way to see how

The fixtures are those two memos as stored (data/interlink/memo_doc12_before.json and
memo_doc13_before.json). The chunks are the deck's own text, from the extraction tests.
"""
import datetime
import json
import os
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase

from . import memo_readiness, memo_synthesis
from .grounded_context import SELF_REPORTED, VERIFIED, GroundedItem, SourceRef
from .intelligence_pipeline import MEMO_JSON_KEYS, MEMO_SECTION_INSTRUCTIONS, ZeldaIntelligencePipelineV2
from .tests_interlink_deck_extraction import CHUNKS, FOUNDER, RAISE, TRACTION, USE_OF_FUNDS
from .vector_models import IntelligenceMemo

DATA = os.path.join(os.path.dirname(__file__), 'data', 'interlink')
REPORT_DATE = datetime.date(2026, 12, 10)

# The nine statements both QA memos were written from, in their ref order.
STATEMENTS = (
    ('S1', 'Problem', 'Private markets run on PDFs, spreadsheets and fragmented information while public markets '
                      'have mature intelligence infrastructure', 1),
    ('S2', 'Team', FOUNDER, 1),
    ('S3', 'Product', 'Competitive Position: Combines intelligence, verification, valuation and matching in one '
                      'platform', 1),
    ('S4', 'Funding', RAISE, 1),
    ('S5', 'Risk', 'Why Now: AI maturity, increasing fundraising competition and demand for transparency', 1),
    ('S6', 'Revenue', 'Business Model: Transactional intelligence products, recurring memberships and an expert '
                      'review marketplace', 1),
    ('S7', 'Market', 'Every private company deserves a living intelligence profile with verification, valuation, '
                     'benchmarking and diligence', 1),
    ('S8', 'Traction', TRACTION, 1),
    ('S9', 'Funding', USE_OF_FUNDS, 2),
    # The "7. Platform" slide's line is a product statement too (tests_memo_role_wording.py). Product
    # details rank last, so every ref the stored replies cite is unchanged.
    ('S10', 'Product', 'One intelligence engine powering founders, investors, buyers and sellers', 1),
)


def items(extra=()):
    out = [GroundedItem(ref=ref, kind='statement', category=category, statement=statement, status=SELF_REPORTED,
                        sources=(SourceRef(document_id=1, page_number=page),))
           for ref, category, statement, page in STATEMENTS]
    return tuple(out) + tuple(extra)


def before(doc):
    with open(os.path.join(DATA, f'memo_doc{doc}_before.json'), encoding='utf-8') as f:
        return json.load(f)['sections']


def kinds(found):
    return sorted({p.kind for p in found})


# -- 1. the launch date has passed -----------------------------------------------------

class PassedLaunchDateTests(SimpleTestCase):

    def test_august_2026_has_passed_on_the_report_date(self):
        passed = memo_synthesis.passed_dates(items(), REPORT_DATE)
        self.assertEqual([(p.ref, p.written, p.launch) for p in passed], [('S8', 'August 2026', True)])

    def test_control_before_august_nothing_has_passed(self):
        self.assertEqual(memo_synthesis.passed_dates(items(), datetime.date(2026, 7, 31)), [])
        found = memo_synthesis.problems(
            {'executive_summary': 'The company states a planned launch date of August 2026 [S8].'},
            items(), datetime.date(2026, 7, 31))
        self.assertEqual(found, [])

    def test_every_future_reading_in_both_memos_is_found(self):
        cases = {
            12: ('an August 2026 target launch date [S8]', 'a launch is targeted for August 2026 [S8]',
                 'exists ahead of an August 2026 launch [S8]', 'If the platform launches as stated in August 2026',
                 'is a pre-launch private-market intelligence platform'),
            13: ('a planned launch date of August 2026', 'at launch in August 2026',
                 'the company launches in August 2026 as stated [S8]', 'if the August 2026 launch is delayed',
                 'in place ahead of the August 2026 launch [S8]?'),
        }
        for doc, phrases in cases.items():
            found = [p for p in memo_synthesis.problems(before(doc), items(), REPORT_DATE) if p.kind == 'past_date']
            for phrase in phrases:
                with self.subTest(doc=doc, phrase=phrase):
                    self.assertTrue(any(phrase in p.sentence for p in found), phrase)

    def test_the_fallback_states_the_deck_date_and_that_the_outcome_is_unverified(self):
        sections = {'executive_summary': 'The company states it has a working platform with dozens of user-facing '
                                         'capabilities and an August 2026 target launch date [S8].'}
        out, changes = memo_synthesis.apply_fallbacks(sections, items(), REPORT_DATE)
        self.assertEqual(out['executive_summary'],
                         f'The deck states: "{TRACTION}" [S8]. This report was generated on 2026-12-10, after August '
                         '2026; whether this took place has not been verified.')
        self.assertEqual(changes[0][0], 'restated')

    def test_a_question_about_the_passed_launch_becomes_a_question_about_what_happened(self):
        sections = {'questions_for_management': '- Is there any customer pipeline in place ahead of the August '
                                                '2026 launch [S8]?'}
        out, _ = memo_synthesis.apply_fallbacks(sections, items(), REPORT_DATE)
        self.assertEqual(out['questions_for_management'],
                         '- The deck states a date of August 2026 [S8]: what happened on or since that date, and '
                         'what is live today?')

    def test_control_the_corrected_wording_passes(self):
        text = ('The deck states an August 2026 launch for a working platform with dozens of user-facing '
                'capabilities [S8]; this report was generated after that date, and whether the launch took place '
                'has not been verified.')
        self.assertEqual(memo_synthesis.problems({'executive_summary': text}, items(), REPORT_DATE), [])

    def test_live_run_sentences_from_the_first_regeneration(self):
        """QA documents 14/15 (2026-12-11): what the checks must leave alone, and one they must catch."""
        kept = {
            'base_scenario': 'Disclosed: The company states a platform with an August 2026 launch [S8] — a date that '
                             'has passed — a $100,000 raise at a $2.4M pre-money valuation [S4], and planned use of '
                             'funds covering launch, infrastructure, AI, customer acquisition, and early hiring [S9].',
            'risk_assessment': '3. Launch status unverified: Whether the launch occurred has not been verified in the '
                               'evidence, and no post-launch data is present.',
            'downside_scenario': 'Missing: Current financial position, customer identity, pricing, any traction '
                                 'metrics, and independent confirmation of the August 2026 launch the deck states [S8].',
            'executive_summary': 'Whether it was launched in August 2026 as the deck states [S8] has not been verified.',
        }
        self.assertEqual(memo_synthesis.problems(kept, items(), REPORT_DATE), [])
        caught = {'open_concerns': '• It is unknown whether the platform the company states was launched in August '
                                   '2026 [S8] has generated any paying customers.'}
        self.assertEqual(kinds(memo_synthesis.problems(caught, items(), REPORT_DATE)), ['past_date'])

    def test_the_prompt_gives_the_report_date_and_the_passed_date(self):
        pipeline = ZeldaIntelligencePipelineV2()
        context = mock.Mock(items=items(), company='Interlink Foundry LLC', consistency_notes=(),
                            verification='no_claims', document_id=1)
        context.to_prompt_payload.return_value = {'items': []}
        client = mock.Mock()
        client.messages.create.return_value = mock.Mock(content=[mock.Mock(text='{}')], usage=None)
        with mock.patch('zelda_api.anthropic_client.background_anthropic_client', return_value=client), \
             mock.patch('zelda_api.circuit_breaker.call_with_breaker',
                        side_effect=lambda name, fn, **kw: fn(**kw)):
            pipeline._call_claude_for_memo(context, report_date=REPORT_DATE)
        kwargs = client.messages.create.call_args.kwargs
        user = kwargs['messages'][0]['content']
        self.assertIn('Report date: 2026-12-10.', user)
        self.assertIn('Passed date: August 2026 [S8] is before the report date (rule 12).', user)
        self.assertIn('Never call it planned, targeted, upcoming or expected', kwargs['system'])


# -- 2. forecasts, topics and judgments the deck does not support ---------------------

class UnsupportedSynthesisTests(SimpleTestCase):

    FLAGGED = {
        12: {
            'forecast': ('the most likely near-term outcome is an early-stage product with limited initial customers, '
                         'requiring a subsequent raise',
                         'could be exhausted on infrastructure'),
            'later_funding': ('requiring a subsequent raise', 'whose membership revenue funds the next raise'),
            'unsupported_topic': ('compete with better-funded incumbents', 'or regulatory analysis is disclosed'),
            'investment_case': ('the entire investment case rests on a single self-reported slide summary',
                                'the entire investment thesis rests on future execution'),
        },
        13: {
            'forecast': ('requires additional time and capital', 'may be insufficient to reach a proof point'),
            'later_funding': ('could establish a replicable revenue base before requiring a larger institutional round',),
            'unsupported_topic': ('proprietary, or legally compliant', 'in compliance with applicable regulations',
                                  'Are there any regulatory constraints on providing valuation services'),
            'investment_case': ('its materiality to the investment thesis', 'providing a defined entry point for '
                                                                            'discussion'),
        },
    }

    def test_every_flagged_phrase_in_both_memos_is_found(self):
        for doc, by_kind in self.FLAGGED.items():
            found = memo_synthesis.problems(before(doc), items(), REPORT_DATE)
            for kind, phrases in by_kind.items():
                for phrase in phrases:
                    with self.subTest(doc=doc, kind=kind, phrase=phrase):
                        self.assertTrue(any(p.kind == kind and phrase in p.sentence for p in found), phrase)

    def test_after_the_fallback_none_of_them_remains(self):
        for doc, by_kind in self.FLAGGED.items():
            out, _ = memo_synthesis.apply_fallbacks(before(doc), items(), REPORT_DATE)
            text = '\n'.join(str(v) for v in out.values())
            self.assertEqual(memo_synthesis.problems(out, items(), REPORT_DATE), [], doc)
            for phrases in by_kind.values():
                for phrase in phrases:
                    with self.subTest(doc=doc, phrase=phrase):
                        self.assertNotIn(phrase, text)

    def test_a_judgment_about_the_terms_is_found(self):
        """QA document 19's upside line: "the raise is modest ... implying low dilution if the valuation holds"."""
        text = {'upside_scenario': 'Disclosed: the raise is modest at $100,000 [S4], implying low dilution if the '
                                   'valuation holds.'}
        self.assertEqual(kinds(memo_synthesis.problems(text, items(), REPORT_DATE)), ['investment_case'])

    def test_the_fallback_removes_a_list_line_with_its_marker(self):
        sections = {'open_concerns': '• It is unknown whether the capabilities are legally compliant [S3].\n'
                                     '• No market size is stated [S7].'}
        out, _ = memo_synthesis.apply_fallbacks(sections, items(), REPORT_DATE)
        self.assertEqual(out['open_concerns'], '• No market size is stated [S7].')

    def test_controls_are_kept(self):
        kept = {
            'questions_for_management': '- Is a further round planned after the Friends & Family raise [S4]?',
            'open_concerns': '- The $100,000 figure [S4] was not checked, and no external evidence could establish '
                             'or contradict it.',
            'upside_scenario': 'Disclosed: a working platform [S8] and three revenue streams [S6].\nMissing: '
                               'pricing and any paying customer.\nA reviewer could ask: which stream is live?',
        }
        self.assertEqual(memo_synthesis.problems(kept, items(), REPORT_DATE), [])
        out, changes = memo_synthesis.apply_fallbacks(kept, items(), REPORT_DATE)
        self.assertEqual((out, changes), (kept, []))

    def test_control_a_topic_the_evidence_raises_may_be_discussed(self):
        regulated = items((GroundedItem(ref='S10', kind='statement', category='Risk',
                                        statement='Valuation reports require a state regulatory licence',
                                        status=SELF_REPORTED, sources=(SourceRef(document_id=1, page_number=2),)),))
        text = {'risk_assessment': 'The company states valuation reports require a regulatory licence [S10].'}
        self.assertEqual(memo_synthesis.problems(text, regulated, REPORT_DATE), [])

    def test_the_scenario_instructions_ask_for_facts_not_forecasts(self):
        self.assertIn('Disclosed: [the cited facts that reading rests on]', MEMO_SECTION_INSTRUCTIONS)
        self.assertIn('A reviewer could ask: [one question that would test it]', MEMO_SECTION_INSTRUCTIONS)
        self.assertIn('never predict an outcome', MEMO_SECTION_INSTRUCTIONS)


class CurrentRaiseIsNotHistoricalFundingTests(SimpleTestCase):
    """QA document 17: the runway guard called the $100,000 raise in progress "historical funding"."""

    SENTENCE = ('Next evidence to supply: Audited or reviewed financial statements showing revenue, burn rate, and '
                'cash balance as of a stated date, which would allow assessment of commercial progress and runway '
                'against the stated raise [S4, S6, S9].')

    def test_the_raise_in_progress_is_left_as_written(self):
        from .funding_fidelity import NOT_CASH, funding_facts, guard_funding_fidelity
        facts = funding_facts(items(), 'Interlink Foundry LLC')
        self.assertTrue(facts.raise_supported)                   # a current raise is stated [S4]
        self.assertNotIn('S4', facts.funding_refs)
        self.assertNotIn('S9', facts.funding_refs)               # use of funds is not capital raised either
        text, changes = guard_funding_fidelity(self.SENTENCE, facts)
        self.assertEqual((text, changes), (self.SENTENCE, []))
        self.assertNotIn(NOT_CASH, text)

    def test_control_capital_already_raised_is_still_not_runway(self):
        from .funding_fidelity import NOT_CASH, funding_facts, guard_funding_fidelity
        raised = items((GroundedItem(ref='S10', kind='statement', category='Funding',
                                     statement='We raised $250,000 from angels in 2025', status=SELF_REPORTED,
                                     sources=(SourceRef(document_id=1, page_number=2),)),))
        text, changes = guard_funding_fidelity(
            'How long can the company operate on the $250,000 raised [S10]?', funding_facts(raised, 'Interlink'))
        self.assertIn(NOT_CASH, text)
        self.assertEqual(changes, ['funding_not_runway'])


# -- 3. citations name the slide that says it ---------------------------------------------

class CitationAccuracyTests(SimpleTestCase):

    BENCHMARKING = ('Interlink Foundry LLC is a private-market intelligence platform that the company states combines '
                    'verification, valuation, benchmarking, and deal-matching capabilities in a single product [S3].')

    def test_benchmarking_cited_to_s3_is_found(self):
        found = memo_synthesis.problems({'executive_summary': self.BENCHMARKING}, items(), REPORT_DATE)
        self.assertEqual([(p.kind, p.word, p.ref) for p in found], [('citation', 'benchmarking', 'S7')])

    def test_the_fallback_adds_slide_3_s_item(self):
        out, _ = memo_synthesis.apply_fallbacks({'executive_summary': self.BENCHMARKING}, items(), REPORT_DATE)
        self.assertTrue(out['executive_summary'].endswith('in a single product [S3, S7].'))

    def test_the_stored_memo_12_miscitation_is_found(self):
        found = memo_synthesis.problems(before(12), items(), REPORT_DATE)
        self.assertTrue(any(p.kind == 'citation' and p.word == 'benchmarking' and p.ref == 'S7'
                            and p.section == 'executive_summary' for p in found))

    def test_control_a_sentence_citing_each_of_its_items_passes(self):
        text = ('The company states its solution is a living intelligence profile encompassing verification, '
                'valuation, benchmarking, and diligence [S7], delivered through a platform that combines '
                'intelligence, verification, valuation, and matching [S3].')
        self.assertEqual(memo_synthesis.problems({'problem_solution': text}, items(), REPORT_DATE), [])

    def test_the_five_preserved_facts_keep_their_slides(self):
        """Founder [S2], raise and valuation [S4], traction [S8], use of funds [S9]: correct and untouched."""
        sections = {
            'team_assessment': 'The company states the sole founder is Jonathan Mason, described as a veteran, '
                               'full-stack engineer, and solo builder [S2].',
            'financial_analysis': '• Raise amount: the company states it is raising $100,000 in a Friends & Family '
                                  'round at a $2.4M pre-money valuation [S4].\n'
                                  '• Use of proceeds: launch, infrastructure, AI, customer acquisition and early '
                                  'hiring [S9].\n• Prior funding raised: Not found in the extracted evidence.',
            'executive_summary': 'The deck states an August 2026 launch for a working platform with dozens of '
                                 'user-facing capabilities [S8]; whether it took place has not been verified.',
        }
        self.assertEqual(memo_synthesis.problems(sections, items(), REPORT_DATE), [])
        self.assertEqual(memo_synthesis.apply_fallbacks(sections, items(), REPORT_DATE), (sections, []))

    def test_a_clause_about_missing_data_needs_no_citation_of_the_slide_that_uses_the_word(self):
        """QA document 19: "customer acquisition cost data" is absent; it is not slide 14's use of funds."""
        text = {'risk_assessment': "4. Unquantified market: The company provides no market size, revenue potential, "
                                   "or customer acquisition cost data, leaving the commercial opportunity entirely "
                                   "uncharacterized beyond the company's own framing [S7]."}
        self.assertEqual(memo_synthesis.problems(text, items(), REPORT_DATE), [])

    def test_an_unknown_ref_is_reported_and_left_for_the_legend(self):
        text = {'team_assessment': 'Founder named [S2, S99].'}
        found = memo_synthesis.problems(text, items(), REPORT_DATE)
        self.assertEqual([(p.kind, p.ref) for p in found], [('unknown_ref', 'S99')])
        self.assertEqual(memo_synthesis.apply_fallbacks(text, items(), REPORT_DATE)[0], text)


# -- 4. Information Readiness is calculated and shown ------------------------------------------

class ReadinessTests(SimpleTestCase):

    def test_interlink_scores_30_from_seven_disclosed_basics(self):
        readiness = memo_readiness.calculate(mock.Mock(items=items()))
        self.assertEqual(readiness.score, 30)
        earned = {line.label: (line.earned, line.refs) for line in readiness.lines if line.earned}
        self.assertEqual(earned, {
            'Problem stated': (4, ('S1',)), 'Product described': (4, ('S3', 'S10')),
            'Founder or team named': (6, ('S2',)), 'Business model stated': (4, ('S6',)),
            'Current raise amount': (4, ('S4',)), 'Raise terms (valuation or instrument)': (4, ('S4',)),
            'Use of funds': (4, ('S9',)),
        })

    def test_the_text_shows_every_line_and_what_the_score_measures(self):
        text = memo_readiness.render(memo_readiness.calculate(mock.Mock(items=items())), 'A dated revenue figure.')
        self.assertTrue(text.startswith('Score: 30/100\nWhat this measures: '))
        self.assertIn('not an assessment of whether to invest', text)
        for line in ('Basics disclosed: 30 of 30', 'Figures disclosed: 0 of 40', 'Checked: 0 of 30',
                     '• Founder or team named: 6/6 [S2]', '• Current raise amount: 4/4 [S4]',
                     '• Raise terms (valuation or instrument): 4/4 [S4]', '• Use of funds: 4/4 [S9]',
                     '• Revenue figure: 0/10 — No revenue figure was found in the deck.',
                     '• Customer or usage count: 0/10 — No customer, user or usage count was found in the deck.',
                     '• Capital already raised: 0/5 — No capital already raised (prior rounds or cap table) was '
                     'found in the deck.',
                     '• Figures independently verified: 0/20 — Nothing was independently verified: no figure was '
                     'available to check.',
                     'Next evidence to supply: A dated revenue figure.'):
            with self.subTest(line=line):
                self.assertIn(line, text)
        self.assertEqual(IntelligenceMemo(information_readiness=text).readiness_score, 30)

    def test_the_launch_year_is_not_a_traction_count_and_the_raise_is_not_capital_raised(self):
        lines = {line.label: line for line in memo_readiness.calculate(mock.Mock(items=items())).lines}
        self.assertEqual(lines['Customer or usage count'].earned, 0)
        self.assertEqual(lines['Capital already raised'].earned, 0)

    def test_control_checked_figures_move_the_score(self):
        def claim(ref, category, status):
            return GroundedItem(ref=ref, kind='claim', category=category, statement='1,200 customers',
                                status=status, sources=(SourceRef(document_id=1, page_number=1),), claim_id=1)
        one = memo_readiness.calculate(mock.Mock(items=items((claim('C1', 'customers', SELF_REPORTED),))))
        self.assertEqual(one.score, 30 + 10 + 10)          # a count, and a checkable figure
        verified = memo_readiness.calculate(mock.Mock(items=items((claim('C1', 'customers', VERIFIED),))))
        self.assertEqual(verified.score, 30 + 10 + 10 + 20)

    def test_the_model_is_not_asked_for_a_score(self):
        self.assertNotIn('Score: XX/100', MEMO_SECTION_INSTRUCTIONS)
        self.assertIn('Zelda calculates the readiness score itself', MEMO_SECTION_INSTRUCTIONS)


# -- 5. through the real memo writer ---------------------------------------------------

class InterlinkMemoWriterTests(TestCase):
    """_generate_memo on the deck's own chunks, Claude stubbed with the stored 2026-12-10 replies."""

    @classmethod
    def setUpTestData(cls):
        from zelda_api import truth_delta_tasks
        from zelda_api.vector_models import DocumentChunk, DocumentSource
        cls.user = get_user_model().objects.create_user('interlink_memo_owner', password='x')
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

    def context(self):
        from zelda_api.tests import grounded_context_for
        context = grounded_context_for(self.doc)
        # The stored replies cite the QA document's refs; this document must number them the same way.
        self.assertEqual([(i.ref, i.statement) for i in context.items],
                         [(ref, statement) for ref, _, statement, _ in STATEMENTS])
        return context

    def generate(self, *replies):
        pipeline = ZeldaIntelligencePipelineV2()
        with mock.patch.object(pipeline, '_call_claude_for_memo', side_effect=[dict(r) for r in replies]) as call:
            result = pipeline._generate_memo(self.context(), report_date=REPORT_DATE)
        self.assertNotIn('error', result, result.get('error'))
        return IntelligenceMemo.objects.get(document=self.doc), call

    def stored_sections(self, memo):
        return {key: getattr(memo, key) for key in MEMO_JSON_KEYS if key != 'evidence_level'}

    def test_a_repair_is_requested_with_the_problems_listed(self):
        for doc in (12, 13):
            with self.subTest(doc=doc):
                _, call = self.generate(before(doc), before(doc))
                self.assertEqual(call.call_count, 2)
                draft, found = call.call_args_list[1].kwargs['repair']
                self.assertEqual(call.call_args_list[1].kwargs['report_date'], REPORT_DATE)
                self.assertTrue({'past_date', 'forecast', 'investment_case', 'unsupported_topic'} <= set(kinds(found)))

    def test_when_the_repair_repeats_the_draft_the_stored_memo_is_still_clean(self):
        for doc in (12, 13):
            with self.subTest(doc=doc):
                memo, _ = self.generate(before(doc), before(doc))
                sections = self.stored_sections(memo)
                self.assertEqual(memo_synthesis.problems(sections, self.context().items, REPORT_DATE), [])
                text = '\n'.join(sections.values())
                for phrase in ('target launch', 'planned launch', 'pre-launch', 'most likely', 'subsequent raise',
                               'investment case', 'investment thesis', 'legally', 'regulat', 'entry point'):
                    self.assertNotIn(phrase, text)
                self.assertIn('[S2]', memo.team_assessment)                            # founder, slide 13
                raise_line = next(line for line in memo.financial_analysis.splitlines() if 'Raise amount' in line)
                for fact in ('$100,000', '$2.4M pre-money valuation', '[S4]'):   # raise and valuation, slide 1
                    self.assertIn(fact, raise_line)
                self.assertIn('[S9]', memo.financial_analysis)                         # use of funds, slide 14
                # prior funding; narrowed to what extraction read, since not every slide sentence is a record
                self.assertIn('Not found in the statements extracted from the deck', memo.financial_analysis)
                self.assertIn('[S8]', memo.executive_summary)                          # traction, slide 11
                self.assertIn('whether this took place has not been verified', memo.executive_summary)
                self.assertTrue(memo.information_readiness.startswith('Score: 30/100\n'))
                self.assertEqual(memo.readiness_score, 30)

    def test_memo_12_executive_summary_cites_slide_3_for_benchmarking(self):
        memo, _ = self.generate(before(12), before(12))
        self.assertIn('benchmarking', memo.executive_summary)
        self.assertIn('[S3, S7]', memo.executive_summary)

    def test_a_clean_repair_is_stored_as_written(self):
        repaired = dict(before(12))
        repaired.update({
            'executive_summary': 'Interlink Foundry LLC states it combines intelligence, verification, valuation and '
                                 'matching in one platform [S3]. The deck states an August 2026 launch for a working '
                                 'platform [S8]; whether it took place has not been verified. The company states it '
                                 'is raising $100,000 at a $2.4M pre-money valuation [S4].',
            'base_scenario': 'Disclosed: a working platform [S8] and a $100,000 raise [S4].\nMissing: revenue, '
                             'customers and burn.\nA reviewer could ask: what is live today?',
        })
        clean = memo_synthesis.apply_fallbacks(repaired, self.context().items, REPORT_DATE)[0]
        memo, call = self.generate(before(12), clean)
        self.assertEqual(memo.executive_summary, clean['executive_summary'])
        self.assertEqual(memo.base_scenario, clean['base_scenario'])

    def test_control_a_clean_first_draft_makes_one_call(self):
        clean = memo_synthesis.apply_fallbacks(before(13), self.context().items, REPORT_DATE)[0]
        _, call = self.generate(clean)
        self.assertEqual(call.call_count, 1)


# -- 5. a later raise the evidence never mentions -------------------------------------

# Doc 21's downside scenario as stored by the QA worker on 2026-12-11 (order ee93a752).
DOC21_DOWNSIDE = (
    "Disclosed: The company states a solo founder [S2], no prior funding in the extracted evidence, and a raise of "
    "only $100,000 intended to cover five categories of spend including hiring and customer acquisition [S9].\n"
    "Missing: Any evidence that the deck's stated August 2026 launch [S8] produced users, customers, or revenue, or "
    "that the $100,000 raise is sufficient to reach a subsequent funding milestone.\n"
    "A reviewer could ask: If the Friends & Family round is not fully subscribed, what is the minimum viable capital "
    "to sustain operations, and what milestones would be deferred?")
QUESTION = 'What milestones is the current raise [S4] intended to fund?'


class LaterFundingAssumptionTests(SimpleTestCase):

    def test_the_stored_doc_21_assumption_is_found(self):
        found = memo_synthesis.problems({'downside_scenario': DOC21_DOWNSIDE}, items(), REPORT_DATE)
        self.assertEqual([(p.kind, p.word) for p in found], [('later_funding', 'subsequent funding')])

    def test_it_becomes_the_milestone_question_and_the_rest_of_the_line_stays(self):
        out, changes = memo_synthesis.apply_fallbacks({'downside_scenario': DOC21_DOWNSIDE}, items(), REPORT_DATE)
        lines = out['downside_scenario'].split('\n')
        self.assertEqual(lines[1], "Missing: Any evidence that the deck's stated August 2026 launch [S8] produced "
                                   f"users, customers, or revenue. {QUESTION}")
        self.assertEqual(lines[0], DOC21_DOWNSIDE.split('\n')[0])                 # untouched lines kept exactly
        self.assertEqual(lines[2], DOC21_DOWNSIDE.split('\n')[2])
        self.assertNotIn('subsequent', out['downside_scenario'])
        self.assertEqual([c[0] for c in changes], ['asked'])
        self.assertEqual(memo_synthesis.problems(out, items(), REPORT_DATE), [])

    def test_the_question_cites_the_slide_stating_the_current_raise(self):
        self.assertEqual(memo_synthesis.current_raise_ref(items()), 'S4')
        no_raise = tuple(i for i in items() if i.ref != 'S4')
        out, _ = memo_synthesis.apply_fallbacks({'open_concerns': '• The raise funds the company to the next round.'},
                                                no_raise, REPORT_DATE)
        self.assertEqual(out['open_concerns'], '• What milestones is the current raise intended to fund?')

    def test_statements_and_presupposing_questions_are_replaced(self):
        for text in ('The raise is sized to reach the next funding round [S4].',
                     'Membership revenue could bridge the company to a follow-on round [S6].',
                     'Will the $100,000 fund the company until the next round [S4]?'):
            with self.subTest(text=text):
                out, _ = memo_synthesis.apply_fallbacks({'open_concerns': text}, items(), REPORT_DATE)
                self.assertEqual(out['open_concerns'], QUESTION)

    def test_the_question_is_asked_once_per_section(self):
        text = '• The raise reaches the next round [S4].\n• Revenue funds a later round [S6].'
        out, _ = memo_synthesis.apply_fallbacks({'open_concerns': text}, items(), REPORT_DATE)
        self.assertEqual(out['open_concerns'], f'• {QUESTION}')

    def test_control_stating_the_gap_or_asking_whether_a_raise_is_planned_passes(self):
        for text in ('The deck does not mention a subsequent raise [S4].',
                     'No later funding round is disclosed.',
                     'Does the company plan a later raise?',
                     QUESTION):
            with self.subTest(text=text):
                self.assertEqual(memo_synthesis.problems({'open_concerns': text}, items(), REPORT_DATE), [])

    def test_the_prompt_asks_for_the_milestone_question(self):
        prompt = ' '.join(MEMO_SECTION_INSTRUCTIONS.split())
        self.assertIn('Do not assume a later raise: ask what milestones the current raise is intended to fund.', prompt)


# -- 6. the order's date and the analysis date are labelled separately -----------------

class ReportDateLabelTests(TestCase):

    def setUp(self):
        from billing.models import ZeldaOrder
        from django.utils import timezone
        from .vector_models import DocumentSource
        user = get_user_model().objects.create_user('dates', 'dates@example.com', 'x')
        self.doc = DocumentSource.objects.create(uploaded_by=user, source_entity='Interlink Foundry LLC',
                                                 filename='deck.pdf', raw_text_full='x' * 400)
        self.analysis = DocumentSource.objects.create(uploaded_by=user, source_entity='Interlink Foundry LLC',
                                                      filename='deck.pdf', raw_text_full='x' * 400)
        self.completed = timezone.make_aware(datetime.datetime(2026, 12, 10, 18, 0))
        self.generated = timezone.make_aware(datetime.datetime(2026, 12, 11, 1, 4))
        memo = IntelligenceMemo.objects.create(document=self.analysis, executive_summary='x')
        IntelligenceMemo.objects.filter(pk=memo.pk).update(created_at=self.generated)
        self.order = ZeldaOrder.objects.create(
            user=user, source_document=self.doc, analysis_document=self.analysis,
            product='ic_memo', reports=['ic_memo'], amount=0, status='ready', paid_at=self.completed,
            finished_at=self.completed)

    def header(self, key):
        from django.template.loader import render_to_string
        from billing.zelda_views import report_dates
        html = render_to_string('billing/zelda_report.html', {'order': self.order, 'report_name': 'R', 'sections': [],
                                                              **report_dates(self.order, key)})
        return ' '.join(html.split(' · ', 1)[1].split('</p>', 1)[0].split())

    def test_the_ic_memo_shows_the_order_and_analysis_dates(self):
        self.assertEqual(self.header('ic_memo'), 'Order completed Dec 10, 2026 · Analysis generated Dec 11, 2026')

    def test_the_word_generated_no_longer_labels_the_memo_order_date(self):
        self.assertNotIn('Generated Dec 10', self.header('ic_memo'))

    def test_control_other_reports_keep_their_single_generated_date(self):
        # Entity and the other reports are unchanged by the memo release.
        self.assertEqual(self.header('entity'), 'Generated Dec 10, 2026')
