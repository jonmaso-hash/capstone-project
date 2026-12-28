"""Evidence wording and owned-report access (walkthrough W03, W04, W06)."""
import re
from types import SimpleNamespace
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from billing.models import ZeldaOrder
from billing.templatetags.report_presentation import (
    evidence_amount, evidence_reason, evidence_state,
)
from zelda_api.vector_models import DocumentSource

User = get_user_model()
RAW_CODES = ('INSUFFICIENT', 'VERIFIED', 'CONTRADICTED', 'SELF_REPORTED', 'no_external_evidence',
             'source_unavailable', 'period_unknown', 'corroboration_only')


def item(category, status, statement, reason='', external=(), pages=(3,)):
    return SimpleNamespace(kind='claim', category=category, status=status, statement=statement, reason=reason,
                           external=tuple(external), sources=tuple(SimpleNamespace(page_number=p) for p in pages))


class PresentationHelperTests(SimpleTestCase):
    def test_one_verdict_vocabulary(self):
        self.assertEqual([evidence_state(s) for s in ('VERIFIED', 'CONTRADICTED', 'INSUFFICIENT', 'SELF_REPORTED')],
                         ['Supported', 'Contradicted', 'Not established', 'Self-reported'])

    def test_reasons_are_plain_language(self):
        self.assertEqual(evidence_reason('no_external_evidence'), 'No external data was found for this claim.')
        self.assertIn('could not be reached', evidence_reason('source_unavailable'))
        self.assertIn('could not finish', evidence_reason('verification_failed'))
        self.assertEqual(evidence_reason(''), '')
        self.assertNotIn('_', evidence_reason('some_new_code'))

    def test_amounts_keep_precision_and_name_currency(self):
        self.assertEqual(evidence_amount(1948000.0, 'revenue', 'usd'), 'USD 1,948,000')
        self.assertEqual(evidence_amount(1948000.0, 'revenue', ''), '1,948,000 (currency not stated)')
        self.assertEqual(evidence_amount(312, 'customers', ''), '312')
        self.assertEqual(evidence_amount(None, 'revenue', 'usd'), 'Not stated')

    def test_older_entity_rows_recover_filing_dates_from_the_saved_report(self):
        from zelda_api.report_visuals import entity_visuals

        report = SimpleNamespace(claimed_founding_year=None, domain_registered_date=None,
                                 checked_at=None, created_at=None)
        rows = [
            {'check': 'sec_incorporation', 'evidence_source': 'SEC Form D', 'result_label': 'Public record',
             'events': [['SEC Form D filed', '2026-09-15']]},
            {'check': 'sec_offering', 'evidence_source': 'SEC Form D', 'result_label': 'Public record',
             'evidence': 'Form D offering, first sale 2021-07-01: $1,000 sold. '
                         'First filed 2021-07-14, last amended 2026-09-15.'},
            {'check': 'sec_revenue', 'evidence_source': 'SEC 10-K', 'result_label': 'Public record',
             'evidence': 'Revenue of $63,209,000,000 in its FY2025 10-K (period ending 2025-12-27), '
                         'from SEC annual report data.'},
        ]
        _, events = entity_visuals(report, rows)
        self.assertEqual([(event['label'], event['date'].isoformat()) for event in events], [
            ('Offering first sale', '2021-07-01'), ('Form D filed', '2021-07-14'),
            ('FY2025 reporting period ended', '2025-12-27'), ('Form D amended', '2026-09-15'),
        ])

    def test_annual_report_timeline_uses_filing_date_from_revenue_fact(self):
        from zelda_api.sec_financing import add_annual_report_revenue_row, annual_report_revenue

        facts = {'facts': {'us-gaap': {'Revenues': {'units': {'USD': [{
            'val': 17500000, 'start': '2025-01-01', 'end': '2025-12-31',
            'form': '10-K', 'fy': 2025, 'filed': '2026-02-12',
        }]}}}}}
        add = mock.Mock()
        add_annual_report_revenue_row(add, annual_report_revenue(facts), revenue_claim='', source_url='')
        self.assertIn('FY2025 10-K (period ending 2025-12-31)', add.call_args.args[3])
        self.assertEqual(add.call_args.kwargs['events'], [('Annual report filed', '2026-02-12')])

    def test_series_round_labels_keep_the_round_letter_uppercase(self):
        from zelda_api.principal import Principal, ORIGIN_TASK
        from zelda_api.report_timeline import document_milestones

        user = SimpleNamespace(pk=81, is_authenticated=True, is_active=True, is_staff=False)
        document = SimpleNamespace(uploaded_by_id=user.pk, source_entity='Example', raw_text_full=(
            '$5 million Series A closed in June 2024\nClosed a series b round in July 2025\n'
            'Series C1 round closed in August 2026'
        ))
        self.assertEqual(document_milestones(document, Principal.for_user(user, ORIGIN_TASK)), [
            ('Series A round closed · $5 million', '2024-06', 'Uploaded document'),
            ('Series B round closed', '2025-07', 'Uploaded document'),
            ('Series C1 round closed', '2026-08', 'Uploaded document'),
        ])


class TruthDeltaSectionsTests(SimpleTestCase):
    def sections(self, items, stats):
        from billing.fulfillment import truth_delta_sections
        document = SimpleNamespace(filename='deck.pdf')
        report = SimpleNamespace(claim_stats=lambda: stats, summary='Checked against SEC EDGAR.')
        with mock.patch('zelda_api.grounded_context.GroundedContext.build', return_value=SimpleNamespace(items=items)):
            return truth_delta_sections(document, report, principal=None)

    def test_result_first_canonical_labels_no_raw_codes_and_a_source_or_limit_per_claim(self):
        external = SimpleNamespace(value=1948000.0, source='SEC EDGAR', role='establishes', period='FY2025',
                                   registrant='', currency='usd')
        sections = self.sections([
            item('revenue', 'VERIFIED', 'Revenue was $1.9M in FY2025.', external=[external]),
            item('customers', 'INSUFFICIENT', '312 paying customers.', reason='no_external_evidence'),
        ], {'total': 2, 'verified': 1, 'contradicted': 0, 'no_data': 1})
        self.assertEqual(sections[0]['title'], 'Result')
        self.assertIn('1 supported · 0 contradicted · 1 not established, of 2 checked claims.', sections[0]['text'])
        self.assertIn('does not mean the claim is false', sections[0]['text'])
        titles = [s['title'] for s in sections]
        self.assertIn('Revenue — Supported', titles)
        self.assertTrue(any(t.endswith('— Not established') for t in titles))
        blob = '\n'.join(s['title'] + '\n' + s['text'] for s in sections)
        for code in RAW_CODES:
            with self.subTest(code=code):
                self.assertNotIn(code, blob)
        self.assertNotRegex(blob, r'\d\.0\b')            # no "1948000.0"
        self.assertIn('Source: SEC EDGAR — USD 1,948,000 (FY2025) · Establishing source', blob)
        self.assertIn('Source limitation: no external record was available to compare.', blob)
        self.assertIn('Basis: No external data was found for this claim.', blob)
        self.assertIn('From: deck.pdf, page 3', blob)

    def test_no_report_says_so_without_a_verdict(self):
        from billing.fulfillment import truth_delta_sections
        sections = truth_delta_sections(SimpleNamespace(filename='x'), None, principal=None)
        self.assertEqual(len(sections), 1)
        self.assertIn('This is not a finding about the company', sections[0]['text'])


class CoverageWordingTests(TestCase):
    def test_gauge_describes_coverage_never_verification(self):
        source = open('templates/includes/zelda_ai_assistant_enhanced.html', encoding='utf-8').read()
        gauge = source[source.index('function renderConfidenceGauge'):source.index('// MEMO VIEWER')]
        for phrase in ('well-supported', 'evidence base', 'Analysis Completeness', 'Memo Completeness'):
            self.assertNotIn(phrase, source if 'Completeness' in phrase else gauge)
        self.assertIn('not whether any claim is verified', gauge)
        self.assertIn('Evidence verdicts:', gauge)
        self.assertEqual(source.count("'Document coverage', data.evidence_counts, data.evidence_url"), 2)

    def test_memo_payload_carries_verdicts_separately(self):
        from zelda_api.pipeline_views import _evidence_verdicts
        from zelda_api.truth_delta_models import TruthDeltaReport
        user = User.objects.create_user('cov_owner', password='x')
        doc = DocumentSource.objects.create(uploaded_by=user, source_entity='Cov Co', filename='d.pdf', raw_text_full='x' * 50)
        self.assertEqual(_evidence_verdicts(doc), {'evidence_counts': None, 'evidence_url': ''})
        TruthDeltaReport.objects.create(document=doc, details={})
        out = _evidence_verdicts(doc)
        self.assertEqual(set(out['evidence_counts']), {'verified', 'contradicted', 'not_established', 'total', 'scoreable'})
        self.assertEqual(out['evidence_url'], reverse('zelda_api:truth_delta_ui', args=[doc.id]))
        # A newer run that found no claims supersedes the old counts, as on the evidence page.
        DocumentSource.objects.filter(pk=doc.pk).update(
            verification_no_claims_at=timezone.now() + timezone.timedelta(minutes=1))
        doc.refresh_from_db()
        self.assertEqual(doc.verification_state, DocumentSource.NO_CLAIMS)
        self.assertEqual(_evidence_verdicts(doc), {'evidence_counts': None, 'evidence_url': ''})


class OwnedReportAccessTests(TestCase):
    def setUp(self):
        from matchmaking.tests import _mock_embedding_generation
        _mock_embedding_generation(self)
        cache.clear()
        self.user = User.objects.create_user('owned_founder', password='x')
        self.doc = DocumentSource.objects.create(uploaded_by=self.user, source_entity='Owned Co', filename='owned-deck.pdf',
                                                 raw_text_full='x' * 50, is_product_input=True, is_external_subject=True)

    def order(self, status, product='entity', session='cs_x', **kw):
        return ZeldaOrder.objects.create(user=self.user, source_document=self.doc, product=product, reports=[product],
                                         amount=999, status=status, paid_at=kw.pop('paid_at', timezone.now()),
                                         stripe_session_id=session, finished_at=timezone.now() if status == 'ready' else None, **kw)

    def test_view_latest_links_the_ready_saved_version_only(self):
        from billing.zelda_catalog import catalog_with_purchase_state
        ready = self.order('ready', session='cs_ready', paid_at=timezone.now() - timezone.timedelta(days=2))
        self.order('processing', session='cs_newer')     # a newer paid run that is not ready yet
        card = {p['key']: p for p in catalog_with_purchase_state(self.user)}['entity']
        self.assertEqual(card['latest_ready_url'], reverse('billing:zelda_report', args=[ready.id, 'entity']))
        self.assertFalse(card['purchase_pending'])
        self.assertEqual(card['cta_label'], 'Create an updated report · $9.99 one-time')

    def test_paid_but_unfinished_is_flagged_not_linked(self):
        from billing.zelda_catalog import catalog_with_purchase_state
        self.order('processing')
        card = {p['key']: p for p in catalog_with_purchase_state(self.user)}['entity']
        self.assertEqual(card['latest_ready_url'], '')
        self.assertTrue(card['purchase_pending'])

    def test_failed_run_is_not_called_processing_and_offers_the_free_retry(self):
        from billing.zelda_catalog import catalog_with_purchase_state
        failed = self.order('failed', session='cs_failed')
        card = {p['key']: p for p in catalog_with_purchase_state(self.user)}['entity']
        self.assertFalse(card['purchase_pending'])
        self.assertTrue(card['purchase_failed'])
        self.assertEqual(card['latest_order_url'], reverse('billing:zelda_order', args=[failed.id]))
        source = open('templates/accounts/profile.html', encoding='utf-8').read()
        self.assertIn('Retry without another payment', source)

    def test_view_latest_opens_without_checkout(self):
        ready = self.order('ready', session='cs_open')
        self.client.force_login(self.user)
        with mock.patch('stripe.checkout.Session.create') as create, \
                mock.patch('billing.fulfillment.report_sections', return_value=[{'title': 'Saved', 'text': 'Kept.'}]):
            response = self.client.get(reverse('billing:zelda_report', args=[ready.id, 'entity']))
        self.assertContains(response, 'Saved')
        create.assert_not_called()
        self.assertEqual(ZeldaOrder.objects.filter(user=self.user).count(), 1)

    def test_entity_visuals_keep_outages_distinct_and_show_recorded_dates_in_order(self):
        from zelda_api.entity_verification_models import EntityVerificationReport as Report

        report = Report.objects.create(document=self.doc, claimed_founding_year=2008, checked_at=timezone.now(), findings=[
            {'check': 'sec_incorporation', 'result': Report.PUBLIC_RECORD,
             'events': [('Formation year stated in SEC Form D', 2011), ('SEC Form D filed', '2022-08-19')]},
            {'check': 'sec_person', 'result': Report.COULDNT_CHECK, 'reason': Report.SOURCE_UNAVAILABLE},
            {'check': 'company_name', 'result': Report.NOT_FOUND},
        ])
        order = self.order('ready', entity_report=report)
        self.client.force_login(self.user)
        response = self.client.get(reverse('billing:zelda_report', args=[order.id, 'entity']))

        self.assertContains(response, 'Public-record check outcomes')
        self.assertContains(response, 'Event timeline')
        self.assertContains(response, '<time datetime="2011">2011</time>', html=True)
        chart = response.context['report_chart']
        self.assertEqual(chart['maximum'], 3)
        self.assertEqual(dict(chart['rows']), {'Public record': 1, 'Not found': 1, Report.SOURCE_UNAVAILABLE_LABEL: 1})
        self.assertEqual([event['label'] for event in response.context['report_timeline']], [
            'Reported founding year', 'Formation year stated in SEC Form D', 'SEC Form D record dated',
            'Public sources checked',
        ])
        self.assertEqual(response.context['report_timeline'][0]['source'], 'Interlink profile')
        self.assertEqual(response.context['report_timeline'][-1]['precision'], 'time')

    def test_purchased_report_shows_pallet_company_events_with_month_and_page(self):
        from zelda_api.entity_verification_models import EntityVerificationReport as Report
        from zelda_api.tests_slide_title_deck import CHUNKS
        from zelda_api.utils import page_marker

        self.doc.source_entity = 'Pallet Ledger, Inc.'
        self.doc.raw_text_full = '\n'.join(f'{page_marker("slide", page)}\n{text}' for _, page, _, text, _ in CHUNKS)
        self.doc.save(update_fields=['source_entity', 'raw_text_full'])
        report = Report.objects.create(document=self.doc, findings=[{'check': 'sec_filer', 'result': Report.NOT_FOUND}])
        order = self.order('ready', entity_report=report)
        self.client.force_login(self.user)
        response = self.client.get(reverse('billing:zelda_report', args=[order.id, 'entity']))

        events = response.context['report_timeline']
        self.assertEqual([(item['label'], item['source'], item['precision']) for item in events[:2]], [
            ('Incorporated in Delaware', 'Uploaded document · page 1', 'month'),
            ('Pre-seed round closed · $750,000', 'Uploaded document · page 10', 'month'),
        ])
        self.assertContains(response, '<time datetime="2023-03">March 2023</time>', html=True)
        self.assertContains(response, '<time datetime="2024-06">June 2024</time>', html=True)
        self.assertEqual(len(events), 3)

        from zelda_api.principal import Principal, ORIGIN_TASK
        from zelda_api.report_timeline import document_milestones
        non_owner = User.objects.create_user('other_report_reader', password='x')
        self.assertEqual(document_milestones(self.doc, Principal.for_user(non_owner, ORIGIN_TASK)), [])

    def test_library_separates_ready_reports_from_unfinished_orders(self):
        from zelda_api.library import build_library
        self.order('ready', session='cs_lib_ready')
        self.order('awaiting_payment', session='', paid_at=None, product='entity')
        with mock.patch('billing.fulfillment.reconcile_order', side_effect=lambda o: o):
            data = build_library(self.user)
        states = {(p['state'], p['ready'], p['evidence']) for p in data['purchases']}
        self.assertIn(('ready', True, 'owned-deck.pdf'), states)
        self.assertIn(('awaiting_payment', False, 'owned-deck.pdf'), states)
        ready = next(p for p in data['purchases'] if p['ready'])
        self.assertTrue(ready['ready_at'])
        self.assertTrue(ready['reports'])
        pending = next(p for p in data['purchases'] if not p['ready'])
        self.assertEqual(pending['reports'], [])
        source = open('templates/includes/zelda_ai_assistant_enhanced.html', encoding='utf-8').read()
        self.assertIn('Orders not ready yet', source)
        self.assertIn('These are not saved reports.', source)


class PipelineStatusLabelTests(SimpleTestCase):
    """Walkthrough W08: the header must not claim activity that is not happening."""
    def test_badge_is_idle_by_default_and_driven_by_the_memo_poll(self):
        source = open('templates/includes/zelda_ai_assistant_enhanced.html', encoding='utf-8').read()
        self.assertNotIn('Pipeline Active', source)
        header = source[source.index('id="zelda-pipeline-status"'):][:600]
        self.assertIn('data-state="idle"', header)
        self.assertIn('>Ready<', header)
        self.assertNotIn('animation', header)
        wrapper = source[source.index('async function fetchMemoWhenReady'):source.index('async function _fetchMemoWhenReady')]
        self.assertIn('setPipelineBusy(1)', wrapper)
        self.assertIn('finally', wrapper)
        self.assertIn('setPipelineBusy(-1)', wrapper)


@override_settings(ZELDA_IC_MEMO_ENABLED=False)  # launch: only Entity is on sale
class PanelTabStripTests(TestCase):
    """Walkthrough W07: at phone width the report tabs must be discoverable by touch and keyboard."""
    def test_rendered_strip_is_a_tablist_with_edge_controls_and_a_hint(self):
        user = User.objects.create_user('strip_founder', password='x')
        from matchmaking.models import Application
        from matchmaking.tests import _mock_embedding_generation
        _mock_embedding_generation(self)
        Application.objects.create(user=user, company_name='StripCo', founder_name='F', email='s@ex.com',
                                   description='A company.', sector='SaaS', stage='Seed')
        self.client.force_login(user)
        html = self.client.get(reverse('matchmaking:founder_dashboard')).content.decode()
        self.assertIn('class="zelda-tabs" role="tablist" aria-label="Zelda sections and reports"', html)
        self.assertIn('zelda-tabs-more is-left', html)
        self.assertIn('zelda-tabs-more is-right', html)
        self.assertIn('id="zelda-tabs-hint"', html)
        self.assertIn('data-tab="product-entity"', html)          # report choices render in the strip

    def test_one_sync_path_keeps_active_tab_visible_and_supports_arrow_keys(self):
        source = open('templates/includes/zelda_ai_assistant_enhanced.html', encoding='utf-8').read()
        block = source[source.index('// ── Tab strip: ARIA state'):source.index("document.querySelectorAll('.zelda-tab').forEach(tab => {")]
        for needle in ("attributeFilter: ['class']", "'aria-selected'", 'revealActive', 'ArrowRight', 'ArrowLeft',
                       'Home', 'End', "shown.bs.offcanvas", 'tabIndex = on ? 0 : -1'):
            with self.subTest(needle=needle):
                self.assertIn(needle, block)
        # Edge buttons are not .zelda-tab, so existing tab loops never treat them as tabs.
        self.assertNotIn('class="zelda-tab zelda-tabs-more', source)
        self.assertIn('#aiAgentSidebar.zelda-fullscreen .zelda-tabs-more { display: none !important; }', source)

    def _strip_block(self):
        source = open('templates/includes/zelda_ai_assistant_enhanced.html', encoding='utf-8').read()
        return source, source[source.index('// ── Tab strip: ARIA state'):source.index("document.querySelectorAll('.zelda-tab').forEach(tab => {")]

    def test_scrolling_the_strip_is_not_pulled_back_to_the_active_tab(self):
        """Every scroll toggles the strip's own more-left/more-right classes. An observer that
        re-centred on ANY class change snapped the strip back mid-swipe, so users saw only the
        first two or three tabs. Re-centre only when the active tab changes; resize (fired by
        mobile toolbars during a scroll) only refreshes the edge cues."""
        source, block = self._strip_block()
        self.assertNotIn('new MutationObserver(sync)', block)
        self.assertIn("if (strip.querySelector('.zelda-tab.active') !== shownActive) sync();", block)
        self.assertNotIn("addEventListener('resize', revealActive)", block)
        self.assertIn("window.addEventListener('resize', updateEdges);", block)
        self.assertIn("strip.addEventListener('scroll', updateEdges, { passive: true });", block)
        # Nothing captures the gesture: no snapping, touch-action or drag handlers in the panel.
        for needle in ('scroll-snap', 'touch-action', 'touchstart', 'touchmove', 'pointerdown', 'mousedown'):
            with self.subTest(needle=needle):
                self.assertNotIn(needle, source)
        self.assertIn('overscroll-behavior-x: contain;', source)

    def test_phone_width_tabs_wrap_so_a_whole_tab_and_its_soon_label_fit(self):
        source, block = self._strip_block()
        self.assertIn('#aiAgentSidebar:not(.zelda-fullscreen) .zelda-tab {\n            white-space: normal;\n            max-width: 15rem;', source)
        self.assertIn('b - a + 2 * pad > strip.clientWidth', block)

    def test_report_strip_shows_available_products_and_one_coming_soon_entry(self):
        from bs4 import BeautifulSoup
        from billing.zelda_catalog import catalog
        from matchmaking.models import Application
        from matchmaking.tests import _mock_embedding_generation

        _mock_embedding_generation(self)
        user = User.objects.create_user('strip_order', password='x')
        Application.objects.create(user=user, company_name='OrderCo', founder_name='F', email='o@ex.com',
                                   description='A company.', sector='SaaS', stage='Seed')
        self.client.force_login(user)
        response = self.client.get(reverse('matchmaking:founder_dashboard'))
        soup = BeautifulSoup(response.content, 'html.parser')
        strip = soup.select_one('.zelda-tabs')
        available = [product['key'] for product in catalog() if not product['coming_soon']]
        self.assertEqual([b['data-tab'] for b in strip.select('[data-tab^="product-"]')],
                         [f'product-{key}' for key in available])
        self.assertEqual(len(strip.select('[data-tab="coming-soon"]')), 1)
        upcoming = soup.select_one('#tab-coming-soon')
        entries = [product['key'] for product in catalog() if product['coming_soon']]
        self.assertEqual([b['data-tab'] for b in upcoming.select('[data-tab^="product-"]')],
                         [f'product-{key}' for key in entries])
        for key in entries:
            with self.subTest(key=key):
                button = upcoming.select_one(f'[data-tab="product-{key}"]')
                self.assertIn('Coming soon', button.get_text(' ', strip=True))
                panel = soup.select_one(f'#tab-product-{key}')
                self.assertIsNotNone(panel.select_one('[data-zelda-open-tab="coming-soon"]'))
                self.assertIn("Notify me when it's released", panel.get_text(' ', strip=True))


class ReportPrintHidesFloatingZeldaTests(SimpleTestCase):
    """WO1: a printed Entity report showed the yellow AI-usage toast over a finding's source line."""
    def _hidden_in_print(self):
        css = open('templates/billing/report_print_styles.html', encoding='utf-8').read()
        rule = css[:css.index('{ display: none !important; }')]
        rule = rule[rule.rindex('@page'):]
        return {s.strip() for s in rule[rule.index(';') + 1:].replace('\n', ' ').split(',')}

    def test_every_fixed_zelda_overlay_is_hidden_when_printing(self):
        hidden = self._hidden_in_print()
        panel = open('templates/includes/zelda_ai_assistant_enhanced.html', encoding='utf-8').read()
        fixed_ids = set(re.findall(r'(#[\w-]+)\s*\{[^}]*position:\s*fixed', panel))
        self.assertIn('#zelda-stage-toast', fixed_ids)  # positive control: the parser sees the toast
        for selector in fixed_ids | {'#ai-agent-toggle', '#aiAgentSidebar', '#zelda-unread-badge',
                                     '#zelda-notification-preview', '#zelda-stage-toast'}:
            with self.subTest(selector=selector):
                self.assertIn(selector, hidden)
