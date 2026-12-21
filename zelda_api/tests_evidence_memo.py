"""
The evidence renderer in the memo stage, behind ZELDA_IC_MEMO_EVIDENCE_RENDERER (default off).

Flag off: the memo task builds its context without records, the renderer never runs, and the memo is the generated
one. Flag on: the nine evidence sections are written from the document's own records (statements, claims, the latest
check report, the deck's text layer) and cite only refs the context assigned; the other sections are unchanged.
Missing or incomplete evidence (no check report, no claims, no records, records over the context's cap, a stale check
row, a deck line no record holds) never yields a quote, figure or check outcome that no record supports.

The deck is synthetic. The model is stubbed: no network, no model call.
"""
import re
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from . import grounded_context, tasks, truth_delta_tasks
from .evidence_memo import (SECTION_FIELDS, check_fidelity, check_statuses, evidence_sections, ledger, snapshot,
                            structured_sections)
from .evidence_memo.figures import figures
from .evidence_memo.renderer import _OUTCOME
from .grounded_context import GroundedContext
from .intelligence_pipeline import MEMO_JSON_KEYS, ZeldaIntelligencePipelineV2
from .principal import ORIGIN_TASK, Principal
from .truth_delta_models import TruthDeltaReport
from .vector_models import DocumentChunk, DocumentSource, IntelligenceMemo

FIELDS = [field for _, field in SECTION_FIELDS]
FOOTER = 'Acme Orbital | Confidential'
PAGES = (
    (1, 'Acme Orbital Sensors - Seed Deck', ['Satellite-linked flow meters for municipal water systems',
                                             'Based in Tulsa, Oklahoma. Founded 2023']),
    (2, 'Traction', ['Revenue for fiscal 2025 was $1.2 million.', '48 utilities on paid contracts.',
                     'Waitlist growing every month']),
    (3, 'Financials', ['Cash on hand: $900,000 as of June 30, 2026.', 'Average monthly burn: $150,000 in H1 2026.',
                       'This deck does not include our gross margin.', 'Financial projections available on request']),
    (4, 'Team', ['Jordan Vale, founder and CEO, former utility engineer.']),
    (5, 'The Ask', ['We are raising $4 million in a seed round.']),
)
# On the deck's text layer only, never in a chunk: no record can hold it.
UNEXTRACTED = 'Net revenue retention reached 118% in 2025.'
STUB = {key: f'Generated {key} text.' for key in MEMO_JSON_KEYS}
STUB['evidence_level'] = 'PARTLY_EVIDENCED'


def make_deck(name='acme', with_report=True, stale_row=False, pages=PAGES, company='Acme Orbital Sensors'):
    user = get_user_model().objects.create_user(f'{name}_owner', password='x')
    text = []
    for page, title, lines in pages:
        text += [f'[[zelda:page {page}]]', title] + lines + ([UNEXTRACTED] if page == 2 and pages is PAGES else []) + [
            FOOTER, f'Slide {page}']
    doc = DocumentSource.objects.create(filename=f'{name}.pdf', source_entity=company, uploaded_by=user,
                                        document_type='pitch_deck', status='analyzing', raw_text_full='\n'.join(text))
    for index, (page, title, lines) in enumerate(pages):
        DocumentChunk.objects.create(document=doc, chunk_index=index, page_number=page, section_title=title,
                                     raw_text='\n'.join([title] + lines + [f'{FOOTER} Slide {page}']), token_count=30)
    pipeline = ZeldaIntelligencePipelineV2()
    pipeline.used_chunks = set()
    pipeline._analyze_document(doc, '')
    with mock.patch.object(truth_delta_tasks.verify_document_truth_delta, 'delay'):
        truth_delta_tasks.extract_claims_from_insights(doc.id)
    if with_report:
        rows = [dict(category=c.category, claim_id=c.pk, claimed_value_numeric=c.claimed_value_numeric,
                     zelda_state='insufficient', zelda_reason='no_external_data')
                for c in doc.claimed_datapoints.all()]
        if stale_row:
            rows.append(dict(category='Revenue', claim_id=999999, claimed_value_numeric=1.2e6,
                             zelda_state='verified', zelda_reason='matched'))
        TruthDeltaReport.objects.create(document=doc, engine_version='td.4', details={'comparison': rows})
    return doc


def generate(doc, flag):
    with override_settings(ZELDA_IC_MEMO_EVIDENCE_RENDERER=flag), \
            mock.patch.object(tasks.intelligence_pipeline, '_call_claude_for_memo', return_value=dict(STUB)) as model, \
            mock.patch.object(tasks.notify_document_processed, 'delay'):
        result = tasks.generate_intelligence_memo(doc.id)
    assert result.get('status') == 'success', result
    memo = IntelligenceMemo.objects.get(document=doc)
    return {field: getattr(memo, field) for field in [f for f in MEMO_JSON_KEYS if hasattr(memo, f)]}, model


def context(doc, records=True):
    return GroundedContext.build(Principal.for_user(doc.uploaded_by, ORIGIN_TASK), doc, evidence_records=records)


def rendered(memo):
    return '\n'.join(memo[f] for f in FIELDS)


def cited(text):
    return {ref.strip() for group in re.findall(r'\[([SCP]\d+(?:,\s*[SCP]\d+)*)\]', text) for ref in group.split(',')}


# Text quoted from the deck's text layer rather than from a record: an extraction failure listed under Open Concerns,
# or a topic the deck names without a figure. It is never cited and never counted as evidence.
DECK_TEXT_QUOTE = re.compile(r'Slide \d+ of the deck states “([^”]+)”|“([^”]+)” \(slide \d+, deck text\)')
# The report's own counts of what it read ("2 lines", "3 other deck figures") and slide numbers: not figures about the
# company.
OWN_COUNT = re.compile(r'\b\d+ (?:other deck figures?|lines?|checks?|claims?)\b|\b[Ss]lides? \d+(?:(?:,\s*|\s+and\s+)\d+)*')


def figure_text(text):
    return OWN_COUNT.sub('', DECK_TEXT_QUOTE.sub('', text))


def deck_text_quotes(text):
    return [a or b for a, b in DECK_TEXT_QUOTE.findall(text)]


def record_figures(doc, ctx):
    texts = [i.statement for i in ctx.items] + list(doc.claimed_datapoints.values_list('source_sentence', flat=True))
    return {(f.kind, round(f.value, 6)) for t in texts for f in figures(t) if f.kind != 'year'}


class FlagOffTests(TestCase):
    def test_off_by_default(self):
        from django.conf import settings
        self.assertFalse(settings.ZELDA_IC_MEMO_EVIDENCE_RENDERER)

    def test_flag_off_is_the_generated_path(self):
        doc = make_deck()
        with mock.patch('zelda_api.evidence_memo.evidence_sections') as renderer, \
                mock.patch.object(grounded_context, '_evidence_records') as records:
            memo, model = generate(doc, False)
        renderer.assert_not_called()
        records.assert_not_called()
        self.assertGreaterEqual(model.call_count, 1)
        self.assertIsNone(context(doc, records=False).evidence)
        # The rendered fields hold the generated text (as the guards left it), not the renderer's.
        on = evidence_sections(context(doc))
        for field in FIELDS:
            self.assertNotEqual(memo[field], on[field], field)


class FlagOnTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.doc = make_deck()
        cls.off, cls.model_off = generate(cls.doc, False)
        cls.on, cls.model = generate(cls.doc, True)
        cls.ctx = context(cls.doc)

    def test_the_nine_sections_are_the_renderer_s_and_the_rest_are_unchanged(self):
        expected = evidence_sections(self.ctx)
        for field in FIELDS:
            self.assertEqual(self.on[field], expected[field], field)
        # Executive Summary and Business Model are rendered from the selected records (StructuredSectionTests).
        structured, _ = structured_sections(self.ctx, None, STUB)
        for field, value in self.off.items():
            if field in structured:
                self.assertEqual(self.on[field], structured[field], field)
            elif field not in FIELDS:
                self.assertEqual(self.on[field], value, field)

    def test_every_citation_is_a_context_ref_and_every_quote_is_in_a_cited_record(self):
        items = {i.ref: i for i in self.ctx.items}
        text = rendered(self.on)
        self.assertTrue(cited(text))
        self.assertLessEqual(cited(text), set(items))
        quotes = re.findall(r'“([^”]{8,}?)”\s*\[([SC]\d+(?:,\s*[SC]\d+)*)\]', text)
        self.assertTrue(quotes)
        for quote, group in quotes:
            refs = [r.strip() for r in group.split(',')]
            self.assertTrue(any(quote in items[r].statement for r in refs), (quote, refs))

    def test_every_figure_is_a_record_s_or_a_shown_calculation(self):
        allowed = record_figures(self.doc, self.ctx)
        calcs = ledger.build(snapshot(self.ctx))['calculations']
        allowed |= {(f.kind, round(f.value, 6)) for c in calcs if c['status'] == 'computed'
                    for f in figures(f'{c["value"]}')}
        for f in figures(figure_text(rendered(self.on))):
            if f.kind != 'year':
                self.assertIn((f.kind, round(f.value, 6)), allowed, f.raw)
        # Deck-text quotes are the deck's own words, verbatim, and uncited.
        quoted = deck_text_quotes(rendered(self.on))
        self.assertIn('Net revenue retention reached 118% in 2025', quoted)
        for line in quoted:
            self.assertIn(line, self.doc.raw_text_full)

    def test_a_runway_calculation_shows_its_inputs_beside_it(self):
        sentence = next(s for s in re.split(r'(?<=[.?])\s+(?=[A-Z])', self.on['financial_analysis'])
                        if s.startswith('Calculated, not stated') and 'runway' in s)
        self.assertIn('6.0 months', sentence)
        self.assertIn('$900,000', sentence)
        self.assertIn('$150,000', sentence)
        self.assertTrue(cited(sentence))

    def test_the_disclosed_absence_is_a_confirmed_gap_quoted_from_its_record(self):
        ref = next(i.ref for i in self.ctx.items if 'does not include our gross margin' in i.statement)
        self.assertRegex(rendered(self.on), rf'does not include our gross margin[^\n]*\[{ref}\]')

    def test_verification_outcomes_name_the_checked_claims(self):
        claim_refs = {i.ref for i in self.ctx.items if i.kind == 'claim'}
        self.assertTrue(claim_refs)
        self.assertTrue(cited(self.on['zelda_advantage']) & claim_refs)
        self.assertIn('no external evidence was found', rendered(self.on))
        self.assertNotIn(_OUTCOME['corroborated'], rendered(self.on))
        self.assertNotIn(_OUTCOME['conflicting'], rendered(self.on))

    def test_interest_and_on_request_lines_come_from_their_records(self):
        refs = {i.statement: i.ref for i in self.ctx.items if i.kind == 'statement'}
        self.assertIn(f'without figures, “Waitlist growing every month” [{refs["Waitlist growing every month"]}]',
                      self.on['open_concerns'])
        self.assertIn(f'• Available on request: The deck states “Financial projections available on request” '
                      f'[{refs["Financial projections available on request"]}]', self.on['financial_analysis'])

    def test_a_deck_line_no_record_holds_is_never_cited_as_evidence(self):
        self.assertFalse([i for i in self.ctx.items if '118%' in i.statement])
        for field in FIELDS:
            if '118%' in self.on[field]:
                self.assertEqual(field, 'open_concerns')
                line = next(ln for ln in self.on[field].splitlines() if '118%' in ln)
                self.assertFalse(cited(line), line)

    def test_the_running_footer_is_not_an_extraction_failure(self):
        # On every page of the text layer, on a line of its own: a running footer, not a line extraction missed.
        self.assertEqual(self.doc.raw_text_full.count(f'\n{FOOTER}\n'), len(PAGES))
        self.assertNotIn(FOOTER, rendered(self.on))
        self.assertNotIn('Confidential', rendered(self.on))

    def test_a_single_check_reads_as_one(self):
        text = rendered(self.on)
        self.assertNotRegex(text, r'\b(?:of the|All) 1 checks\b|For each,')
        self.assertIn('The one check against public sources', text)
        self.assertNotRegex(text, r'none of which|\b1 other deck figures\b|\b0 other deck figures?\b')

    def test_no_model_call_is_added(self):
        self.assertEqual(self.model.call_count, self.model_off.call_count)


class MissingEvidenceTests(TestCase):
    def assert_grounded(self, doc, memo):
        ctx = context(doc)
        text = rendered(memo)
        self.assertLessEqual(cited(text), {i.ref for i in ctx.items})
        allowed = record_figures(doc, ctx)
        calcs = ledger.build(snapshot(ctx))['calculations']
        allowed |= {(f.kind, round(f.value, 6)) for c in calcs if c['status'] == 'computed'
                    for f in figures(f'{c["value"]}')}
        for f in figures(figure_text(text)):
            if f.kind != 'year':
                self.assertIn((f.kind, round(f.value, 6)), allowed, f.raw)
        for line in deck_text_quotes(text):
            self.assertIn(line, doc.raw_text_full)
        return text

    def test_no_check_report_states_no_check_outcome(self):
        doc = make_deck(with_report=False)
        memo, _ = generate(doc, True)
        text = self.assert_grounded(doc, memo)
        for outcome in _OUTCOME.values():
            self.assertNotIn(outcome, text)
        # A check that never ran found nothing: no search result of any kind is stated for it.
        self.assertNotRegex(text, r'no external evidence|evidence was found|checked 0 claims|: \.')
        self.assertIn('No check against public sources is recorded for the claims from this deck.', memo['zelda_advantage'])
        self.assertRegex(text, r'No check result is recorded for revenue of \$1\.2 million \[C\d+\]')

    def test_a_stale_check_row_is_ignored(self):
        doc = make_deck(stale_row=True)
        memo, _ = generate(doc, True)
        text = self.assert_grounded(doc, memo)
        self.assertNotIn('C999999', text)
        self.assertNotIn(_OUTCOME['corroborated'], text)

    def test_a_deck_with_no_records_renders_no_citation_and_no_figure(self):
        user = get_user_model().objects.create_user('empty_owner', password='x')
        doc = DocumentSource.objects.create(filename='empty.pdf', source_entity='Empty Co', uploaded_by=user,
                                            document_type='pitch_deck', raw_text_full='[[zelda:page 1]]\nEmpty Co')
        memo, _ = generate(doc, True)
        text = rendered(memo)
        self.assertFalse(cited(text))
        self.assertFalse([f for f in figures(figure_text(text)) if f.kind != 'year'])
        self.assertIn('No claim from this deck was checked', memo['zelda_advantage'])

    def test_records_over_the_context_cap_are_neither_quoted_nor_cited(self):
        doc = make_deck()
        with mock.patch.object(grounded_context, 'MAX_STATEMENTS', 3):
            memo, _ = generate(doc, True)
            ctx = context(doc)
            kept = {i.insight_id for i in ctx.items if i.kind == 'statement'}
            text = self.assert_grounded(doc, memo)
        dropped = [i.insight_text for i in doc.insights.exclude(id__in=kept)]
        self.assertTrue(dropped)
        for statement in dropped:
            self.assertNotIn(f'"{statement}"', text)

    def test_a_renderer_failure_saves_no_memo_and_fails_the_stage(self):
        doc = make_deck()
        with override_settings(ZELDA_IC_MEMO_EVIDENCE_RENDERER=True), \
                mock.patch.object(tasks.intelligence_pipeline, '_call_claude_for_memo', return_value=dict(STUB)), \
                mock.patch('zelda_api.evidence_memo.Renderer', side_effect=ValueError('boom')), \
                self.assertLogs('zelda_api.intelligence_pipeline', level='ERROR') as logs:
            result = tasks.generate_intelligence_memo(doc.id)
        doc.refresh_from_db()
        self.assertEqual((result['status'], doc.status), ('error', 'error'))
        self.assertFalse(IntelligenceMemo.objects.filter(document=doc).exists())
        self.assertTrue(any('Evidence renderer failed' in line for line in logs.output))

    def test_a_renderer_that_writes_too_few_sections_fails_the_stage(self):
        doc = make_deck()
        partial = mock.Mock(return_value={'financial_analysis': 'Only one section.'})
        with override_settings(ZELDA_IC_MEMO_EVIDENCE_RENDERER=True), \
                mock.patch.object(tasks.intelligence_pipeline, '_call_claude_for_memo', return_value=dict(STUB)), \
                mock.patch('zelda_api.evidence_memo.evidence_sections', partial), \
                self.assertLogs('zelda_api.intelligence_pipeline', level='ERROR'):
            result = tasks.generate_intelligence_memo(doc.id)
        self.assertEqual(result['status'], 'error')
        self.assertFalse(IntelligenceMemo.objects.filter(document=doc).exists())

class FulfillmentFailureAndRetryTests(TestCase):
    """A renderer failure in a paid IC Memo order, flag on: the order fails, Library and the report page show no
    report, and a retry through the existing retry view produces the rendered memo."""

    def setUp(self):
        from billing.models import ZeldaOrder
        from django.utils import timezone
        self.doc = make_deck()
        self.user = self.doc.uploaded_by
        self.order = ZeldaOrder.objects.create(
            user=self.user, source_document=self.doc, analysis_document=self.doc, product='ic_memo',
            reports=['ic_memo'], amount=499, stripe_session_id='cs_test_renderer_failure', status='processing',
            paid_at=timezone.now())
        self.client.force_login(self.user)
        self.report_url = f'/billing/zelda/orders/{self.order.id}/reports/ic_memo/'

    def memo_stage(self, renderer_fails):
        patches = [override_settings(ZELDA_IC_MEMO_EVIDENCE_RENDERER=True),
                   mock.patch.object(tasks.intelligence_pipeline, '_call_claude_for_memo', return_value=dict(STUB)),
                   mock.patch.object(tasks.notify_document_processed, 'delay')]
        if renderer_fails:
            # The worker passed its self-test; the renderer then fails on this deck. (A renderer that also fails
            # the self-test is refused before the pipeline runs: tests_ic_memo_readiness covers that.)
            patches.append(mock.patch('zelda_api.ic_memo_readiness.renderer_self_test',
                                      return_value=(True, '9 sections rendered')))
            patches.append(mock.patch('zelda_api.evidence_memo.Renderer', side_effect=ValueError('boom')))
        from contextlib import ExitStack
        with ExitStack() as stack:
            for p in patches:
                stack.enter_context(p)
            if renderer_fails:
                stack.enter_context(self.assertLogs('zelda_api.intelligence_pipeline', level='ERROR'))
            return tasks.generate_intelligence_memo(self.doc.id)

    def library_entry(self):
        from zelda_api.library import build_library
        return next(p for p in build_library(self.user)['purchases'] if p['order_id'] == str(self.order.id))

    def test_failure_then_retry(self):
        from billing.fulfillment import reconcile_order
        from billing.tasks import fulfill_zelda_order

        self.assertEqual(self.memo_stage(renderer_fails=True)['status'], 'error')
        self.order.refresh_from_db()
        reconcile_order(self.order)
        self.assertEqual(self.order.status, 'failed')
        self.assertFalse(IntelligenceMemo.objects.filter(document=self.doc).exists())
        entry = self.library_entry()
        self.assertEqual((entry['state'], entry['ready'], entry['reports']), ('failed', False, []))
        # The report page (also the page that is printed) is not served for a failed order.
        self.assertEqual(self.client.get(self.report_url).status_code, 404)

        # Retry: the analysis document leaves its error state, so reconciliation before the queued run starts
        # cannot fail the order again.
        with mock.patch('billing.tasks.fulfill_zelda_order.delay') as queued, \
                self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(self.client.post(f'/billing/zelda/orders/{self.order.id}/retry/').status_code, 200)
        queued.assert_called_once_with(str(self.order.id))
        self.doc.refresh_from_db()
        self.assertEqual(self.doc.status, 'ingested')
        claims = sorted(self.doc.claimed_datapoints.values_list('id', flat=True))
        with mock.patch('zelda_api.tasks.process_document_pipeline.delay') as pipeline, \
                mock.patch('zelda_api.tasks.generate_intelligence_memo.delay') as memo_stage, \
                mock.patch('billing.tasks.monitor_zelda_order.delay'):
            fulfill_zelda_order(str(self.order.id))
        # Only the memo stage runs again: extraction and verification finished, and a full re-run would extract
        # the claims a second time.
        pipeline.assert_not_called()
        memo_stage.assert_called_once_with(self.doc.id)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, 'processing')
        self.assertEqual(self.client.get(self.report_url).status_code, 404)

        # The queued run's memo stage, renderer working.
        self.assertEqual(self.memo_stage(renderer_fails=False)['status'], 'success')
        reconcile_order(self.order)
        self.assertEqual(self.order.status, 'ready')
        self.assertEqual(sorted(self.doc.claimed_datapoints.values_list('id', flat=True)), claims)
        memo = IntelligenceMemo.objects.get(document=self.doc)
        expected = evidence_sections(context(self.doc))
        for field, text in expected.items():
            self.assertEqual(getattr(memo, field), text)
        entry = self.library_entry()
        self.assertTrue(entry['ready'])
        self.assertEqual([r['url'] for r in entry['reports']], [self.report_url])
        page = self.client.get(self.report_url)
        self.assertEqual(page.status_code, 200)
        body = page.content.decode()
        self.assertIn('Evidence cited', body)
        self.assertNotIn('Generated financial_analysis text.', body)
        self.assertNotIn('Generated supported_points text.', body)
        # The check outcomes survive the retry.
        self.assertIn('no external evidence was found', body)
        self.assertNotIn('No check result is recorded', body)

    def test_an_analysis_that_never_finished_verification_runs_the_whole_pipeline_on_retry(self):
        from billing.tasks import fulfill_zelda_order, memo_stage_failed
        TruthDeltaReport.objects.filter(document=self.doc).delete()
        DocumentSource.objects.filter(pk=self.doc.pk).update(status='ingested')
        self.doc.refresh_from_db()
        self.assertFalse(memo_stage_failed(self.doc))
        self.order.status = 'paid'
        self.order.save(update_fields=['status'])
        with mock.patch('zelda_api.tasks.process_document_pipeline.delay') as pipeline, \
                mock.patch('zelda_api.tasks.generate_intelligence_memo.delay') as memo_stage, \
                mock.patch('billing.tasks.monitor_zelda_order.delay'):
            fulfill_zelda_order(str(self.order.id))
        pipeline.assert_called_once()
        memo_stage.assert_not_called()


# Fernway (fixture deck, fictional): the recorded model reply's Risk Assessment, refs as recorded. Re-extraction
# renumbered the records, so its "[S7]" now names the pilots line, not the $40 hardware cost.
FERNWAY = (
    (1, 'Fernway Soil Sensors - Seed Deck', ['Low-cost wireless soil-moisture sensors for vineyards',
                                             'Based in Paso Robles, California. Founded 2025']),
    (2, 'Problem', ['Growers overwater because they cannot see moisture at root depth across every block',
                    'Water costs and drought restrictions are rising']),
    (3, 'Solution', ['Solar-powered sensor stakes that report soil moisture every 15 minutes to a phone app',
                     'Target hardware cost under $40 per sensor']),
    (4, 'Traction', ['Pilots with three vineyards in San Luis Obispo County',
                     'Strong interest from growers and vineyard managers', 'Waitlist growing every month']),
    (5, 'Market', ['Agtech is a multi-billion-dollar market', 'Vineyards are our beachhead']),
    (6, 'Team', ['Priya Nandakumar, Founder & CEO - agricultural engineer', 'Supported by experienced advisors']),
    (7, 'Financials', ['Financial projections available on request']),
    (8, 'The Ask', ['We are raising a seed round to scale manufacturing and sales']),
)
FERNWAY_RISK = (
    '1. No revenue disclosed: The statements extracted from the deck contain no revenue statement, leaving it unclear '
    'whether any commercial transactions have occurred beyond pilot arrangements [S4].\n'
    '2. Hardware cost is a target, not achieved: The company states a target hardware cost of under $40 per sensor '
    '[S7], but does not confirm this has been realized in manufacturing, creating uncertainty about unit economics.\n'
    '3. Pilot stage with no conversion data: The company states pilots with three vineyards [S4] but discloses no '
    'data on pilot outcomes, conversion to paid customers, or customer satisfaction.\n'
    '4. No risk statement in the statements extracted from the deck: The statements extracted from the deck contain '
    'no risk disclosure, meaning the company has not surfaced competitive, operational, or technical risks for '
    'reviewer consideration.\n'
    '5. Thin team disclosure: Only one named team member is identified [S1], with no information on other team '
    'members, advisors, or key hires needed to scale manufacturing and sales [S5].')


def ref_stating(ctx, text):
    return next(i.ref for i in ctx.items if i.kind == 'statement' and text in i.statement)


def groups_after(text, phrase):
    """The citation group that closes the passage holding `phrase`."""
    at = text.index(phrase)
    return cited(re.search(r'\[[SCP]\d+(?:,\s*[SCP]\d+)*\]', text[at:]).group(0))


class FigureCitationTests(TestCase):
    """Flag on: in the sections the model still writes, a figure is cited to a record that states it."""

    @classmethod
    def setUpTestData(cls):
        cls.doc = make_deck('fernway', with_report=False, pages=FERNWAY, company='Fernway Soil Sensors')
        cls.ctx = context(cls.doc)
        cls.cost = ref_stating(cls.ctx, 'under $40 per sensor')
        cls.pilots = ref_stating(cls.ctx, 'Pilots with three vineyards')

    def finished(self, flag, risk=FERNWAY_RISK):
        IntelligenceMemo.objects.filter(document=self.doc).delete()
        reply = dict(STUB, risk_assessment=risk)
        with override_settings(ZELDA_IC_MEMO_EVIDENCE_RENDERER=flag), \
                mock.patch.object(tasks.intelligence_pipeline, '_call_claude_for_memo', return_value=reply), \
                mock.patch.object(tasks.notify_document_processed, 'delay'):
            self.assertEqual(tasks.generate_intelligence_memo(self.doc.id)['status'], 'success')
        return IntelligenceMemo.objects.get(document=self.doc).risk_assessment

    def test_the_recorded_reply_cites_the_figure_to_a_record_that_does_not_state_it(self):
        # The reproduction: as recorded, [S7] is not the cost record, and the flag-off path keeps it.
        self.assertEqual(self.pilots, 'S7')
        self.assertNotEqual(self.cost, 'S7')
        off = self.finished(False)
        self.assertIn('under $40 per sensor [S7]', off)

    def test_flag_on_cites_the_figure_to_the_record_that_states_it(self):
        on = self.finished(True)
        self.assertEqual(groups_after(on, 'under $40 per sensor'), {self.cost})
        # Every figure in the finished section sits before a group holding a record that states it.
        stated = {i.ref: figures(i.statement) for i in self.ctx.items}
        for passage, group in re.findall(r'([^\[\]]*)\[([SCP]\d+(?:,\s*[SCP]\d+)*)\]', on):
            passage = re.sub(r'^\s*\d+\.\s', '', passage.split('\n')[-1])
            for f in [f for f in figures(passage) if f.kind != 'year']:
                self.assertTrue(any(any(abs(f.value - g.value) < 1e-6 for g in stated.get(r.strip(), []))
                                    for r in group.split(',')), (f.raw, group))

    def test_a_figure_no_record_states_is_removed_with_its_sentence(self):
        risk = (f'1. Margin: The company states a 62% gross margin [{self.cost}].\n'
                f'2. Cost: The target hardware cost is under $40 per sensor [{self.cost}].')
        on = self.finished(True, risk)
        self.assertNotIn('62%', on)
        self.assertNotIn('Margin', on)
        self.assertTrue(on.startswith('1. Cost: The target hardware cost is under $40 per sensor'), on)

    def test_a_valid_multi_source_citation_is_kept(self):
        risk = (f'Pilots with three vineyards and a target cost under $40 per sensor [{self.pilots}, {self.cost}] '
                'are the only commercial evidence.')
        on = self.finished(True, risk)
        self.assertEqual(groups_after(on, 'under $40'), {self.pilots, self.cost})

    def test_a_stale_ref_beside_a_valid_one_is_replaced_and_the_valid_one_kept(self):
        from .memo_synthesis import cite_figures_to_their_records
        team = ref_stating(self.ctx, 'Priya Nandakumar')
        text = f'Pilots with three vineyards and hardware under $40 per sensor [{self.pilots}, {team}].'
        fixed, changes = cite_figures_to_their_records(text, self.ctx.items)
        self.assertEqual(groups_after(fixed, 'under $40'), {self.pilots, self.cost})
        self.assertEqual([c[0] for c in changes], ['recited'])

    def test_text_without_a_figure_problem_is_unchanged(self):
        from .memo_synthesis import cite_figures_to_their_records
        text = f'1. Sensors report every 15 minutes [{ref_stating(self.ctx, "every 15 minutes")}].\n\n2. No figure here.'
        self.assertEqual(cite_figures_to_their_records(text, self.ctx.items), (text, []))

    def test_a_figure_in_the_record_s_stated_source_is_stated_by_that_record(self):
        from dataclasses import replace
        from .memo_synthesis import cite_figures_to_their_records
        items = [replace(i, stated_source='Fernway grower survey of 25 vineyards, May 2026') if i.ref == self.cost
                 else i for i in self.ctx.items]
        text = f'The $40 target comes from a survey of 25 vineyards [{self.cost}].'
        self.assertEqual(cite_figures_to_their_records(text, items), (text, []))
        # Without that source, no record states 25: the sentence goes rather than stand cited to the wrong record.
        self.assertEqual(cite_figures_to_their_records(text, self.ctx.items)[0], '')


class StatementCitationTests(TestCase):
    """Flag on: in the sections the model still writes, a cited statement supports the passage it is cited for. The
    reproduction is the recorded Fernway Risk Assessment with its references as recorded."""

    @classmethod
    def setUpTestData(cls):
        cls.doc = make_deck('fernway_prose', with_report=False, pages=FERNWAY, company='Fernway Soil Sensors')
        cls.ctx = context(cls.doc)
        ref = lambda text: ref_stating(cls.ctx, text)  # noqa: E731
        cls.pilots, cls.ask, cls.founder = ref('Pilots with three'), ref('scale manufacturing'), ref('Priya')
        cls.on_request, cls.growers = ref('available on request'), ref('Growers overwater')

    def finished(self, flag, risk=FERNWAY_RISK):
        return FigureCitationTests.finished(self, flag, risk)

    def check(self, text):
        from .memo_synthesis import cite_statements_that_support
        return cite_statements_that_support(text, self.ctx.items)

    def item(self, text, n):
        return next(line for line in text.split('\n') if line.startswith(f'{n}. '))

    def test_the_recorded_references_now_name_other_records(self):
        # As recorded, [S4] named the pilots line and [S5] the Ask; re-extraction renumbered both.
        self.assertEqual((self.on_request, self.growers), ('S4', 'S5'))
        self.assertNotIn(self.pilots, ('S4', 'S5'))
        self.assertNotIn(self.ask, ('S4', 'S5'))
        off = self.finished(False)
        self.assertIn('beyond pilot arrangements [S4]', off)
        self.assertIn('scale manufacturing and sales [S5]', off)

    def test_flag_on_no_finished_passage_cites_a_record_that_supports_none_of_it(self):
        on = self.finished(True)
        # 1: an absence no record states; the citation goes and the gap stays.
        one = self.item(on, 1)
        self.assertIn('contain no revenue statement', one)
        self.assertFalse(cited(one))
        # 3: the pilots are cited to the pilots record only.
        self.assertEqual(groups_after(on, 'pilots with three vineyards'), {self.pilots})
        # 5: the founder record still backs "one named team member"; the clause about scaling cites the Ask.
        self.assertEqual(groups_after(on, 'Only one named team member'), {self.founder})
        self.assertEqual(groups_after(on, 'key hires needed'), {self.ask})
        self.assertNotIn(self.on_request, cited(on))
        self.assertNotIn(self.growers, cited(on))

    def test_records_that_each_support_a_distinct_part_are_kept(self):
        text = (f'Pilots run with three vineyards in San Luis Obispo County and the seed round is raised to scale '
                f'manufacturing and sales [{self.pilots}, {self.ask}].')
        self.assertEqual(self.check(text), (text, []))

    def test_a_stale_record_beside_a_supporting_one_is_removed(self):
        fixed, changes = self.check(f'Pilots run with three vineyards [{self.on_request}, {self.pilots}].')
        self.assertEqual(fixed, f'Pilots run with three vineyards [{self.pilots}].')
        self.assertEqual([c[0] for c in changes], ['recited'])

    def test_an_assertion_no_record_supports_is_omitted_and_the_supported_facts_kept(self):
        text = (f'Pilots run with three vineyards [{self.pilots}], and a distribution deal is signed with a national '
                f'retailer [{self.growers}]. The company signed a supply contract with a Fresno distributor '
                f'[{self.on_request}]. Priya Nandakumar leads the company [{self.founder}].')
        fixed, changes = self.check(text)
        self.assertEqual(fixed, f'Pilots run with three vineyards [{self.pilots}]. Priya Nandakumar leads the '
                                f'company [{self.founder}].')
        self.assertEqual([c[0] for c in changes], ['removed', 'removed'])

    def test_a_record_sharing_its_topic_is_left_when_nothing_better_is_cited(self):
        text = f'1. Thin team disclosure: Only one named team member is identified [{self.founder}].'
        self.assertEqual(self.check(text), (text, []))

    def test_set_citations_and_check_references_are_left_as_written(self):
        text = (f'All three stated figures were checked [{self.on_request}, {self.growers}, {self.ask}]. '
                'Revenue was checked [C1].')
        self.assertEqual(self.check(text), (text, []))


# ---------------------------------------------------------------------------------------------------------------
# Structured Executive Summary and Business Model (fixture round P7, fresh run on c7d19fa). The replies below are the
# P7 failures as written by the model, with the synthetic decks' own references.

PALLET = (
    (1, 'Pallet Ledger - Seed Deck', ['Mis-pick detection for mid-size 3PL warehouses',
                                      'Headquarters: Columbus, Ohio. Incorporated in Delaware, March 2023']),
    (2, 'Solution', ['Software that reads existing ceiling cameras and flags a wrong item before the carton is sealed']),
    (3, 'Traction', ['Annual recurring revenue (ARR): $840,000 as of September 30, 2026',
                     '11 paying customers across 23 warehouse sites']),
    (4, 'Business Model', ['Annual subscription: $6,000 per warehouse site per year', 'One-time setup fee: $1,500 per site']),
    (5, 'The Ask', ['Raising $4.0 million seed round on a SAFE']),
)
BRINDLE = (
    (1, 'Brindle Bay Tutoring - Series A', ['Portland, Oregon. We started in 2023.']),
    (2, 'What we built', ['A marketplace that matches K-12 students with background-checked tutors for live online '
                          'sessions.', 'We take an 18% commission on every booked session.']),
    (3, 'Where we are', ['Gross bookings reached $2.4 million in Q3 2026 (July through September).',
                         'Net revenue for the same quarter was $410,000.']),
    (4, 'The raise', ['We are raising $5 million in a Series A.']),
)


def with_line(pages, page, line):
    return tuple((p, title, lines + [line] if p == page else lines) for p, title, lines in pages)


class StructuredSectionTests(TestCase):
    """Flag on: Executive Summary and Business Model are rendered from the records the reply selects (or, for a reply
    without a selection, the records its prose cites). A status or relationship appears only when a record states it;
    otherwise it is a neutral question. Each failure has a control deck that states the thing."""

    @classmethod
    def setUpTestData(cls):
        cls.fernway = make_deck('st_fernway', with_report=False, pages=FERNWAY, company='Fernway Soil Sensors')
        cls.fernway_done = make_deck('st_fernway_done', with_report=False, company='Fernway Soil Sensors', pages=(
            FERNWAY[:3] + ((4, 'Traction', ['Completed pilots with three vineyards in San Luis Obispo County',
                                            'Strong interest from growers and vineyard managers']),) + FERNWAY[4:]))
        cls.pallet = make_deck('st_pallet', with_report=False, pages=PALLET, company='Pallet Ledger, Inc.')
        # Extraction does not keep a prose growth-driver line today (it keeps "11 customers added a second site in
        # 2026." from "Growth comes from ...: 7 of the 11 customers added ..."), so the control deck's record is added as
        # extraction would store it: a Traction statement sourced to slide 3.
        driver = 'Growth comes from existing customers adding warehouse sites after their first site'
        cls.pallet_driver = make_deck('st_pallet_driver', with_report=False, company='Pallet Ledger, Inc.',
                                      pages=with_line(PALLET, 3, driver + '.'))
        from .vector_models import IntelligenceInsight
        insight = IntelligenceInsight.objects.create(
            document=cls.pallet_driver, insight_type='statement', category='Traction', insight_text=driver,
            confidence_score=0.9, source_attribution='Slide 3')
        insight.source_chunks.add(cls.pallet_driver.chunks.get(page_number=3))
        cls.brindle = make_deck('st_brindle', with_report=False, pages=BRINDLE, company='Brindle Bay Tutoring, Inc.')
        cls.brindle_basis = make_deck('st_brindle_basis', with_report=False, company='Brindle Bay Tutoring, Inc.',
                                      pages=with_line(BRINDLE, 3, 'Net revenue is the 18% commission we keep on gross '
                                                                  'bookings, after refunds.'))

    def memo(self, doc, flag=True, **reply):
        IntelligenceMemo.objects.filter(document=doc).delete()
        with override_settings(ZELDA_IC_MEMO_EVIDENCE_RENDERER=flag), \
                mock.patch.object(tasks.intelligence_pipeline, '_call_claude_for_memo',
                                  return_value=dict(STUB, **reply)), \
                mock.patch.object(tasks.notify_document_processed, 'delay'):
            self.assertEqual(tasks.generate_intelligence_memo(doc.id)['status'], 'success')
        return IntelligenceMemo.objects.get(document=doc)

    def refs(self, doc):
        ctx = context(doc)
        return ctx, (lambda text: ref_stating(ctx, text))

    def assert_quotes_are_records(self, ctx, text):
        statements = {i.ref: i.statement for i in ctx.items if i.kind == 'statement'}
        for quote, group in re.findall(r'“([^”]+)”(?: \(source stated in the deck: “[^”]+”\))? \[([^\]]+)\]', text):
            self.assertTrue(any(quote in statements.get(r.strip(), '') for r in group.split(',')), (quote, group))

    # ---- Fernway: "completed pilots" -----------------------------------------------------------------------
    def fernway_summary(self, ref):
        return (f'Fernway Soil Sensors is developing solar-powered sensor stakes that report soil moisture every 15 '
                f'minutes to a phone app [{ref("Solar-powered")}]. The company states it has completed pilots with three '
                f'vineyards in San Luis Obispo County and describes a waitlist growing every month '
                f'[{ref("Pilots with three")}, {ref("Waitlist")}].')

    def test_fernway_completed_pilots_is_not_stated_and_the_status_is_asked(self):
        ctx, ref = self.refs(self.fernway)
        reply = self.fernway_summary(ref)
        off = self.memo(self.fernway, False, executive_summary=reply).executive_summary
        self.assertIn('completed pilots', off)                                   # the reproduction, flag off
        on = self.memo(self.fernway, True, executive_summary=reply).executive_summary
        self.assertNotRegex(on, r'(?i)\bcomplet(?:ed|e)\b(?! or what)')
        self.assertIn(f'“Pilots with three vineyards in San Luis Obispo County” [{ref("Pilots with three")}]', on)
        self.assertIn('does not state whether the pilots', on)
        self.assertIn('A reviewer could ask: What is the status of the pilots, and what did they produce?', on)
        self.assertIn('without figures, “Waitlist growing every month”', on)
        self.assert_quotes_are_records(ctx, on)

    def test_control_a_deck_that_states_completion_keeps_it(self):
        ctx, ref = self.refs(self.fernway_done)
        pilots = ref('Completed pilots')
        on = self.memo(self.fernway_done, True, executive_summary=(
            f'The company states it has completed pilots with three vineyards [{pilots}].')).executive_summary
        self.assertIn(f'“Completed pilots with three vineyards in San Luis Obispo County” [{pilots}]', on)
        self.assertNotIn('does not state whether the pilots', on)
        self.assertNotIn('A reviewer could ask: What is the status of the pilots', on)
        # And in a section the model still writes, the stated completion stands.
        text = f'1. Pilots: The company completed pilots with three vineyards [{pilots}].'
        self.assertEqual(check_statuses(ctx, text), (text, []))

    def test_a_status_no_cited_record_states_is_replaced_even_when_many_words_match(self):
        ctx, ref = self.refs(self.fernway)
        pilots = ref('Pilots with three')
        text = (f'3. Pilots: Pilots with three vineyards in San Luis Obispo County were completed in 2026 [{pilots}]. '
                'No revenue is disclosed.')
        fixed, changes = check_statuses(ctx, text)
        self.assertEqual(fixed, f'3. Pilots: The company states “Pilots with three vineyards in San Luis Obispo County” '
                                f'[{pilots}]. No revenue is disclosed.')
        self.assertEqual([(c[0], c[1]) for c in changes], [('status', 'completion')])
        # Held open, it asserts nothing.
        for open_text in (f'The deck does not state whether the pilots were completed [{pilots}].',
                          f'Were the pilots completed [{pilots}]?'):
            self.assertEqual(check_statuses(ctx, open_text), (open_text, []))

    def test_risk_assessment_is_checked_for_statuses_in_the_finished_memo(self):
        ctx, ref = self.refs(self.fernway)
        pilots = ref('Pilots with three')
        on = self.memo(self.fernway, True, risk_assessment=(
            f'1. Pilot stage: The company has completed pilots with three vineyards [{pilots}].')).risk_assessment
        self.assertEqual(on, f'1. Pilot stage: The company states “Pilots with three vineyards in San Luis Obispo '
                             f'County” [{pilots}].')

    # ---- Pallet: growth driver and the dangling clause -----------------------------------------------------
    def pallet_model(self, ref):
        return ('The company generates revenue through two streams: an annual subscription of $6,000 per warehouse site '
                f'per year [{ref("Annual subscription")}] and a one-time setup fee of $1,500 per site '
                f'[{ref("setup fee")}]. Growth is implicitly driven by site count, as the subscription and setup fee are '
                'priced per site rather than per customer; the company states 11 paying customers across 23 warehouse '
                f'sites [{ref("11 paying")}], implying a current average of roughly 2 sites per customer, though no '
                'item states that figure explicitly.')

    def test_pallet_growth_driver_is_a_question_and_no_clause_is_left_dangling(self):
        ctx, ref = self.refs(self.pallet)
        reply = self.pallet_model(ref)
        off = self.memo(self.pallet, False, business_model_analysis=reply).business_model_analysis
        self.assertIn('driven by site count', off)                               # the reproduction, flag off
        on = self.memo(self.pallet, True, business_model_analysis=reply).business_model_analysis
        self.assertNotRegex(on, r'(?i)\bdriven\b|\bimplicitly\b|\bimplying\b|though no item states')
        self.assertIn('The deck does not state what drives the company\'s growth.', on)
        self.assertIn('A reviewer could ask: What does the company identify as the drivers of its growth', on)
        self.assertIn(f'Calculated, not stated by the company, from the stated totals [{ref("11 paying")}]: about 2.1 '
                      'sites per customer; the deck does not state how sites are spread across customers.', on)
        self.assertIn(f'“Annual subscription: $6,000 per warehouse site per year” [{ref("Annual subscription")}]', on)
        # Every sentence is whole: it ends with a full stop or a question mark and no clause hangs off a citation.
        for line in on.split('\n'):
            self.assertRegex(line, r'[.?]$')
        self.assert_quotes_are_records(ctx, on)
        # Each quoted record is its own ;-item (P8 replay: "(company estimate)" inside one quote of a comma list was read
        # as said of the records before it).
        self.assertIn(f'” [{ref("Annual subscription")}]; “One-time setup fee', on)
        self.assertNotRegex(on, r'” \[S\d+\](?:,| and) “')

    def test_control_a_deck_that_explains_its_growth_driver_states_it(self):
        ctx, ref = self.refs(self.pallet_driver)
        driver = ref('Growth comes from')
        on = self.memo(self.pallet_driver, True,
                       business_model_analysis=self.pallet_model(ref)).business_model_analysis
        self.assertIn(f'“Growth comes from existing customers adding warehouse sites after their first site” [{driver}]',
                      on)
        self.assertNotIn('does not state what drives', on)
        self.assertNotIn('drivers of its growth', on)
        text = f'Growth comes from customers adding sites [{driver}].'
        self.assertEqual(check_statuses(ctx, f'Growth is driven by customers adding sites [{driver}].')[1], [])
        self.assertEqual(check_statuses(ctx, text), (text, []))
        # Without the driver record, the same claim cited to the pricing record is replaced.
        _, pref = self.refs(self.pallet)
        fixed, changes = check_statuses(context(self.pallet), f'Growth is driven by site count [{pref("Annual subscription")}].')
        self.assertNotIn('driven', fixed)
        self.assertEqual([c[1] for c in changes], ['cause'])

    # ---- Brindle: "implied commission yield" -----------------------------------------------------------------
    def brindle_model(self, ref):
        return (f'Revenue is generated through an 18% commission taken on every booked session [{ref("18% commission")}]. '
                'The company states gross bookings of $2.4 million in Q3 2026 and net revenue for the same quarter of '
                f'$410,000 [{ref("Gross bookings")}]; the relationship between these two figures and the implied '
                'commission yield is not explained in the deck.')

    def test_brindle_commission_relation_is_a_neutral_question(self):
        ctx, ref = self.refs(self.brindle)
        reply = self.brindle_model(ref)
        off = self.memo(self.brindle, False, business_model_analysis=reply).business_model_analysis
        self.assertIn('implied commission yield', off)                           # the reproduction, flag off
        on = self.memo(self.brindle, True, business_model_analysis=reply).business_model_analysis
        self.assertNotRegex(on, r'(?i)\bimpl(?:y|ies|ied|ying)\b|\byield\b|\btake rate\b|\bconsistent\b|\bbelow\b|'
                                r'\bleakage\b|\bmargin\b|17\.\d')
        self.assertIn('The deck does not state how recognised revenue relates to bookings and the commission rate.', on)
        self.assertRegex(on, r'A reviewer could ask: The deck states gross bookings of \$2\.4 million \(Q3 2026\) and '
                             r'revenue of \$410,000 \(Q3 2026\), and a commission of 18%\. How does recognised revenue '
                             r'relate to bookings and the commission rate \[S\d+(?:, S\d+)*\]\?')
        self.assert_quotes_are_records(ctx, on)

    def test_control_a_deck_that_states_the_commission_basis_states_it(self):
        ctx, ref = self.refs(self.brindle_basis)
        basis = ref('Net revenue is the 18%')
        on = self.memo(self.brindle_basis, True,
                       business_model_analysis=self.brindle_model(ref)).business_model_analysis
        self.assertIn(f'“Net revenue is the 18% commission we keep on gross bookings, after refunds” [{basis}]', on)
        self.assertNotIn('does not state how recognised revenue relates', on)
        self.assertNotIn('How does recognised revenue relate', on)
        self.assert_quotes_are_records(ctx, on)

    # ---- the selection ---------------------------------------------------------------------------------------
    def test_a_model_selection_is_used_and_validated(self):
        ctx, ref = self.refs(self.fernway)
        pilots, product = ref('Pilots with three'), ref('Solar-powered')
        selection = {'executive_summary': {'records': [product, pilots, 'S99', 7], 'topics': ['pilot_status', 'moat']},
                     'business_model_analysis': 'not an object'}
        with self.assertLogs('zelda_api.intelligence_pipeline', 'INFO') as logs:
            memo = self.memo(self.fernway, True, evidence_selection=selection,
                             executive_summary='The company has completed everything [S1].')
        self.assertTrue(memo.executive_summary.startswith(
            f'The company states “Solar-powered sensor stakes that report soil moisture every 15 minutes to a phone app” '
            f'[{product}]; “Pilots with three vineyards in San Luis Obispo County” [{pilots}].'), memo.executive_summary)
        self.assertNotIn('completed everything', memo.executive_summary)
        self.assertIn('What is the status of the pilots', memo.executive_summary)
        self.assertTrue(any(f"executive_summary: rendered from a model selection for document {self.fernway.id}: "
                            f"records ['{product}', '{pilots}'], topics ['pilot_status']" in line for line in logs.output))
        # A reply whose prose cites no record falls back to the default selection from the records.
        self.assertTrue(any('business_model_analysis: rendered from a default selection' in line for line in logs.output))
        # The selection is never stored as memo text.
        self.assertFalse(any('evidence_selection' in (getattr(memo, f) or '') for f in MEMO_JSON_KEYS if hasattr(memo, f)))

    def test_flag_off_ignores_and_never_asks_for_a_selection(self):
        from .evidence_memo.structured import SELECTION_INSTRUCTION
        prompts = []

        def create(**kwargs):
            prompts.append(kwargs['messages'][0]['content'])
            return mock.Mock(content=[mock.Mock(text=__import__('json').dumps(STUB))],
                             usage=mock.Mock(input_tokens=1, output_tokens=1))
        client = mock.Mock()
        client.messages.create.side_effect = create
        for flag in (False, True):
            IntelligenceMemo.objects.filter(document=self.fernway).delete()
            with override_settings(ZELDA_IC_MEMO_EVIDENCE_RENDERER=flag), \
                    mock.patch('zelda_api.anthropic_client.background_anthropic_client', return_value=client), \
                    mock.patch('zelda_api.memo_synthesis.problems', return_value=[]), \
                    mock.patch.object(tasks.notify_document_processed, 'delay'):
                self.assertEqual(tasks.generate_intelligence_memo(self.fernway.id)['status'], 'success')
        self.assertEqual(len(prompts), 2)
        self.assertNotIn(SELECTION_INSTRUCTION, prompts[0])
        self.assertNotIn('evidence_selection', prompts[0])
        self.assertIn(SELECTION_INSTRUCTION, prompts[1])

    @staticmethod
    def first_then_none(found):
        calls = []

        def problems(*args, **kwargs):
            calls.append(1)
            return list(found) if len(calls) == 1 else []
        return problems

    def test_problems_only_in_rendered_sections_are_not_sent_to_repair(self):
        found = [dict(section='business_model_analysis', kind='stray_ref', sentence='x', detail='y'),
                 dict(section='executive_summary', kind='citation', sentence='x', detail='y')]
        calls = {}
        for flag in (False, True):
            IntelligenceMemo.objects.filter(document=self.pallet).delete()
            with override_settings(ZELDA_IC_MEMO_EVIDENCE_RENDERER=flag), \
                    mock.patch.object(tasks.intelligence_pipeline, '_call_claude_for_memo',
                                      return_value=dict(STUB)) as model, \
                    mock.patch('zelda_api.memo_synthesis.problems', side_effect=self.first_then_none(found)), \
                    mock.patch('zelda_api.memo_synthesis.apply_fallbacks', side_effect=lambda s, i, d, *flag: (s, [])), \
                    mock.patch.object(tasks.notify_document_processed, 'delay'):
                self.assertEqual(tasks.generate_intelligence_memo(self.pallet.id)['status'], 'success')
            calls[flag] = model.call_count
        self.assertEqual(calls, {False: 2, True: 1})
        # A problem in a section the model still writes is still sent to repair.
        IntelligenceMemo.objects.filter(document=self.pallet).delete()
        with override_settings(ZELDA_IC_MEMO_EVIDENCE_RENDERER=True), \
                mock.patch.object(tasks.intelligence_pipeline, '_call_claude_for_memo', return_value=dict(STUB)) as model, \
                mock.patch('zelda_api.memo_synthesis.problems', side_effect=self.first_then_none(
                    found + [dict(section='risk_assessment', kind='citation', sentence='x', detail='y')])), \
                mock.patch('zelda_api.memo_synthesis.apply_fallbacks', side_effect=lambda s, i, d, *flag: (s, [])), \
                mock.patch.object(tasks.notify_document_processed, 'delay'):
            tasks.generate_intelligence_memo(self.pallet.id)
        self.assertEqual(model.call_count, 2)
        self.assertEqual([p['section'] for p in model.call_args.kwargs['repair'][1]], ['risk_assessment'])


HARBORLINE = (
    (1, 'Harborline Dental - Series A', ['Dental revenue-cycle software', 'Boston, Massachusetts']),
    (2, 'Problem', ['Problem: Independent dental practices lose an average of $48,000 a year to unbilled procedures '
                    '(company estimate)', 'Front-desk staff reconcile claims by hand']),
    (3, 'Solution', ['Billing-gap analytics that reads practice-management records and flags procedures that were never '
                     'billed', 'Two patents pending']),
    (4, 'Business Model', ['Subscription: $299 per practice per month', '212 dental practices on paid plans']),
)


def add_record(doc, page, text, category='Product'):
    """A statement as extraction stores it (for prose lines extraction does not keep today)."""
    from .vector_models import IntelligenceInsight
    insight = IntelligenceInsight.objects.create(document=doc, insight_type='statement', category=category,
                                                 insight_text=text, confidence_score=0.9,
                                                 source_attribution=f'Slide {page}')
    insight.source_chunks.add(doc.chunks.get(page_number=page))


class ClauseAndCustomerTests(TestCase):
    """P8 replay review: a status rewrite keeps the sentence's supported clauses (Pallet Risk 4), and a target-customer
    sentence is cited to a record that states who the product is for, or omitted (Harborline Problem/Solution)."""

    @classmethod
    def setUpTestData(cls):
        cls.pallet = make_deck('cc_pallet', with_report=False, company='Pallet Ledger, Inc.', pages=with_line(
            with_line(PALLET, 3, '2025 revenue: $310,000'), 3, '2025 net loss: $1.2 million'))
        cls.fernway = make_deck('cc_fernway', with_report=False, pages=FERNWAY, company='Fernway Soil Sensors')
        cls.harbor = make_deck('cc_harbor', with_report=False, pages=HARBORLINE, company='Harborline Dental, Inc.')
        cls.harbor_for = make_deck('cc_harbor_for', with_report=False, pages=HARBORLINE,
                                   company='Harborline Dental, Inc.')
        add_record(cls.harbor_for, 3, 'Built for independent dental practices with one to ten dentists')

    def memo(self, doc, **reply):
        return StructuredSectionTests.memo(self, doc, True, **reply)

    @staticmethod
    def refs(doc):
        ctx = context(doc)
        return ctx, (lambda text: ref_stating(ctx, text))

    # ---- Pallet Risk 4 -----------------------------------------------------------------------------------------
    def pallet_risk(self, ref):
        return (f'4. The 2025 net loss of $1.2 million [{ref("net loss")}] against 2025 revenue of $310,000 '
                f'[{ref("2025 revenue")}] implies a substantial gap between cost base and revenues; the deck-reported '
                'figures do not explain what drove that loss or whether the cost structure has changed in 2026.')

    def test_pallet_risk_keeps_the_supported_clause_beside_the_rewritten_one(self):
        ctx, ref = self.refs(self.pallet)
        loss, revenue = ref('net loss'), ref('2025 revenue')
        fixed, changes = check_statuses(ctx, self.pallet_risk(ref))
        self.assertRegex(fixed, rf'^4\. The company states “[^”]*net loss[^”]*” \[{loss}\]; “[^”]*revenue[^”]*” '
                                rf'\[{revenue}\]\. The deck-reported figures do not explain what drove that loss or '
                                r'whether the cost structure has changed in 2026\.$')
        self.assertNotRegex(fixed, r'\bimpl')
        self.assertEqual([(c[0], c[1]) for c in changes], [('status', 'implication')])
        # And in the finished memo.
        on = self.memo(self.pallet, risk_assessment=self.pallet_risk(ref)).risk_assessment
        self.assertEqual(on.split(' ', 1)[1], fixed.split(' ', 1)[1])          # a lone item is renumbered 1.

    def test_a_clause_without_its_own_reference_is_read_against_the_sentence(self):
        ctx, ref = self.refs(self.fernway)
        pilots = ref('Pilots with three')
        fixed, changes = check_statuses(ctx, f'The company states pilots with three vineyards [{pilots}]; the pilots '
                                             'were completed in 2026.')
        self.assertEqual(fixed, f'The company states pilots with three vineyards [{pilots}].')
        self.assertEqual([(c[0], c[1]) for c in changes], [('omitted', 'completion')])
        # A supported clause beside an open one is untouched.
        text = (f'The company states pilots with three vineyards [{pilots}]; the deck does not state whether they were '
                'completed.')
        self.assertEqual(check_statuses(ctx, text), (text, []))

    # ---- Harborline target customer ------------------------------------------------------------------------------
    def harbor_problem(self, ref, target_ref=None):
        target = f' [{target_ref}]' if target_ref else ''
        return ('The company states that independent dental practices lose an average of $48,000 a year to unbilled '
                f'procedures [{ref("Problem:")}] and that front-desk staff reconcile claims by hand [{ref("Front-desk")}]. '
                f'The target customer is the independent dental practice{target}. The company states the product '
                f'provides billing-gap analytics [{ref("Billing-gap")}].')

    def test_harborline_uncited_target_customer_is_omitted(self):
        ctx, ref = self.refs(self.harbor)
        reply = self.harbor_problem(ref)
        on = self.memo(self.harbor, problem_solution=reply).problem_solution
        self.assertNotIn('target customer', on)
        self.assertEqual(on, reply.replace(' The target customer is the independent dental practice.', ''))

    def test_harborline_target_customer_cited_to_the_problem_record_is_not_stated(self):
        ctx, ref = self.refs(self.harbor)
        fixed, changes = check_statuses(ctx, self.harbor_problem(ref, ref('Problem:')))
        self.assertNotIn('target customer', fixed)
        self.assertIn(f'The company states “Problem: Independent dental practices lose an average of $48,000 a year to '
                      f'unbilled procedures (company estimate)” [{ref("Problem:")}].', fixed)
        self.assertEqual([(c[0], c[1]) for c in changes], [('status', 'customer')])

    def test_control_a_record_that_states_the_customer_is_cited(self):
        ctx, ref = self.refs(self.harbor_for)
        built = ref('Built for independent')
        on = self.memo(self.harbor_for, problem_solution=self.harbor_problem(ref)).problem_solution
        self.assertIn(f'The target customer is the independent dental practice [{built}].', on)
        cited = self.harbor_problem(ref, built)
        self.assertEqual(check_statuses(ctx, cited), (cited, []))
        # Only a record that states the customer and names it: the problem record does neither.
        self.assertNotIn(f'[{ref("Problem:")}].', on.split('The target customer')[1].split('.')[0] + '.')

    def test_a_status_another_record_states_does_not_support_a_record_that_does_not(self):
        # The deck states completion in one record; the claim is cited to a different one.
        doc = make_deck('cc_fernway_done', with_report=False, company='Fernway Soil Sensors', pages=(
            FERNWAY[:3] + ((4, 'Traction', ['Completed pilots with three vineyards in San Luis Obispo County',
                                            'Strong interest from growers and vineyard managers']),) + FERNWAY[4:]))
        ctx, ref = self.refs(doc)
        product = ref('Solar-powered')
        fixed, changes = check_statuses(ctx, f'The company completed its sensor pilots [{product}].')
        self.assertNotIn('completed its', fixed)
        self.assertEqual([(c[0], c[1]) for c in changes], [('status', 'completion')])

    def test_a_customer_record_naming_a_different_customer_is_not_cited(self):
        doc = make_deck('cc_harbor_other', with_report=False, pages=HARBORLINE, company='Harborline Dental, Inc.')
        add_record(doc, 3, 'Built for hospital billing departments')
        ctx, ref = self.refs(doc)
        fixed, changes = check_statuses(ctx, self.harbor_problem(ref))
        self.assertNotIn('target customer', fixed)
        self.assertEqual([(c[0], c[1]) for c in changes], [('omitted', 'customer')])


# ---------------------------------------------------------------------------------------------------------------
# P9 fresh round: Pallet's reply was cut off at max_tokens (output budget); Harborline's model-written sections
# misattributed a qualifier, cited checks for what they did not check, miscounted the checks and said two dates differ.

MODEL_KEYS = ('problem_solution', 'market_analysis', 'team_assessment', 'risk_assessment', 'information_readiness',
              'evidence_level')
HARBOR_FULL = (
    (1, 'Harborline Dental - Series A', ['Dental revenue-cycle software', 'Boston, Massachusetts']),
    (2, 'Problem', ['Problem: Independent dental practices lose an average of $48,000 a year to unbilled procedures '
                    '(company estimate)', 'Front-desk staff reconcile claims by hand']),
    (3, 'Product', ['Billing-gap analytics that reads practice-management records and flags procedures that were never '
                    'billed']),
    (4, 'Traction', ['212 dental practices on paid plans', 'Monthly recurring revenue (MRR): $95,000 as of August 31, '
                                                           '2026']),
    (6, 'Team', ['Ana Whitfield, Co-founder & CEO', '26 employees']),
    (7, 'Financials', ['Cash on hand: $1.8 million as of June 30, 2026', 'Average monthly burn: $210,000 in H1 2026']),
    (8, 'Market', ['U.S. dental revenue-cycle software market: $3.2 billion (company estimate)']),
)


def claim_stating(ctx, text):
    return next(i.ref for i in ctx.items if i.kind == 'claim' and text in i.statement)


def response(text, stop='end_turn'):
    return mock.Mock(content=[mock.Mock(text=text)], usage=mock.Mock(input_tokens=1, output_tokens=1), stop_reason=stop)


class OutputBudgetTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.doc = make_deck('ob_harbor', pages=HARBOR_FULL, company='Harborline Dental, Inc.')

    def run_with(self, flag, *replies, found=()):
        prompts = []
        client = mock.Mock()

        def create(**kwargs):
            prompts.append(kwargs['messages'][0]['content'])
            return replies[min(len(prompts), len(replies)) - 1]
        client.messages.create.side_effect = create
        IntelligenceMemo.objects.filter(document=self.doc).delete()
        with override_settings(ZELDA_IC_MEMO_EVIDENCE_RENDERER=flag), \
                mock.patch('zelda_api.anthropic_client.background_anthropic_client', return_value=client), \
                mock.patch('zelda_api.memo_synthesis.problems',
                           side_effect=StructuredSectionTests.first_then_none(found)), \
                mock.patch('zelda_api.memo_synthesis.apply_fallbacks', side_effect=lambda s, i, d, *flag: (s, [])), \
                mock.patch.object(tasks.notify_document_processed, 'delay'), \
                self.assertLogs('zelda_api.intelligence_pipeline', 'INFO') as logs:
            result = tasks.generate_intelligence_memo(self.doc.id)
        return result, prompts, logs.output

    @staticmethod
    def reduced(**extra):
        return dict({k: STUB[k] for k in MODEL_KEYS}, **extra)

    def test_flag_on_requests_only_the_fields_the_pipeline_reads(self):
        import json
        from .intelligence_pipeline import MEMO_SECTION_INSTRUCTIONS
        _, on, _ = self.run_with(True, response(json.dumps(self.reduced())))
        _, off, _ = self.run_with(False, response(json.dumps(STUB)))
        keys_on = re.search(r'these exact keys:\n\s+(.*)\n', on[0]).group(1)
        self.assertEqual(keys_on, ', '.join(MODEL_KEYS))
        for rendered_field in ('executive_summary', 'business_model_analysis', 'supported_points', 'upside_scenario',
                               'questions_for_management', 'financial_analysis'):
            self.assertNotIn(f'    {rendered_field}:', on[0])
        self.assertIn('    risk_assessment:', on[0])
        self.assertIn('For every section, scenarios included', on[0])     # the general rules stay
        self.assertIn('"evidence_selection"', on[0])
        # Flag off: the full contract, unchanged.
        self.assertIn(', '.join(MEMO_JSON_KEYS), off[0])
        self.assertIn(MEMO_SECTION_INSTRUCTIONS, off[0])
        self.assertNotIn('evidence_selection', off[0])

    def test_a_complete_reduced_reply_saves_the_memo(self):
        import json
        ctx = context(self.doc)
        product, mrr = ref_stating(ctx, 'Billing-gap'), ref_stating(ctx, 'Monthly recurring')
        selection = {'executive_summary': {'records': [product, mrr], 'topics': []},
                     'business_model_analysis': {'records': [mrr], 'topics': ['unit_economics']}}
        result, prompts, logs = self.run_with(True, response(json.dumps(self.reduced(evidence_selection=selection))))
        self.assertEqual(result['status'], 'success')
        self.assertEqual(len(prompts), 1)
        memo = IntelligenceMemo.objects.get(document=self.doc)
        self.assertTrue(memo.executive_summary.startswith(f'The company states “Billing-gap analytics'))
        self.assertIn(f'[{mrr}]', memo.business_model_analysis)
        self.assertTrue(memo.supported_points and memo.questions_for_management)
        self.assertTrue(any('stop_reason=end_turn' in line for line in logs))
        self.assertTrue(any('executive_summary: rendered from a model selection' in line for line in logs))

    def test_a_reply_cut_off_at_max_tokens_fails_with_no_partial_memo(self):
        import json
        full = json.dumps(self.reduced())
        for flag in (True, False):
            for text in (full[:len(full) // 2], full):       # incomplete JSON, and JSON that happens to parse
                result, prompts, logs = self.run_with(flag, response(text, stop='max_tokens'))
                self.assertNotEqual(result.get('status'), 'success', (flag, len(text)))
                self.assertFalse(IntelligenceMemo.objects.filter(document=self.doc).exists())
                self.assertTrue(any('cut off at the output limit' in line for line in logs))
                self.assertFalse(any('JSON parse error' in line for line in logs))

    def test_a_reply_without_selection_or_prose_uses_the_default_selection(self):
        import json
        result, _, logs = self.run_with(True, response(json.dumps(self.reduced())))
        self.assertEqual(result['status'], 'success')
        memo = IntelligenceMemo.objects.get(document=self.doc)
        ctx = context(self.doc)
        self.assertIn(f'“Billing-gap analytics that reads practice-management records and flags procedures that were '
                      f'never billed” [{ref_stating(ctx, "Billing-gap")}]', memo.executive_summary)
        self.assertIn(f'[{ref_stating(ctx, "Monthly recurring")}]', memo.executive_summary)
        self.assertTrue(any('executive_summary: rendered from a default selection' in line for line in logs))
        self.assertTrue(any('business_model_analysis: rendered from a default selection' in line for line in logs))
        self.assert_no_rendered_field_from_model(memo)

    def test_flag_on_repair_asks_for_the_requested_keys_only(self):
        import json
        from .memo_synthesis import Problem
        found = [Problem(kind='citation', section='risk_assessment', sentence='x', detail='y')]
        # A reply that ignores the key list and writes every section: the draft sent back still holds only the
        # requested keys.
        reply = response(json.dumps(STUB))
        _, on, dbg = self.run_with(True, reply, reply, found=found)
        self.assertEqual(len(on), 2, "\n".join(dbg))
        draft = json.loads(re.search(r'## YOUR PREVIOUS DRAFT\n(.*?)\n\n', on[1], re.S).group(1))
        self.assertEqual(sorted(draft), sorted(MODEL_KEYS))
        self.assertIn(f'Return the full corrected JSON object with exactly these keys: {", ".join(MODEL_KEYS)}.', on[1])
        self.assertNotIn('"evidence_selection"', on[1])
        # Flag off: the repair asks for every key, as before.
        full = response(json.dumps(STUB))
        _, off, _ = self.run_with(False, full, full, found=found)
        self.assertEqual(len(off), 2)
        self.assertTrue(off[1].endswith('\nReturn the full corrected JSON object with every key.'))

    def assert_no_rendered_field_from_model(self, memo):
        for field in ('executive_summary', 'business_model_analysis', 'supported_points'):
            self.assertNotEqual(getattr(memo, field), STUB.get(field), field)


class FidelityTests(TestCase):
    """Harborline (P9 fresh round), replayed as the model wrote it, and controls."""

    @classmethod
    def setUpTestData(cls):
        cls.doc = make_deck('fi_harbor', pages=HARBOR_FULL, company='Harborline Dental, Inc.')
        cls.ctx = context(cls.doc)
        cls.apart = make_deck('fi_apart', company='Harborline Dental, Inc.', pages=HARBOR_FULL[:5] + (
            (7, 'Financials', ['Cash on hand: $1.8 million as of March 31, 2026',
                               'Average monthly burn: $210,000 in H1 2026']),) + HARBOR_FULL[6:])

    def s(self, text, ctx=None):
        return ref_stating(ctx or self.ctx, text)

    def c(self, text, ctx=None):
        return claim_stating(ctx or self.ctx, text)

    def test_company_estimate_stays_with_the_48000_figure(self):
        problem, staff = self.s('Problem:'), self.s('Front-desk')
        text = ('The company states that independent dental practices lose an average of $48,000 a year to unbilled '
                f'procedures, based on a company estimate, and that front-desk staff reconcile claims by hand '
                f'[{problem}, {staff}].')
        fixed, changes = check_fidelity(self.ctx, text)
        self.assertEqual(fixed, text.replace(f'company estimate, and', f'company estimate [{problem}], and')
                         .replace(f'[{problem}, {staff}]', f'[{staff}]'))
        self.assertEqual([c[0] for c in changes], ['qualifier'])
        # Control: a group whose records all state the qualifier is left as it is.
        market = self.s('software market')
        both = (f'The loss and the market size are company estimates, both stated by the company '
                f'[{problem}, {market}].')
        self.assertEqual(check_fidelity(self.ctx, both), (both, []))

    def test_a_check_is_cited_only_for_the_claim_it_checked(self):
        staff, employees = self.s('26 employees'), self.c('26 employees')
        text = (f'The company states there are 26 employees in total [{staff}], though no as-of date was stated for '
                f'this figure [{employees}].')
        fixed, changes = check_fidelity(self.ctx, text)
        self.assertEqual(fixed, f'The company states there are 26 employees in total [{staff}], though no as-of date was '
                                f'stated for this figure. Employee count of 26 [{employees}] was checked against public '
                                'sources: no external evidence was found, so no conclusion could be drawn.')
        self.assertEqual([c[0] for c in changes], ['check_citation'])

    def test_market_check_outcome_is_stated_once_and_apart_from_the_missing_date(self):
        market_s, market_c = self.s('software market'), self.c('software market')
        text = (f'The company estimates the U.S. dental revenue-cycle software market at $3.2 billion [{market_s}, '
                f'{market_c}]. No as-of date was stated for this figure [{market_c}]. No source outside the company was '
                f'provided for this estimate, and the claim was checked but no external evidence could be found to '
                f'confirm or contradict it [{market_c}].')
        fixed, _ = check_fidelity(self.ctx, text)
        self.assertEqual(fixed, f'The company estimates the U.S. dental revenue-cycle software market at $3.2 billion '
                                f'[{market_s}]. No as-of date was stated for this figure [{market_s}]. No source outside '
                                f'the company was provided for this estimate, and the claim was checked but no external '
                                f'evidence could be found to confirm or contradict it [{market_c}].')

    def test_a_result_without_the_figure_is_the_recorded_outcome(self):
        market_s, market_c = self.s('software market'), self.c('software market')
        text = (f'4. Market size is a company estimate: The company estimates the market at $3.2 billion [{market_s}] '
                f'with no stated external source. No independent sizing was found [{market_c}].')
        fixed, changes = check_fidelity(self.ctx, text)
        self.assertTrue(fixed.endswith(f'with no stated external source. Market size of $3.2 billion [{market_c}] was '
                                       'checked against public sources: no external evidence was found, so no '
                                       'conclusion could be drawn.'), fixed)
        self.assertEqual([c[0] for c in changes], ['check_outcome'])
        # Control: a sentence that names the figure and states the result keeps its check.
        kept = f'The market size of $3.2 billion was checked and no external evidence was found [{market_c}].'
        self.assertEqual(check_fidelity(self.ctx, kept), (kept, []))

    def test_a_check_count_comes_from_the_recorded_checks(self):
        checks = sorted({i.ref for i in self.ctx.items if i.kind == 'claim'}, key=lambda r: int(r[1:]))
        n = len(checks)
        words = 'zero one two three four five six seven eight nine ten'.split()
        wrong = (f'2. No external validation: {words[n - 2].capitalize()} of the {words[n]} checked claims — including '
                 f'revenue and customer count — returned no external evidence [{", ".join(checks[:n - 2])}].')
        fixed, changes = check_fidelity(self.ctx, wrong)
        self.assertTrue(fixed.startswith('2. No external validation: '))
        self.assertRegex(fixed, r'were checked against public sources: no external evidence was found, so no conclusion '
                                r'could be drawn\.$')
        self.assertEqual(sorted(cited(fixed), key=lambda r: int(r[1:])), checks)
        self.assertNotIn(words[n - 2], fixed.lower().split(':', 1)[1][:20])
        self.assertIn('tally', [c[0] for c in changes])
        # Control: the right count stands.
        right = f'{words[n].capitalize()} of the {words[n]} checked claims returned no external evidence [{", ".join(checks)}].'
        self.assertEqual(check_fidelity(self.ctx, right), (right, []))

    def test_cash_date_and_burn_period_are_not_said_to_differ(self):
        cash, burn = self.s('Cash on hand'), self.s('Average monthly burn')
        text = (f'3. Cash runway uncertainty: The company states cash on hand of $1.8 million as of June 30, 2026 '
                f'[{cash}] and average monthly burn of $210,000 in H1 2026 [{burn}]. These figures are deck-reported, '
                'their as-of dates differ, and no updated cash position is stated, making current runway indeterminate.')
        fixed, changes = check_fidelity(self.ctx, text)
        self.assertEqual(fixed, text.replace(' their as-of dates differ,', ''))
        self.assertIn('as of June 30, 2026', fixed)
        self.assertIn('in H1 2026', fixed)
        self.assertEqual([c[0] for c in changes], ['date_relation'])
        # Control: a March 31 cash balance and an H1 burn do end on different dates.
        ctx = context(self.apart)
        cash, burn = self.s('Cash on hand', ctx), self.s('Average monthly burn', ctx)
        apart = (f'The company states cash on hand as of March 31, 2026 [{cash}] and burn in H1 2026 [{burn}]. Their '
                 'as-of dates differ.')
        self.assertEqual(check_fidelity(ctx, apart), (apart, []))

    def test_the_finished_memo_carries_the_fixes_and_flag_off_does_not(self):
        staff, employees = self.s('26 employees'), self.c('26 employees')
        team = (f'The company states there are 26 employees in total [{staff}], though no as-of date was stated for '
                f'this figure [{employees}].')
        memos = {}
        for flag in (True, False):
            IntelligenceMemo.objects.filter(document=self.doc).delete()
            with override_settings(ZELDA_IC_MEMO_EVIDENCE_RENDERER=flag), \
                    mock.patch.object(tasks.intelligence_pipeline, '_call_claude_for_memo',
                                      return_value=dict(STUB, team_assessment=team)), \
                    mock.patch.object(tasks.notify_document_processed, 'delay'):
                self.assertEqual(tasks.generate_intelligence_memo(self.doc.id)['status'], 'success')
            memos[flag] = IntelligenceMemo.objects.get(document=self.doc).team_assessment
        self.assertIn(f'Employee count of 26 [{employees}] was checked against public sources', memos[True])
        self.assertNotIn(f'this figure [{employees}]', memos[True])
        self.assertIn(f'this figure [{employees}]', memos[False])


# ---------------------------------------------------------------------------------------------------------------
# P10 fresh round, exact excerpts: Pallet Risk 1 (concentration without a record) and Risk 3 (one status for figures
# with different statuses); Harborline Risk 3 (a shared outcome after the citations) and Team (the employee-count
# outcome read as a completion claim).

PALLET_P11 = (
    (1, 'Pallet Ledger - Seed', ['Computer-vision pick verification for 3PL warehouses']),
    (2, 'Traction', ['Annual recurring revenue (ARR): $840,000 as of September 30, 2026',
                     '11 paying customers across 23 warehouse sites', 'January–September 2026 revenue: $560,000',
                     '2025 revenue: $310,000']),
    (3, 'Financials', ['2025 net loss: $1.2 million', 'Gross margin: 71% for January–September 2026']),
    (4, 'Competition', ['Incumbent warehouse management system vendors with add-on modules']),
)
HARBOR_P11 = HARBOR_FULL[:3] + (
    (4, 'Traction', ['212 dental practices on paid plans', 'Monthly recurring revenue (MRR): $95,000 as of August 31, '
                                                          '2026', 'Fiscal 2025 revenue: $890,000']),) + HARBOR_FULL[4:] + (
    (9, 'Funding', ['$1.5 million seed from DentalTech Angels, closed 2024']),)


class GoverningClauseTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.pallet = make_deck('gc_pallet', pages=PALLET_P11, company='Pallet Ledger, Inc.')
        cls.spread = make_deck('gc_spread', pages=PALLET_P11, company='Pallet Ledger, Inc.')
        add_record(cls.spread, 2, 'Largest customer: 30% of ARR', 'Traction')
        cls.harbor = make_deck('gc_harbor', pages=HARBOR_P11, company='Harborline Dental, Inc.')
        cls.p, cls.h = context(cls.pallet), context(cls.harbor)

    # ---- Pallet ----------------------------------------------------------------------------------------------
    def test_pallet_concentration_claim_is_omitted_and_the_count_kept(self):
        s6 = ref_stating(self.p, '11 paying customers')
        risk = (f'1. Revenue concentration: The company states 11 paying customers across 23 warehouse sites [{s6}], '
                'meaning the customer base is small and concentrated. The statements extracted from the deck do not '
                'include how many sites are held by the largest customer, so the exposure to any single customer\'s '
                'churn is unclear.')
        fixed, changes = check_fidelity(self.p, risk)
        self.assertEqual(fixed, risk.replace(', meaning the customer base is small and concentrated', ''))
        self.assertEqual([c[0] for c in changes], ['concentration'])
        # The claim as the sentence's main clause: what the cited record states instead.
        fixed, _ = check_fidelity(self.p, f'The customer base is highly concentrated [{s6}].')
        self.assertEqual(fixed, f'The company states “11 paying customers across 23 warehouse sites” [{s6}].')
        # Controls: a claim held open, and a deck that records how revenue is spread.
        held = f'It is unclear whether the customer base is concentrated [{s6}].'
        self.assertEqual(check_fidelity(self.p, held), (held, []))
        spread = context(self.spread)
        claim = (f'The company states 11 paying customers [{ref_stating(spread, "11 paying")}], and the largest holds 30% '
                 f'of ARR [{ref_stating(spread, "Largest customer")}], meaning revenue is concentrated.')
        self.assertEqual(check_fidelity(spread, claim)[0], claim)

    def pallet_risks(self):
        s = {k: ref_stating(self.p, v) for k, v in dict(s6='11 paying', s4='January–September 2026 revenue',
                                                         s3='2025 revenue: $310', s2='Annual recurring',
                                                         s14='net loss', s13='Gross margin', s9='Incumbent').items()}
        risks = (f'1. Revenue concentration: The company states 11 paying customers across 23 warehouse sites '
                 f'[{s["s6"]}]. 2. Competitive risk from incumbents: The company identifies incumbent warehouse '
                 f'management system vendors offering add-on modules as a competitive risk [{s["s9"]}]. 3. Unaudited '
                 f'financials: Revenue figures for January–September 2026 ($560,000) [{s["s4"]}], full-year 2025 '
                 f'($310,000) [{s["s3"]}], ARR as of September 30, 2026 ($840,000) [{s["s2"]}], and the 2025 net loss '
                 f'of $1.2 million [{s["s14"]}] are all deck-reported with no external confirmation. The gross margin '
                 f'of 71% for January–September 2026 [{s["s13"]}] is similarly deck-reported. None of these figures '
                 'could be checked against an independent source.')
        return s, risks

    def test_pallet_each_figure_status_comes_from_its_own_record(self):
        s, risks = self.pallet_risks()
        fixed, changes = check_fidelity(self.p, risks)
        self.assertNotIn('None of these figures', fixed)
        self.assertEqual([c[0] for c in changes], ['figure_status'])
        self.assertEqual(changes[0][1], ', '.join([s['s4'], s['s3'], s['s2'], s['s14'], s['s13']]))   # item 3 only
        tail = fixed.split('is similarly deck-reported. ', 1)[1]
        checked, unchecked = tail.split('. ', 1)
        # Checked with no external evidence, and not checked, are stated apart, each from the figure's own record.
        self.assertRegex(checked, r'were checked against public sources: no external evidence was found, so no '
                                  r'conclusion could be drawn$')
        for figure in ('$560,000', '$310,000', '$840,000'):
            self.assertIn(figure, checked)
        self.assertEqual(unchecked, 'Net loss of $1.2 million and gross margin of 71%: not checked against public '
                                    'sources.')
        self.assertNotIn('11', tail)                 # item 1's customer count is not one of "these figures"
        # Control: figures that were all left unchecked, said to be unchecked.
        both = (f'The 2025 net loss of $1.2 million [{s["s14"]}] and the gross margin of 71% [{s["s13"]}] are '
                'deck-reported. None of these figures could be checked against an independent source.')
        self.assertEqual(check_fidelity(self.p, both), (both, []))

    # ---- Harborline ------------------------------------------------------------------------------------------
    def harbor_refs(self):
        return {k: claim_stating(self.h, v) for k, v in dict(customers='212 dental', mrr='Monthly recurring',
                                                             revenue='Fiscal 2025', employees='26 employees',
                                                             market='software market', funding='DentalTech').items()}

    def test_harborline_shared_outcome_after_the_citations_is_kept(self):
        c = self.harbor_refs()
        risk = (f'3. Customer and revenue figures unverifiable: The claims of 212 dental practices on paid plans '
                f'[{c["customers"]}], $95,000 MRR as of August 31, 2026 [{c["mrr"]}], and fiscal 2025 revenue of '
                f'$890,000 [{c["revenue"]}] were each checked but nothing could be concluded due to no external '
                'evidence.')
        self.assertEqual(check_fidelity(self.h, risk), (risk, []))
        funding = (f'4. Prior funding unverifiable: The claim of a $1.5 million seed round from DentalTech Angels, '
                   f'described as closed in 2024, was checked but nothing could be concluded due to no external '
                   f'evidence [{c["funding"]}].')
        self.assertEqual(check_fidelity(self.h, funding), (funding, []))

    def test_an_outcome_in_a_neighbouring_clause_is_not_borrowed(self):
        c = self.harbor_refs()
        revenue_s = ref_stating(self.h, 'Fiscal 2025')
        text = (f'The company states fiscal 2025 revenue of $890,000 [{revenue_s}, {c["revenue"]}], and the market size '
                f'was checked but no external evidence was found [{c["market"]}].')
        fixed, changes = check_fidelity(self.h, text)
        self.assertTrue(fixed.startswith(f'The company states fiscal 2025 revenue of $890,000 [{revenue_s}], and the '
                                         f'market size was checked but no external evidence was found '
                                         f'[{c["market"]}]. Revenue of $890,000 [{c["revenue"]}] was checked'), fixed)
        self.assertEqual([(x[0], x[1]) for x in changes], [('check_citation', c['revenue'])])
        # Nor an outcome stated in an earlier clause of the sentence.
        earlier = (f'The market size was checked and no external evidence was found, and the company states 26 employees '
                   f'[{c["employees"]}].')
        self.assertIn(('check_citation', c['employees']), [(x[0], x[1]) for x in check_fidelity(self.h, earlier)[1]])
        # Nor across a semicolon, and a verb between two cited items ends the list.
        semi = (f'MRR was checked and no external evidence was found [{c["mrr"]}]; the deck states 212 dental practices '
                f'[{c["customers"]}].')
        self.assertIn(('check_citation', c['customers']), [(x[0], x[1]) for x in check_fidelity(self.h, semi)[1]])
        listed = (f'The deck states 212 dental practices [{c["customers"]}], MRR was $95,000 [{c["mrr"]}] and both '
                  'were checked with no external evidence found.')
        self.assertIn(('check_citation', c['customers']), [(x[0], x[1]) for x in check_fidelity(self.h, listed)[1]])

    def test_a_result_the_record_does_not_hold_is_replaced(self):
        c = self.harbor_refs()
        text = f'The customer count of 212 was checked and confirmed by a public source [{c["customers"]}].'
        fixed, changes = check_fidelity(self.h, text)
        self.assertEqual(fixed, f'Customer count of 212 [{c["customers"]}] was checked against public sources: no '
                                'external evidence was found, so no conclusion could be drawn.')
        self.assertEqual([x[0] for x in changes], ['check_result'])
        alone = f'The customer count of 212, confirmed by a public source, was checked [{c["customers"]}].'
        self.assertEqual([x[0] for x in check_fidelity(self.h, alone)[1]], ['check_result'])

    def test_employee_count_outcome_is_preserved_and_completion_still_guarded(self):
        from .evidence_memo.structured import _asserted_statuses
        s4, c3 = ref_stating(self.h, '26 employees'), self.harbor_refs()['employees']
        team = (f'The deck states 26 employees [{s4}], though that figure was checked and nothing could be concluded '
                f'due to no external evidence [{c3}].')
        IntelligenceMemo.objects.filter(document=self.harbor).delete()
        with override_settings(ZELDA_IC_MEMO_EVIDENCE_RENDERER=True), \
                mock.patch.object(tasks.intelligence_pipeline, '_call_claude_for_memo',
                                  return_value=dict(STUB, team_assessment=team)), \
                mock.patch.object(tasks.notify_document_processed, 'delay'):
            self.assertEqual(tasks.generate_intelligence_memo(self.harbor.id)['status'], 'success')
        self.assertIn(team, IntelligenceMemo.objects.get(document=self.harbor).team_assessment)
        self.assertEqual(_asserted_statuses('that figure was checked and nothing could be concluded due to no '
                                            'external evidence'), [])
        self.assertEqual(_asserted_statuses('no conclusion could be drawn because no external evidence was found'), [])
        # Controls: a completion or a cause the company would have to state is still read as asserted.
        self.assertEqual(_asserted_statuses('The pilots concluded in June'), ['completion'])
        self.assertEqual(_asserted_statuses('Revenue grew due to new district contracts'), ['cause'])
        claimed = f'The deck states 26 employees [{s4}], and the hiring plan was completed [{s4}].'
        self.assertNotEqual(check_statuses(self.h, claimed)[0], claimed)


BRINDLE_P12 = with_line(BRINDLE, 4, 'We employ 31 people full time.')


class CheckScopeTests(TestCase):
    """P12: exact excerpts from the P11 fresh round (Pallet fab2dc77, Harborline dec8a603, Brindle 9bc9b204)."""

    @classmethod
    def setUpTestData(cls):
        cls.pallet = make_deck('cs_pallet', pages=PALLET_P11, company='Pallet Ledger, Inc.')
        cls.harbor = make_deck('cs_harbor', pages=HARBOR_P11, company='Harborline Dental, Inc.')
        cls.brindle = make_deck('cs_brindle', pages=BRINDLE_P12, company='Brindle Bay Tutoring, Inc.')
        cls.p, cls.h, cls.b = context(cls.pallet), context(cls.harbor), context(cls.brindle)

    def outcome(self, text, ref):
        # The recorded outcome sentence of check `ref`, as the memo renders it.
        return re.search(r'[A-Z][^.]*\[' + ref + r'\][^.]*\.', text).group(0)

    # ---- Pallet: "which was checked" after a record of customers and sites -------------------------------------
    def test_pallet_which_clause_names_the_checked_figure(self):
        s6, c2 = ref_stating(self.p, '11 paying'), claim_stating(self.p, '11 paying')
        risk = (f'2. Customer concentration risk: The company states 11 paying customers across 23 warehouse sites '
                f'[{s6}], which was checked but could not be confirmed [{c2}].')
        fixed, changes = check_fidelity(self.p, risk)
        self.assertEqual(fixed, risk.replace(f'[{s6}], which was', f'[{s6}]; the customer count of 11 was'))
        self.assertEqual([x[0] for x in changes], ['check_scope'])
        # Controls: a record of one figure keeps "which"; a result the record does not hold is still replaced.
        s4, c3 = ref_stating(self.h, '26 employees'), claim_stating(self.h, '26 employees')
        one = f'The deck states 26 employees [{s4}], which was checked but could not be confirmed [{c3}].'
        self.assertEqual(check_fidelity(self.h, one), (one, []))
        s_mrr, c_mrr = ref_stating(self.h, 'Monthly recurring'), claim_stating(self.h, 'Monthly recurring')
        dated = (f'The company states MRR of $95,000 as of August 31, 2026 [{s_mrr}], which was checked but could not be '
                 f'confirmed [{c_mrr}].')        # a date is not a second figure
        self.assertEqual(check_fidelity(self.h, dated), (dated, []))
        wrong = (f'The company states 11 paying customers across 23 warehouse sites [{s6}], which was confirmed by a '
                 f'public source [{c2}].')
        self.assertEqual([x[0] for x in check_fidelity(self.p, wrong)[1]], ['check_result'])

    # ---- Harborline: the missing date is the record's, the outcome is the check's ------------------------------
    def test_harborline_missing_date_cites_the_record_and_the_check_keeps_its_outcome(self):
        s1, c6 = ref_stating(self.h, 'software market'), claim_stating(self.h, 'software market')
        market = (f'The company states the U.S. dental revenue-cycle software market is $3.2 billion, described as a '
                  f'company estimate, with no date stated for the figure [{s1}, {c6}]. No independent source was found '
                  f'to establish this figure; the claim was checked but no external evidence could be located [{c6}].')
        fixed, changes = check_fidelity(self.h, market)
        self.assertEqual(fixed, market.replace(f'[{s1}, {c6}]', f'[{s1}]'))
        self.assertEqual([(x[0], x[1]) for x in changes], [('check_citation', c6)])
        # Control: a claim about the checks themselves still keeps every check it cites.
        c = {k: claim_stating(self.h, v) for k, v in dict(cu='212 dental', mrr='Monthly recurring',
                                                          rev='Fiscal 2025').items()}
        every = (f'Each of the three figures was checked but no external evidence was found [{c["cu"]}, {c["mrr"]}, '
                 f'{c["rev"]}].')
        self.assertEqual(check_fidelity(self.h, every), (every, []))

    # ---- Brindle: an uncited employee-count result, and a rewritten Risk sentence ------------------------------
    def test_brindle_employee_result_is_cited_to_its_check(self):
        s3, c1 = ref_stating(self.b, '31 people'), claim_stating(self.b, '31 people')
        team = (f'The company states it employs 31 people full time [{s3}]; this figure was checked but no external '
                'evidence was found to corroborate or contradict it, so no conclusion can be drawn.')
        fixed, changes = check_fidelity(self.b, team)
        self.assertEqual(fixed, team[:-1] + f' [{c1}].')
        self.assertEqual([(x[0], x[1]) for x in changes], [('check_attached', c1)])
        # Controls: no check result, and a result for another figure, are left alone.
        for text in (f'The company states it employs 31 people full time [{s3}]; no date is given.',
                     f'The company states it employs 31 people full time [{s3}]; this figure has no independent '
                     'source in the deck.',
                     f'The company states it employs 31 people full time [{s3}]; revenue was checked but no external '
                     'evidence was found.'):
            self.assertEqual(check_fidelity(self.b, text), (text, []))
        # A result the record does not hold: the recorded outcome instead.
        wrong = (f'The company states it employs 31 people full time [{s3}]; this figure was checked and confirmed by '
                 'a public registry.')
        fixed, changes = check_fidelity(self.b, wrong)
        self.assertTrue(fixed.startswith(f'The company states it employs 31 people full time [{s3}]. '), fixed)
        self.assertIn(f'[{c1}] was checked against public sources: no external evidence was found', fixed)
        self.assertNotIn('confirmed by a public registry', fixed)
        self.assertEqual([x[0] for x in changes], ['check_result'])

    def test_brindle_status_rewrite_keeps_the_check_outcome(self):
        s6, s9 = ref_stating(self.b, '18% commission'), ref_stating(self.b, 'Gross bookings')
        c3 = claim_stating(self.b, 'Net revenue')
        risk = (f'The implied relationship between gross bookings and net revenue—given the stated 18% commission rate '
                f'[{s6}, {s9}]—is not reconciled in the deck, and no independent evidence was available to verify '
                f'either the bookings or the net revenue figure [{c3}].')
        fixed, changes = check_statuses(self.b, risk)
        self.assertEqual([x[0] for x in changes], ['status'])
        self.assertTrue(fixed.startswith('The company states “We take an 18% commission'), fixed)
        self.assertIn(f'[{c3}] was checked against public sources: no external evidence was found', fixed)
        # Control: an outcome the section already states is not repeated.
        stated = risk + ' ' + self.outcome(fixed, c3)
        self.assertEqual(check_statuses(self.b, stated)[0].count(f'[{c3}]'), 1)


class SharedPredicateAndUncheckedTests(TestCase):
    """P14: exact excerpts from the P13 fresh round on ddbb69f (Pallet f5214d11, Harborline d6d16530, Brindle
    5ea417d0), with controls."""

    @classmethod
    def setUpTestData(cls):
        cls.pallet = make_deck('sp_pallet', pages=PALLET_P11, company='Pallet Ledger, Inc.')
        add_record(cls.pallet, 4, 'Patent pending', 'Product')
        add_record(cls.pallet, 4, 'Installation requires no new hardware and takes under two weeks', 'Product')
        cls.spread = make_deck('sp_spread', pages=PALLET_P11, company='Pallet Ledger, Inc.')
        add_record(cls.spread, 2, 'Largest customer: 30% of ARR', 'Traction')
        cls.harbor = make_deck('sp_harbor', pages=HARBOR_P11, company='Harborline Dental, Inc.')
        cls.brindle = make_deck('sp_brindle', pages=BRINDLE_P12, company='Brindle Bay Tutoring, Inc.')
        cls.p, cls.h, cls.b = context(cls.pallet), context(cls.harbor), context(cls.brindle)
        cls.sp = context(cls.spread)

    def kinds(self, changes):
        return [(x[0], x[1]) for x in changes]

    # ---- Brindle Risk 5: two items, one shared outcome ----------------------------------------------------------
    def test_brindle_coordinated_items_keep_both_checks(self):
        s3, c1 = ref_stating(self.b, '31 people'), claim_stating(self.b, '31 people')
        s1, c3 = ref_stating(self.b, 'Net revenue'), claim_stating(self.b, 'Net revenue')
        risk = (f'Similarly, the full-time headcount of 31 [{c1}, {s3}] and the quarterly net revenue of $410,000 '
                f'[{c3}, {s1}] were each checked but could not be concluded from external evidence, leaving all three key '
                'operating metrics unverified.')
        self.assertEqual(check_fidelity(self.b, risk), (risk, []))
        # Controls: a verb between the items ends the list, and so does a semicolon; the first check then has no result.
        for text in (f'The headcount of 31 [{c1}, {s3}] is stated and the quarterly net revenue of $410,000 [{c3}, {s1}] '
                     'was checked but could not be concluded from external evidence.',
                     f'The headcount of 31 [{c1}, {s3}]; the quarterly net revenue of $410,000 [{c3}, {s1}] was checked '
                     'but could not be concluded from external evidence.'):
            fixed, changes = check_fidelity(self.b, text)
            self.assertEqual(self.kinds(changes), [('check_citation', c1)], text)
            self.assertIn(f'[{c3}, {s1}]', fixed)

    def test_plural_which_keeps_every_check_and_singular_which_only_the_last(self):
        s3, c1 = ref_stating(self.b, '31 people'), claim_stating(self.b, '31 people')
        s1, c3 = ref_stating(self.b, 'Net revenue'), claim_stating(self.b, 'Net revenue')
        plural = (f'The full-time headcount of 31 [{s3}] and the quarterly net revenue of $410,000 [{s1}], which were each '
                  f'checked, returned no external evidence [{c1}, {c3}].')
        self.assertEqual(check_fidelity(self.b, plural), (plural, []))
        singular = plural.replace('which were each checked', 'which was checked')
        self.assertEqual(self.kinds(check_fidelity(self.b, singular)[1]), [('check_citation', c1)])
        # A record of several figures in the list: "which" becomes the checked figures, the verb stays plural.
        s2, c6 = ref_stating(self.p, 'Annual recurring'), claim_stating(self.p, 'Annual recurring')
        s6, c2 = ref_stating(self.p, '11 paying'), claim_stating(self.p, '11 paying')
        both = (f'The company states ARR of $840,000 [{s2}] and 11 paying customers across 23 warehouse sites [{s6}], which '
                f'were checked but could not be confirmed [{c6}, {c2}].')
        fixed, changes = check_fidelity(self.p, both)
        self.assertEqual([x[0] for x in changes], ['check_scope'])
        self.assertIn(f'[{s6}]; the revenue figure of $840,000 and the customer count of 11 were checked but could not '
                      f'be confirmed [{c6}, {c2}].', fixed)

    # ---- Pallet Risk 3: the predicate closes the list, and each outcome is stated once -------------------------
    def test_pallet_revenue_checks_kept_and_each_outcome_stated_once(self):
        s4, c4 = ref_stating(self.p, '$560,000'), claim_stating(self.p, '$560,000')
        s3, c5 = ref_stating(self.p, '$310,000'), claim_stating(self.p, '$310,000')
        c6 = claim_stating(self.p, 'Annual recurring')
        s14, s13 = ref_stating(self.p, 'net loss'), ref_stating(self.p, 'Gross margin')
        kept = (f'3. Financial figures rest solely on deck-reported data: The revenue figures for January–September 2026 '
                f'($560,000) [{s4}] and full-year 2025 ($310,000) [{s3}] were checked but nothing could be concluded from '
                f'external evidence [{c4}, {c5}]. ARR as of September 30, 2026 ($840,000) was likewise checked but nothing '
                f'could be concluded [{c6}]. The 2025 net loss of $1.2 million [{s14}] and the gross margin of 71% for '
                f'January–September 2026 [{s13}] are deck-reported figures that were not checked against another source.')
        risk = kept + ' None of these figures could be confirmed from an independent source.'
        fixed, changes = check_fidelity(self.p, risk)
        self.assertEqual(fixed, kept + ' Net loss of $1.2 million and gross margin of 71%: not checked against public '
                                       'sources.')
        self.assertEqual([x[0] for x in changes], ['figure_status'])
        for ref in (c4, c5, c6):
            self.assertEqual(len(re.findall(rf'\b{ref}\b', fixed)), 1, ref)
        # Without the check refs in the first sentence, each figure's check is attached in place (P18 Pallet
        # cb9ed1d4), and each outcome is still stated once.
        bare = risk.replace(f' [{c4}, {c5}]', '')
        rendered = check_fidelity(self.p, bare)[0]
        self.assertIn(f'[{s3}] were checked but nothing could be concluded from external evidence [{c4}, {c5}].',
                      rendered)
        for ref in (c4, c5, c6):
            self.assertEqual(len(re.findall(rf'\b{ref}\b', rendered)), 1, ref)
        # A wrong collective status whose checked figures are all stated with their checks: removed, nothing repeated.
        stated = (f'The revenue figures ($560,000) [{s4}] and ($310,000) [{s3}] were checked but nothing could be '
                  f'concluded from external evidence [{c4}, {c5}].')
        fixed, changes = check_fidelity(self.p, stated + ' None of these figures were checked.')
        self.assertEqual((fixed, [x[0] for x in changes]), (stated, ['figure_status']))
        # Control: the predicate's outcome is not borrowed across a semicolon.
        semi = (f'The revenue figures ($560,000) [{s4}] and ($310,000) [{s3}] are stated; the market was checked but '
                f'nothing could be concluded [{c4}, {c5}].')
        self.assertEqual(sorted(x[1] for x in check_fidelity(self.p, semi)[1]), [', '.join(sorted([c4, c5]))])

    # ---- Pallet Risk 5 and Problem/Solution: claims no check covers ---------------------------------------------
    def test_pallet_unchecked_claims_keep_their_facts_without_an_outcome(self):
        s25, s24 = ref_stating(self.p, 'Patent pending'), ref_stating(self.p, 'Installation requires')
        facts = (f'5. Patent status and product claims unverified: The company states a patent is pending [{s25}] and '
                 f'that installation requires no new hardware and takes under two weeks [{s24}].')
        risk = facts + (' Neither the IP position nor the installation claim could be confirmed from external evidence, '
                        'and both carry lower stated confidence in the deck.')
        fixed, changes = check_fidelity(self.p, risk)
        self.assertEqual(fixed, facts)
        self.assertEqual([x[0] for x in changes], ['unchecked_outcome'])
        # A later clause only: the clause goes, the sentence stays.
        tail = facts + ' Both are stated on slide 4, and neither could be confirmed from external evidence.'
        self.assertEqual(check_fidelity(self.p, tail)[0], facts + ' Both are stated on slide 4.')
        # Controls: a status or an absence stays true of unchecked claims; after a checked record the sentence stays.
        for text in (facts + ' Neither claim was checked against public sources.',
                     facts + ' Neither claim carries independent corroboration.'):
            self.assertEqual(check_fidelity(self.p, text), (text, []))
        s6 = ref_stating(self.p, '11 paying')
        checked = f'The company states 11 paying customers [{s6}]. This could not be confirmed from external evidence.'
        self.assertNotIn('unchecked_outcome', [x[0] for x in check_fidelity(self.p, checked)[1]])

    def test_pallet_unrelated_check_is_not_stated_in_the_product_paragraph(self):
        s25, s24 = ref_stating(self.p, 'Patent pending'), ref_stating(self.p, 'Installation requires')
        c2, s6 = claim_stating(self.p, '11 paying'), ref_stating(self.p, '11 paying')
        product = (f'The company states the product requires no new hardware and installs on a site in under two weeks '
                   f'[{s24}], and that a patent is pending [{s25}].')
        text = product + (' These product characteristics were checked but nothing could be concluded from external '
                          f'evidence [{c2}].')
        fixed, changes = check_fidelity(self.p, text)
        self.assertEqual(fixed, product)
        self.assertEqual(self.kinds(changes), [('check_unrelated', c2)])
        # Control: after the claim's own record, the recorded outcome takes the sentence's place.
        own = f'The company states 11 paying customers across 23 warehouse sites [{s6}]. No independent count was found [{c2}].'
        fixed, changes = check_fidelity(self.p, own)
        self.assertEqual(self.kinds(changes), [('check_outcome', c2)])
        self.assertIn(f'Customer count of 11 [{c2}] was checked against public sources', fixed)

    def test_pallet_customer_loss_is_a_diligence_question(self):
        from .evidence_memo.fidelity import CUSTOMER_LOSS_QUESTION
        s6 = ref_stating(self.p, '11 paying')
        first = (f'1. Revenue concentration across a small customer base: The company states 11 paying customers across 23 '
                 f'warehouse sites [{s6}], with no source date stated.')
        last = ('How revenue and ARR are distributed across those 11 customers is not found in the statements extracted '
                'from the deck.')
        risk = (first + ' An average of roughly 2 sites per customer means that the loss of even one or two customers '
                'could materially affect the revenue figures the company reports. ' + last)
        fixed, changes = check_fidelity(self.p, risk)
        self.assertEqual(fixed, f'{first} {CUSTOMER_LOSS_QUESTION}. {last}')
        self.assertEqual([x[0] for x in changes], ['customer_loss'])
        # A record of the largest customer's share does not speak to losing one or two unspecified customers: still
        # asked (P19). A question already held open stays.
        s6b = ref_stating(self.sp, '11 paying')
        spread = risk.replace(f'[{s6}]', f'[{s6b}]')
        self.assertEqual(check_fidelity(self.sp, spread)[0], f'{first.replace(s6, s6b)} {CUSTOMER_LOSS_QUESTION}. {last}')
        held = first + ' Whether the loss of one customer would affect revenue is not stated in the deck.'
        self.assertEqual(check_fidelity(self.p, held), (held, []))

    # ---- Harborline Market: the [C6] outcome once ---------------------------------------------------------------
    def test_harborline_market_outcome_is_stated_once(self):
        s1, c6 = ref_stating(self.h, 'software market'), claim_stating(self.h, 'software market')
        market = (f'The company states the U.S. dental revenue-cycle software market is $3.2 billion, described as a '
                  f'company estimate [{s1}, {c6}]. No source other than the company\'s own estimate was found for this '
                  f'figure; the claim was checked but no external evidence could be located, so it could not be '
                  f'confirmed or contradicted [{c6}].')
        fixed, changes = check_fidelity(self.h, market)
        self.assertEqual(fixed, market.replace(f'[{s1}, {c6}]', f'[{s1}]'))
        self.assertEqual(self.kinds(changes), [('check_citation', c6)])
        # Control: two sentences that each need the recorded outcome get it once.
        twice = (f'The company states the market is $3.2 billion [{s1}]. No independent sizing was found [{c6}]. No '
                 f'external sizing was located either [{c6}].')
        fixed, changes = check_fidelity(self.h, twice)
        self.assertEqual(fixed.count('Market size of $3.2 billion'), 1, fixed)
        self.assertEqual([x[0] for x in changes], ['check_outcome', 'check_repeated'])


class SourceGapTests(TestCase):
    """P14: the runtime gap check (QA flag) reads a missing source or methodology as a missing source, not a missing
    figure (P13 Pallet f5214d11, market_analysis), and still catches a disclosure gap the deck does not have."""

    def items(self):
        from types import SimpleNamespace
        return [SimpleNamespace(ref='S12', kind='statement', category='Market',
                                statement='Serviceable market: roughly 6,500 mid-size 3PL sites in the U.S.')]

    def test_missing_source_is_not_a_missing_figure(self):
        from .memo_synthesis import _false_gaps
        for text in ('No source or methodology connecting the serviceable market estimate to the stated pricing or the '
                     'stated targets was found in the statements extracted from the deck.',
                     'No source or methodology connecting the serviceable market estimate, the stated pricing, or the '
                     'stated targets was found in the statements extracted from the deck.',
                     'The source of the serviceable market figure is not stated.',
                     'The serviceable market figure’s source is not given.'):
            self.assertEqual(_false_gaps(text, self.items(), source_gaps=True), [], text)
        # Flag off: unchanged, the first sentence is still read as a gap.
        self.assertEqual(_false_gaps('No source or methodology connecting the serviceable market estimate to the stated '
                                     'pricing was found.', self.items()), [('serviceable market', 'S12')])

    def test_a_false_disclosure_gap_is_still_caught(self):
        from .memo_synthesis import _false_gaps
        for text in ('No serviceable market figure is stated in the deck.',
                     'The serviceable market is not disclosed.',
                     'No source is given for the 6,500 sites, and no serviceable market is given.'):
            self.assertEqual(_false_gaps(text, self.items(), source_gaps=True), [('serviceable market', 'S12')], text)


class CheckOutcomeIsNotADiscrepancyTests(TestCase):
    """P15: the exact Pallet Risk 2 from the fresh round on 27f68d8 (order c0414276), whose "no external evidence was
    found to confirm or contradict them" was read as a discrepancy between figures and removed; with controls."""

    @classmethod
    def setUpTestData(cls):
        cls.pallet = make_deck('cd_pallet', pages=PALLET_P11, company='Pallet Ledger, Inc.')
        cls.p = context(cls.pallet)

    def refs(self):
        p = self.p
        return {'s3': ref_stating(p, '2025 revenue'), 's4': ref_stating(p, 'January–September 2026 revenue'),
                's2': ref_stating(p, 'Annual recurring'), 's14': ref_stating(p, 'net loss'),
                's13': ref_stating(p, 'Gross margin'), 's6': ref_stating(p, '11 paying'),
                'c4': claim_stating(p, '$560,000'), 'c5': claim_stating(p, '$310,000'),
                'c6': claim_stating(p, 'Annual recurring')}

    def risk(self, tally=''):
        r = self.refs()
        return (f'1. Revenue concentration: The company states 11 paying customers across 23 warehouse sites [{r["s6"]}], '
                'meaning a small number of customers underpins all stated revenue.\n'
                f'2. No independently verified financials: All revenue figures{tally} — deck-reported 2025 revenue of '
                f'$310,000 [{r["s3"]}], January–September 2026 revenue of $560,000 [{r["s4"]}], and ARR of $840,000 as of '
                f'September 30, 2026 [{r["s2"]}] — were checked but no external evidence was found to confirm or '
                f'contradict them [{r["c4"]}, {r["c5"]}, {r["c6"]}]. The 2025 net loss of $1.2 million [{r["s14"]}] is '
                'similarly deck-reported and unchecked.')

    def test_check_outcome_is_kept_with_its_heading_and_no_question(self):
        from .memo_synthesis import reframe_unreconciled_comparisons
        sections = {'risk_assessment': self.risk(), 'questions_for_management': '- What is the current cash balance?'}
        self.assertEqual(reframe_unreconciled_comparisons(sections, self.p.items, True), sections)
        for pair in ('could neither confirm nor contradict them', 'found nothing to corroborate or contradict them',
                     'returned no evidence that would contradict or confirm them'):
            text = self.risk().replace('no external evidence was found to confirm or contradict them', pair)
            self.assertEqual(reframe_unreconciled_comparisons({'risk_assessment': text}, self.p.items, True),
                             {'risk_assessment': text}, pair)
        # Flag off: unchanged from 27f68d8 (the sentence is still read as a discrepancy).
        off = reframe_unreconciled_comparisons(dict(sections), self.p.items)
        self.assertNotIn('confirm or contradict', off['risk_assessment'])

    def test_an_actual_contradiction_between_deck_figures_is_still_reframed(self):
        from .memo_synthesis import reframe_unreconciled_comparisons
        r = self.refs()
        for claim in (f'ARR of $840,000 [{r["s2"]}] contradicts the January–September 2026 revenue of $560,000 '
                      f'[{r["s4"]}].',
                      f'ARR of $840,000 [{r["s2"]}] does not reconcile with the January–September 2026 revenue of '
                      f'$560,000 [{r["s4"]}], and no external evidence was found to confirm or contradict either.'):
            text = f'2. Revenue basis: {claim} The 2025 net loss of $1.2 million [{r["s14"]}] is deck-reported.'
            out = reframe_unreconciled_comparisons({'risk_assessment': text, 'questions_for_management': ''},
                                                   self.p.items, True)
            # The comparison leaves the item; what needs clarifying stays, as the records state it (P18).
            self.assertNotRegex(out['risk_assessment'], r'contradicts|does not reconcile', claim)
            self.assertIn(f'The deck does not state how these figures relate: “Annual recurring revenue (ARR): $840,000 '
                          f'as of September 30, 2026” [{r["s2"]}]; “January–September 2026 revenue: $560,000” '
                          f'[{r["s4"]}].', out['risk_assessment'])
            self.assertIn(f'The 2025 net loss of $1.2 million [{r["s14"]}]', out['risk_assessment'])
            self.assertIn('reconcile them', out['questions_for_management'])
            self.assertIn(f'[{r["s2"]}]', out['questions_for_management'])

    def test_dash_list_keeps_the_three_checks_and_states_the_outcome_once(self):
        r = self.refs()
        total = sum(1 for i in self.p.items if i.kind == 'claim')
        risk = self.risk(f' (3 of the {total} checked claims)')
        self.assertEqual(check_fidelity(self.p, risk), (risk, []))
        self.assertEqual(check_statuses(self.p, risk), (risk, []))
        self.assertEqual(risk.count('no external evidence'), 1)
        # Controls: a count the cited checks do not bear out is still replaced ...
        wrong = self.risk(f' (2 of the {total} checked claims)')
        self.assertEqual([x[0] for x in check_fidelity(self.p, wrong)[1]], ['tally'])
        # ... and so is one whose cited checks do not hold the result it states.
        confirmed = risk.replace('were checked but no external evidence was found to confirm or contradict them',
                                 'were checked and confirmed by public filings')
        self.assertIn('tally', [x[0] for x in check_fidelity(self.p, confirmed)[1]])
        # ... and a dash-set list of figures no cited check covers does not take the checks.
        other = (f'2. Unverified financials — the net loss of $1.2 million [{r["s14"]}] and the gross margin of 71% '
                 f'[{r["s13"]}] — were checked but no external evidence was found [{r["c4"]}, {r["c5"]}].')
        self.assertEqual([x[0] for x in check_fidelity(self.p, other)[1]], ['check_citation'])


class InlineListAndCustomerLossTests(TestCase):
    """P16: exact excerpts from the fresh round on 00d7458 (Pallet 957f4311, Harborline a4fe4959, Brindle 50ec7b62),
    with controls."""

    HARBOR_RISK = (
        '1. CTO identity undisclosed: The company states the Co-founder and CTO name is to be announced [S16], leaving a '
        'material leadership gap unaddressed at the time of this deck. 2. Burn rate relative to cash: The company states '
        'cash on hand of $1.8 million as of June 30, 2026 [S12] and an average monthly burn of $210,000 in H1 2026 [S13]. '
        'No cash balance dated after June 30, 2026 is stated, so the adequacy of cash relative to burn after that date '
        'cannot be assessed from the deck. 3. No risk statement found: No risk statement was extracted from the document, '
        'meaning the company has not disclosed known risks, competitive threats, regulatory exposure, or operational '
        'challenges in the material reviewed. 4. All key operating metrics unverifiable: The claims for customers [C2], '
        'MRR [C5], fiscal 2025 revenue [C4], employee count [C3], and seed funding [C1] were each checked but nothing '
        'could be concluded due to the absence of external evidence. Reviewers are relying entirely on deck-reported '
        'figures. 5. Customer concentration unknown: The company states 212 dental practices on paid plans [S5] but '
        'provides no information on concentration across those customers, leaving the revenue dependency profile '
        'unclear.')
    BRINDLE_RISK = (
        '1. Revenue-to-bookings gap: The company states gross bookings reached $2.4 million in Q3 2026 (July through '
        'September) and net revenue for the same quarter was $410,000 [S9]. The company states “We take an 18% '
        'commission on every booked session” [S6]. The relationship between the two figures warrants clarification. '
        '2. Absent financial controls data: The deck does not include the current cash balance or monthly burn [S13]. '
        'With a Series A raise of $5 million described as in progress [S5] and no dated cash balance or burn rate '
        'provided, there is no basis to assess the company\'s financial position or the urgency of the raise. '
        '3. Retention and cohort data omitted: The deck does not include tutor retention and student cohort data [S14]. '
        'The company states 1,340 tutors were active on the platform as of October 1, 2026 [S11] and states it has '
        'served 9,800 students since launch [S10], but without retention data neither supply nor demand quality can be '
        'assessed. 4. District contract concentration and scalability: The company states it signed its first two '
        'school-district contracts in 2026 [S12] and states a goal of 40 district contracts by June 2028 [S18]. No '
        'district names, contract values, or milestones connecting the current two contracts to the 40-contract target '
        'are disclosed, leaving the basis for that target unsubstantiated. 5. No risk statement was extracted from the '
        'document, meaning the company has not disclosed competitive or operational risks.')

    @classmethod
    def setUpTestData(cls):
        cls.pallet = make_deck('il_pallet', pages=PALLET_P11, company='Pallet Ledger, Inc.')
        cls.spread = make_deck('il_spread', pages=PALLET_P11, company='Pallet Ledger, Inc.')
        add_record(cls.spread, 2, 'Largest customer: 30% of ARR', 'Traction')
        cls.p, cls.sp = context(cls.pallet), context(cls.spread)

    @staticmethod
    def record(ref, statement, category='Traction'):
        from types import SimpleNamespace
        return SimpleNamespace(ref=ref, kind='statement', category=category, statement=statement, claim=None)

    @staticmethod
    def items_at_line_starts(text):
        return [int(m.group(1)) for m in re.finditer(r'^(\d+)\. ', text, re.M)]

    # ---- Pallet Risk 1: "could have a material impact" --------------------------------------------------------
    def test_customer_loss_impact_is_a_diligence_question_keeping_the_cited_figure(self):
        s6, s2 = ref_stating(self.p, '11 paying'), ref_stating(self.p, 'Annual recurring')
        first = (f'1. Revenue concentration across a small customer base: The company states 11 paying customers across 23 '
                 f'warehouse sites [{s6}], meaning an average of roughly 2 sites per customer.')
        claim = (f' The loss of one or two customers could have a material impact on the deck-reported $840,000 ARR as of '
                 f'September 30, 2026 [{s2}].')
        fixed, changes = check_fidelity(self.p, first + claim)
        self.assertEqual(fixed, f'{first} Whether the loss of one or two customers would materially affect the '
                                f'deck-reported $840,000 ARR as of September 30, 2026 [{s2}] is a question for diligence.')
        self.assertEqual([x[0] for x in changes], ['customer_loss'])
        # Without a cited figure named as affected, the plain question, citations kept.
        bare = f' Losing one customer could have a significant effect on revenue, so it would hurt the business [{s2}].'
        from .evidence_memo.fidelity import CUSTOMER_LOSS_QUESTION
        self.assertEqual(check_fidelity(self.p, first + bare)[0], f'{first} {CUSTOMER_LOSS_QUESTION} [{s2}].')
        # A deck recording the largest customer's share speaks to that customer, not to losing one or two unspecified
        # customers, which is still asked (P19); a question already held open stays.
        s6b, s2b = ref_stating(self.sp, '11 paying'), ref_stating(self.sp, 'Annual recurring')
        spread = (first + claim).replace(f'[{s6}]', f'[{s6b}]').replace(f'[{s2}]', f'[{s2b}]')
        fixed, changes = check_fidelity(self.sp, spread)
        self.assertIn('Whether the loss of one or two customers would materially affect', fixed)
        self.assertEqual([x[0] for x in changes], ['customer_loss'])
        held = first + f' Whether the loss of one or two customers could have a material impact on ARR [{s2}] is unclear.'
        self.assertEqual(check_fidelity(self.p, held), (held, []))

    # ---- Harborline and Brindle: inline numbered risk lists ---------------------------------------------------
    def test_harborline_compliance_note_stays_in_item_three(self):
        from .memo_synthesis import qualify_compliance_absence, split_inline_lists
        items = [self.record('S20', 'Use of funds: 15% compliance', 'Use of funds')]
        split = split_inline_lists(self.HARBOR_RISK)
        self.assertEqual(split.replace('\n', ' '), self.HARBOR_RISK)
        self.assertEqual(self.items_at_line_starts(split), [1, 2, 3, 4, 5])
        lines = qualify_compliance_absence(split, items).split('\n')
        self.assertTrue(lines[2].startswith('3. No risk statement found:'))
        self.assertTrue(lines[2].endswith('The only compliance reference in the deck is a 15% use-of-funds allocation '
                                          'to compliance [S20].'), lines[2])
        self.assertTrue(lines[3].startswith('4. All key operating metrics unverifiable: The claims for customers [C2]'))
        # The inline form is what put the note under item 4 (P16 Harborline a4fe4959).
        self.assertIn('4. The only compliance reference', qualify_compliance_absence(self.HARBOR_RISK, items))

    def test_brindle_keeps_items_one_to_five_with_incomplete_coverage(self):
        from .memo_synthesis import narrow_absences, split_inline_lists
        items = [self.record('S13', 'The deck does not include the current cash balance or monthly burn',
                             'Disclosure gaps'),
                 self.record('S14', 'Tutor retention and student cohort data are not included in the deck',
                             'Disclosure gaps'),
                 self.record('S9', 'Gross bookings reached $2.4 million in Q3 2026', 'Revenue')]
        narrowed = narrow_absences(split_inline_lists(self.BRINDLE_RISK), items, complete=False)
        self.assertEqual(self.items_at_line_starts(narrowed), [1, 2, 3, 4, 5])
        self.assertTrue(narrowed.split('\n')[2].startswith('3. Retention and cohort data omitted:'))
        self.assertTrue(narrowed.split('\n')[3].startswith('4. District contract concentration and scalability:'))
        # The inline form lost items 3 and 4 (P16 Brindle 50ec7b62).
        inline = narrow_absences(self.BRINDLE_RISK, items, complete=False)
        self.assertNotIn(' 3. Retention', inline)

    def test_split_leaves_multiline_lists_decimals_and_citations_alone(self):
        from .memo_synthesis import split_inline_lists
        multiline = ('1. Cash: $1.8 million as of June 30, 2026 [S12].\n2. Burn: $210,000 in H1 2026 [S13].\n'
                     '3. Margin: 64% [S10].')
        decimals = ('1. Survey: warehouses lose 2.1% of shipped value [S18] and the pre-seed was $1.5 million [S7]. '
                    'Revenue grew 2. The deck gives version 3.2 of the model [S9, C3].')
        out_of_order = '1. First risk [S1]. 3. Third risk [S2]. 2.5 million sites were counted.'
        unnumbered = 'Risk summary [S1]. 2. Second point [S2].'
        for text in (multiline, decimals, out_of_order, unnumbered, '', None):
            self.assertEqual(split_inline_lists(text), text, text)
        indented = '  1. A [S1, C2]. 2. B “quoted” [S3]. 3. C (Q3 2026). 4. D.'
        self.assertEqual(split_inline_lists(indented), '  1. A [S1, C2].\n  2. B “quoted” [S3].\n  3. C (Q3 2026).\n'
                                                       '  4. D.')
        mixed = '1. A [S1].\n2. B [S2]. 3. C [S3].'
        self.assertEqual(split_inline_lists(mixed), '1. A [S1].\n2. B [S2].\n3. C [S3].')
        for text in (self.HARBOR_RISK, self.BRINDLE_RISK, indented):
            once = split_inline_lists(text)
            self.assertEqual(split_inline_lists(once), once)


PALLET_P18 = (PALLET_P11[0], (2, PALLET_P11[1][1], PALLET_P11[1][2] + ['Net revenue retention: 118% (trailing 12 months)']),
              ) + PALLET_P11[2:] + ((5, 'Business Model', ['Annual subscription: $6,000 per warehouse site per year']),)
BRINDLE_P18 = BRINDLE + (
    (5, 'Why we exist', ['Families in our pilot districts told us they wait an average of 19 days for a vetted math '
                         'tutor.']),
    (6, 'Districts', ['We signed our first two school-district contracts in 2026.']),
)


def ensure_statement(doc, page, text, category):
    """The line as a record, adding it only where extraction did not keep it."""
    if not any(text.rstrip('.') in i.statement for i in context(doc).items if i.kind == 'statement'):
        add_record(doc, page, text, category)


def generate_reply(doc, flag, sections):
    """The full memo task, flag on or off, with the model's reply holding `sections` (stubbed: no model call)."""
    with override_settings(ZELDA_IC_MEMO_EVIDENCE_RENDERER=flag), \
            mock.patch.object(tasks.intelligence_pipeline, '_call_claude_for_memo',
                              return_value=dict(STUB, **sections)), \
            mock.patch.object(tasks.notify_document_processed, 'delay'):
        result = tasks.generate_intelligence_memo(doc.id)
    assert result.get('status') == 'success', result
    return IntelligenceMemo.objects.get(document=doc)


class FinalClauseTests(TestCase):
    """P18: the exact passages from the fresh round on 7a65506 (Pallet cb9ed1d4 Risk 1, 3 and 4 as they stood after
    fallbacks; Brindle eda64d1b Problem/Solution), through the whole memo task to the final stored clauses."""

    PALLET_RISK = (
        '1. Revenue concentration across a small customer base: The company states 11 paying customers across 23 '
        'warehouse sites [{s6}], meaning an average of roughly 2 sites per customer. The loss of one or two customers '
        'could represent a material portion of the deck-reported ARR of $840,000 as of September 30, 2026 [{s2}]. How '
        'revenue is distributed across the 11 customers is not stated.\n'
        '2. Unaudited financial figures: The revenue figures for January–September 2026 ($560,000) [{s4}] and '
        'full-year 2025 ($310,000) [{s3}] were checked but could not be confirmed from external evidence. The ARR of '
        '$840,000 as of September 30, 2026 [{s2}] was similarly checked but could not be confirmed. Separately, the '
        '2025 net loss of $1.2 million [{s14}] and the gross margin of 71% for January–September 2026 [{s13}] are '
        'deck-reported figures that were not checked against another source. No audited financials or independent '
        'confirmation is available for any of these figures.\n'
        '3. ARR and site count arithmetic: The company states net revenue retention of 118% on a trailing 12-month '
        'basis [{s17}], an annual subscription of $6,000 per warehouse site per year [{s10}], and 23 warehouse sites '
        '[{s6}]. At that subscription rate across 23 sites, the implied annual subscription revenue would be well below '
        'the deck-reported ARR of $840,000 as of September 30, 2026 [{s2}, {s10}]. It is not clear from the statements '
        'extracted from the deck how ARR is defined or whether additional revenue streams or a larger number of '
        'customer sites account for the difference. This requires clarification.')
    BRINDLE_PS = (
        'The company states it takes an 18% commission on every booked session [{s6}]. The customers are K-12 students '
        'and their families, as stated in the problem framing [{s15}]; the company also states it signed its first two '
        'school-district contracts in 2026, indicating school districts as an additional customer segment [{s12}].')

    @classmethod
    def setUpTestData(cls):
        cls.pallet = make_deck('fc_pallet', pages=PALLET_P18, company='Pallet Ledger, Inc.')
        ensure_statement(cls.pallet, 2, 'Net revenue retention: 118% (trailing 12 months)', 'Traction')
        cls.brindle = make_deck('fc_brindle', pages=BRINDLE_P18, company='Brindle Bay Tutoring, Inc.')
        ensure_statement(cls.brindle, 5, 'Families in our pilot districts told us they wait an average of 19 days for '
                                         'a vetted math tutor.', 'Problem')
        ensure_statement(cls.brindle, 6, 'We signed our first two school-district contracts in 2026.', 'Contracts')
        cls.spread = make_deck('fc_spread', pages=PALLET_P11, company='Pallet Ledger, Inc.')
        add_record(cls.spread, 2, 'Largest customer: 30% of ARR', 'Traction')

    @staticmethod
    def pallet_refs(ctx):
        r = {'s2': ref_stating(ctx, 'Annual recurring'), 's3': ref_stating(ctx, '2025 revenue'),
             's4': ref_stating(ctx, 'January–September 2026 revenue'), 's6': ref_stating(ctx, '11 paying'),
             's10': ref_stating(ctx, 'Annual subscription'), 's13': ref_stating(ctx, 'Gross margin'),
             's14': ref_stating(ctx, 'net loss'), 's17': ref_stating(ctx, 'Net revenue retention')}
        if ctx.evidence is not None:
            r.update(c4=claim_stating(ctx, '$560,000'), c5=claim_stating(ctx, '$310,000'),
                     c6=claim_stating(ctx, 'Annual recurring'))
        return r

    @staticmethod
    def brindle_refs(ctx):
        return {'s6': ref_stating(ctx, '18% commission'), 's15': ref_stating(ctx, 'Families in our pilot'),
                's12': ref_stating(ctx, 'school-district contracts')}

    @staticmethod
    def sentence_with(text, phrase):
        return next(s for s in re.split(r'(?<=[.!?])\s+(?=[A-Z])', text) if phrase in s)

    def assert_quotes_in_cited_records(self, ctx, text):
        items = {i.ref: i for i in ctx.items}
        for quote, group in re.findall(r'“([^”]{8,}?)”\s*\[([SC]\d+(?:,\s*[SC]\d+)*)\]', text):
            self.assertTrue(any(quote in items[g.strip()].statement for g in group.split(',')), (quote, group))

    # ---- Pallet, flag on ------------------------------------------------------------------------------------------
    def test_pallet_final_risk_clauses_and_citations(self):
        ctx = context(self.pallet)
        r = self.pallet_refs(ctx)
        memo = generate_reply(self.pallet, True, {'risk_assessment': self.PALLET_RISK.format(**r)})
        risk, questions = memo.risk_assessment, memo.questions_for_management
        self.assertEqual(re.findall(r'^(\d+)\. ', risk, re.M), ['1', '2', '3'])
        # Risk 1: losing arbitrary accounts is asked, the cited figure kept.
        self.assertIn(f'Whether the loss of one or two customers would materially affect the deck-reported ARR of '
                      f'$840,000 as of September 30, 2026 [{r["s2"]}] is a question for diligence.', risk)
        self.assertNotIn('material portion', risk)
        # Risk 2: each inconclusive outcome cites its own checks; the unchecked figures cite none.
        self.assertIn(f'full-year 2025 ($310,000) [{r["s3"]}] were checked but could not be confirmed from external '
                      f'evidence [{r["c4"]}, {r["c5"]}].', risk)
        self.assertIn(f'[{r["s2"]}] was similarly checked but could not be confirmed [{r["c6"]}].', risk)
        unchecked = self.sentence_with(risk, 'were not checked against another source')
        self.assertEqual(cited(unchecked), {r['s14'], r['s13']}, unchecked)
        # Risk 3: the comparison goes to the questions; the item still says what needs clarifying, naming ARR, the 23
        # sites and the $6,000 per-site annual price, and nothing about retention (P19).
        item = next(line for line in risk.split('\n') if line.startswith('3. ARR and site count arithmetic:'))
        group = ', '.join(sorted((r['s2'], r['s6'], r['s10']), key=lambda x: int(x[1:])))
        statement = self.sentence_with(item, 'reconcile')
        self.assertTrue(statement.endswith(f'how ARR of $840,000 (as of September 30, 2026), the stated price of $6,000 '
                                           f'per site per year and the stated 23 sites reconcile [{group}].'), statement)
        self.assertNotRegex(statement, r'retention|118%')
        self.assertNotIn(r['s17'], cited(statement))
        retention = self.sentence_with(item, 'net revenue retention')
        self.assertIn(f'[{r["s17"]}]', retention)
        self.assertNotIn('reconcile', retention)
        self.assertTrue(item.endswith('This requires clarification.'), item)
        self.assertNotIn('well below', item)
        self.assertLessEqual(cited(item), {r['s17'], r['s10'], r['s6'], r['s2']})
        ask = next(q for q in questions.split('\n') if 'reconcile' in q and '23 sites' in q)
        self.assertEqual(cited(ask), {r['s2'], r['s6'], r['s10']}, ask)
        self.assert_quotes_in_cited_records(ctx, risk)

    def test_pallet_flag_off_is_unchanged(self):
        r = self.pallet_refs(context(self.pallet, records=False))
        risk = generate_reply(self.pallet, False, {'risk_assessment': self.PALLET_RISK.format(**r)}).risk_assessment
        self.assertIn('could represent a material portion', risk)
        self.assertNotIn('how these figures relate', risk)
        self.assertNotRegex(risk, r'\[C\d')

    # ---- Brindle -------------------------------------------------------------------------------------------------
    def test_brindle_two_contract_fact_keeps_its_citation(self):
        ctx = context(self.brindle)
        r = self.brindle_refs(ctx)
        ps = generate_reply(self.brindle, True, {'problem_solution': self.BRINDLE_PS.format(**r)}).problem_solution
        self.assertIn(f'the company also states it signed its first two school-district contracts in 2026 '
                      f'[{r["s12"]}].', ps)
        self.assertNotIn('additional customer segment', ps)
        # Flag off: as on 7a65506 (the inference goes with its citation).
        r = self.brindle_refs(context(self.brindle, records=False))
        off = generate_reply(self.brindle, False, {'problem_solution': self.BRINDLE_PS.format(**r)}).problem_solution
        self.assertIn('school-district contracts in 2026.', off)
        self.assertNotIn('additional customer segment', off)

    def test_inference_citation_moves_only_when_its_record_states_the_clause(self):
        from .memo_synthesis import strip_unsupported_inferences
        ctx = context(self.brindle)
        r = self.brindle_refs(ctx)
        # The record states the clause before the inference: the citation stays with it.
        self.assertEqual(strip_unsupported_inferences(self.BRINDLE_PS.format(**r), ctx.items, True),
                         self.BRINDLE_PS.format(**r).replace(
                             ', indicating school districts as an additional customer segment', ''))
        # Control: a clause the cited record does not state does not take its citation.
        other = (f'The company states it takes an 18% commission [{r["s6"]}]; the company also states demand is '
                 f'growing quickly in every region, indicating school districts as an additional segment [{r["s12"]}].')
        self.assertNotIn(f'[{r["s12"]}]', strip_unsupported_inferences(other, ctx.items, True))

    # ---- Controls ------------------------------------------------------------------------------------------------
    def test_checks_attach_only_to_figures_they_cover_with_the_recorded_result(self):
        ctx = context(self.pallet)
        r = self.pallet_refs(ctx)
        # A listed figure no check covers: nothing attached.
        mixed = (f'2. Figures: The 2025 net loss of $1.2 million [{r["s14"]}] and full-year 2025 revenue ($310,000) '
                 f'[{r["s3"]}] were checked but could not be confirmed from external evidence.')
        out, changes = check_fidelity(ctx, mixed)
        self.assertNotIn('check_attached', [c[0] for c in changes])
        self.assertNotIn(f'[{r["c5"]}]', out)
        # A listed item whose record's check covers another figure: the customer count of 11 was checked, not the
        # 23 sites the same record states.
        c2 = claim_stating(ctx, '11 paying')
        sites = (f'2. Figures: The 23 warehouse sites [{r["s6"]}] and full-year 2025 revenue ($310,000) [{r["s3"]}] were '
                 f'checked but could not be confirmed from external evidence.')
        out, changes = check_fidelity(ctx, sites)
        self.assertNotIn('check_attached', [c[0] for c in changes])
        self.assertNotIn(f'[{c2}', out)
        # A result the records do not hold: replaced by each check's recorded outcome, which cites it.
        confirmed = (f'2. Figures: The revenue figures for January–September 2026 ($560,000) [{r["s4"]}] and '
                     f'full-year 2025 ($310,000) [{r["s3"]}] were checked and confirmed by public filings.')
        out, changes = check_fidelity(ctx, confirmed)
        self.assertEqual([c[0] for c in changes], ['check_result'])
        self.assertNotIn('confirmed by public filings', out)
        self.assertTrue(out.startswith(f'2. Figures: The revenue figures for January–September 2026 ($560,000) '
                                       f'[{r["s4"]}] and full-year 2025 ($310,000) [{r["s3"]}]. '), out)
        self.assertIn(f'[{r["c4"]}]', out)
        self.assertIn(f'[{r["c5"]}]', out)
        self.assertIn('no external evidence', out)

    def test_largest_customer_share_supports_only_a_claim_about_that_customer(self):
        from .evidence_memo.fidelity import CUSTOMER_LOSS_QUESTION
        sp = context(self.spread)
        s2, share = ref_stating(sp, 'Annual recurring'), ref_stating(sp, 'Largest customer')
        lead = f'1. Concentration: The company states 11 paying customers across 23 warehouse sites [{ref_stating(sp, "11 paying")}].'
        # Scoped to the customer whose share is recorded: stands.
        for stands in (f' The loss of the largest customer could represent a material portion of ARR [{s2}, {share}].',
                       f' Losing its largest customer, at 30% of ARR [{share}], would materially affect revenue.'):
            self.assertEqual(check_fidelity(sp, lead + stands), (lead + stands, []), stands)
        # Unspecified customers: asked, with or without the share on record.
        one_or_two = (f' The loss of one or two customers could represent a material portion of the deck-reported ARR '
                      f'of $840,000 as of September 30, 2026 [{s2}].')
        question = (f'{lead} Whether the loss of one or two customers would materially affect the deck-reported ARR of '
                    f'$840,000 as of September 30, 2026 [{s2}] is a question for diligence.')
        self.assertEqual(check_fidelity(sp, lead + one_or_two)[0], question)
        for arbitrary in (f' Losing any one customer would materially affect revenue [{s2}].',
                          f' The loss of a single customer could hurt revenue [{s2}].'):
            self.assertEqual(check_fidelity(sp, lead + arbitrary)[0], f'{lead} {CUSTOMER_LOSS_QUESTION} [{s2}].',
                             arbitrary)
        # A concentration statement the share record supports is not removed.
        concentrated = f' Revenue is concentrated: the largest customer is 30% of ARR [{share}].'
        self.assertEqual(check_fidelity(sp, lead + concentrated), (lead + concentrated, []))

    def test_reconciliations_state_the_ledger_questions_with_their_records(self):
        from .evidence_memo import reconciliations
        ctx = context(self.pallet)
        r = self.pallet_refs(ctx)
        by_text = {text: refs for refs, text in reconciliations(ctx)}
        units = next(t for t in by_text if 'reconcile' in t)
        self.assertEqual(set(by_text[units]), {r['s2'], r['s6'], r['s10']})
        self.assertTrue(units.startswith('The deck does not state how ARR of $840,000 (as of September 30, 2026), the '
                                         'stated price of $6,000 per site per year and the stated 23 sites reconcile ['),
                        units)
        relate = next(t for t in by_text if 'relates to' in t)
        self.assertTrue(relate.startswith('The deck does not state how ARR of $840,000 (as of September 30, 2026) '
                                          'relates to revenue of'), relate)
        self.assertIn(r['s2'], by_text[relate])
        self.assertFalse(any('retention' in t for t in by_text))
        self.assertEqual(reconciliations(context(self.pallet, records=False)), [])

    def test_moved_comparison_names_the_ledger_reconciliation_that_covers_it(self):
        from .memo_synthesis import unreconciled_note
        recs = [(['S2', 'S4'], 'The deck does not state how ARR of $840,000 relates to revenue of $560,000 [S2, S4].'),
                (['S2', 'S6', 'S10'], 'The deck does not state how ARR of $840,000, the stated price of $6,000 per site '
                                      'per year and the stated 23 sites reconcile [S2, S6, S10].'),
                (['S2', 'S4', 'S6', 'S10'], 'A wider one [S2, S4, S6, S10].')]
        self.assertEqual(unreconciled_note(['S2', 'S10'], {}, 'x [S17]', recs), recs[1][1])
        self.assertEqual(unreconciled_note(['S2', 'S4'], {}, '', recs), recs[0][1])
        # Control: none covers the comparison's citations: the records are quoted.
        from types import SimpleNamespace
        by_ref = {'S2': SimpleNamespace(statement='ARR: $840,000'), 'S9': SimpleNamespace(statement='Bookings: $2.4M')}
        self.assertEqual(unreconciled_note(['S2', 'S9'], by_ref, '', recs),
                         'The deck does not state how these figures relate: “ARR: $840,000” [S2]; “Bookings: $2.4M” [S9].')


PALLET_P20 = PALLET_P11 + (
    (6, 'Team', ['9 full-time employees as of September 2026']),
    (10, 'Funding to Date', ['$750,000 pre-seed from angel investors, closed June 2024']),
)
HARBOR_P20 = tuple((p, t, lines + ['Net loss for fiscal 2025: $2.3 million'] if t == 'Financials' else lines)
                   for p, t, lines in HARBOR_P11)


class CheckOutcomeScopeTests(TestCase):
    """P20: the exact passages from the fresh round on 487e839 (Pallet c7ee5d19 Risk 1, Harborline 62d12f3c Risk 3),
    through the whole memo task to the final stored clauses, with a second pass and controls."""

    PALLET_RISK = (
        '1. All key financial and operating claims remain unverified. The claimed ARR of $840,000 as of September 30, '
        '2026 [{c6}], January–September 2026 revenue of $560,000 [{c4}], 2025 revenue of $310,000 [{c5}], 11 paying '
        'customers across 23 warehouse sites [{c2}], and 9 full-time employees as of September 2026 [{c3}] were each '
        'checked but no external evidence could be found to confirm or contradict any of them. The pre-seed funding of '
        '$750,000 reported as closed in June 2024 [{c1}] similarly could not be confirmed through external sources.')
    HARBOR_RISK = (
        '3. Net loss relative to revenue: The company states a fiscal 2025 net loss of $2.3 million [{s11}] against '
        'deck-reported fiscal 2025 revenue of $890,000 [{s3}], implying losses substantially exceed revenue; however, no '
        'independent evidence confirmed either figure [{c4}].')

    @classmethod
    def setUpTestData(cls):
        cls.pallet = make_deck('cs_pallet', pages=PALLET_P20, company='Pallet Ledger, Inc.')
        cls.harbor = make_deck('cs_harbor', pages=HARBOR_P20, company='Harborline Dental, Inc.')
        ensure_statement(cls.harbor, 7, 'Net loss for fiscal 2025: $2.3 million', 'Financials')

    @staticmethod
    def pallet_refs(ctx):
        return {'c1': claim_stating(ctx, '$750,000'), 'c2': claim_stating(ctx, '11 paying'),
                'c3': claim_stating(ctx, '9 full-time'), 'c4': claim_stating(ctx, '$560,000'),
                'c5': claim_stating(ctx, '$310,000'), 'c6': claim_stating(ctx, 'Annual recurring'),
                's2': ref_stating(ctx, 'Annual recurring'), 's3': ref_stating(ctx, '2025 revenue: $310,000')}

    @staticmethod
    def harbor_refs(ctx):
        return {'s11': ref_stating(ctx, 'Net loss for fiscal 2025'), 's3': ref_stating(ctx, 'Fiscal 2025 revenue'),
                'c4': claim_stating(ctx, '$890,000')}

    def assert_second_pass_is_stable(self, ctx, text):
        once, _ = check_statuses(ctx, check_fidelity(ctx, text)[0])
        self.assertEqual(check_fidelity(ctx, text), (text, []))
        self.assertEqual(once, text)

    def test_pallet_check_ref_kept_where_the_outcome_follows_it(self):
        ctx = context(self.pallet)
        r = self.pallet_refs(ctx)
        self.assertFalse([i for i in ctx.items if i.kind == 'claim' and 'net loss' in i.statement.lower()])
        risk = generate_reply(self.pallet, True, {'risk_assessment': self.PALLET_RISK.format(**r)}).risk_assessment
        self.assertTrue(risk.endswith(f'The pre-seed funding of $750,000 reported as closed in June 2024 [{r["c1"]}] '
                                      f'similarly could not be confirmed through external sources.'), risk)
        # The outcome once, supported by its check; no record ref put in the check's place.
        self.assertEqual(len(re.findall(rf'\[{r["c1"]}\]', risk)), 1)
        self.assertNotIn('Funding raised of $750,000', risk)
        self.assertNotIn('external sources [S', risk)
        self.assert_second_pass_is_stable(ctx, risk)
        # Control: a check ref with no outcome after it (a date clause) still gives way to the claim's record.
        dated = f'The pre-seed funding of $750,000 [{r["c1"]}] closed in June 2024.'
        self.assertEqual([c[0] for c in check_fidelity(ctx, dated)[1]], ['check_citation'])

    def test_harborline_check_scoped_to_revenue_and_net_loss_unchecked(self):
        ctx = context(self.harbor)
        r = self.harbor_refs(ctx)
        self.assertFalse([i for i in ctx.items if i.kind == 'claim' and '2.3 million' in i.statement])
        risk = generate_reply(self.harbor, True, {'risk_assessment': self.HARBOR_RISK.format(**r)}).risk_assessment
        item = next(line for line in risk.split('\n') if 'Net loss relative to revenue' in line)
        self.assertEqual(
            re.sub(r'^\d+\. ', '', item),
            f'Net loss relative to revenue: The company states a fiscal 2025 net loss of $2.3 million [{r["s11"]}] '
            f'against deck-reported fiscal 2025 revenue of $890,000 [{r["s3"]}]. Revenue of $890,000 [{r["c4"]}] was '
            f'checked against public sources: no external evidence was found, so no conclusion could be drawn. Net loss '
            f'of $2.3 million [{r["s11"]}]: not checked against public sources.')
        self.assertNotIn('either figure', risk)
        self.assert_second_pass_is_stable(ctx, risk)

    def test_either_figure_stands_when_both_figures_have_recorded_checks(self):
        ctx = context(self.pallet)
        r = self.pallet_refs(ctx)
        both = (f'2. Revenue: The company states 2025 revenue of $310,000 [{r["s3"]}] and ARR of $840,000 [{r["s2"]}]; '
                f'however, no independent evidence confirmed either figure [{r["c5"]}, {r["c6"]}].')
        self.assertEqual(check_fidelity(ctx, both), (both, []))
        # ... and is scoped once one of them has no check (the Harborline case on this deck).
        s14 = ref_stating(ctx, 'net loss')
        mixed = (f'2. Loss: The company states a 2025 net loss of $1.2 million [{s14}] against 2025 revenue of $310,000 '
                 f'[{r["s3"]}]; however, no independent evidence confirmed either figure [{r["c5"]}].')
        fixed, changes = check_fidelity(ctx, mixed)
        self.assertEqual([c[0] for c in changes], ['figure_scope'])
        self.assertIn(f'Net loss of $1.2 million [{s14}]: not checked against public sources.', fixed)
        self.assertIn(f'[{r["c5"]}] was checked against public sources', fixed)
