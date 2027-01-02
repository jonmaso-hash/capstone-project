"""Before paying for a business valuation, the buyer is told it may come without a numeric range.

The report withholds a range unless the evidence supports one (valuation_gate.py).
Every surface that takes payment for a valuation -- the standalone product, the
Complete Bundle, the 3-Report Pack, and the paid unlock of a Lite preview --
states that first, in the same words, and no pre-payment copy promises a range.
"""
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.template.loader import render_to_string
from django.test import RequestFactory, TestCase
from django.urls import reverse

from billing.zelda_catalog import PRODUCTS
from .disclaimers import NO_RANGE_PREVIEW, VALUATION_RANGE_DISCLOSURE
from .vector_models import BusinessValuationReport, DocumentSource
from billing.test_support import all_zelda_products_available

User = get_user_model()

SELLS_A_VALUATION = {'valuation', 'complete_bundle', 'three_pack'}
TEMPLATES = Path(settings.BASE_DIR) / 'templates'


def _panels(user):
    request = RequestFactory().get('/')
    request.user = user
    html = render_to_string('includes/zelda_product_panels.html', {'user': user, 'csp_nonce': ''}, request=request)
    panels = {}
    for chunk in html.split('id="tab-product-')[1:]:
        key = chunk.split('"', 1)[0]
        panels[key] = chunk
    return panels


@all_zelda_products_available()
class PrePaymentCopyTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user('range_disclosure_buyer', password='x')

    def test_every_product_that_sells_a_valuation_discloses_it_before_the_checkout_button(self):
        panels = _panels(self.user)
        self.assertTrue(SELLS_A_VALUATION <= set(panels), panels.keys())
        for key in SELLS_A_VALUATION:
            with self.subTest(product=key):
                panel = panels[key]
                self.assertIn(VALUATION_RANGE_DISCLOSURE, panel)
                self.assertLess(panel.index(VALUATION_RANGE_DISCLOSURE), panel.index('zelda-product-checkout'))

    def test_products_without_a_valuation_carry_no_valuation_disclosure(self):
        panels = _panels(self.user)
        others = set(panels) - SELLS_A_VALUATION
        self.assertTrue(others)  # positive control: other products rendered
        for key in others:
            with self.subTest(product=key):
                self.assertNotIn(VALUATION_RANGE_DISCLOSURE, panels[key])

    def test_valuation_description_does_not_promise_a_range(self):
        description = PRODUCTS['valuation'][2]
        self.assertIn('numeric valuation range only when the documents support one', description)
        self.assertIn('Verified financials', description)

    def test_upload_page_states_the_condition(self):
        self.client.force_login(self.user)
        page = self.client.get(reverse('zelda_api:valuation_request')).content.decode()
        self.assertIn(VALUATION_RANGE_DISCLOSURE, page)
        self.assertNotIn('an estimated valuation range grounded entirely in what you submit', page)
        self.assertNotIn('Unlock the full valuation number', page)

    def test_teasers_do_not_promise_a_range(self):
        for template, old in (('pages/home.html', 'Explore an estimated value range'),
                              ('matchmaking/seller_dashboard.html', 'get an evidence-grounded valuation range before'),
                              ('matchmaking/seller_dashboard.html', 'Unlock it to see the valuation range.')):
            with self.subTest(template=template):
                self.assertNotIn(old, (TEMPLATES / template).read_text(encoding='utf-8'))


@all_zelda_products_available()
class PaidUnlockPreviewTests(TestCase):
    """The Lite preview sells the unlock; it must say whether this report has a range."""

    def preview(self, low, high, financial_summary='Verified.'):
        from matchmaking.models import Application
        user = User.objects.create_user(f'range_preview_{low}', password='x')
        Application.objects.create(user=user, company_name='Test Co')
        doc = DocumentSource.objects.create(
            filename='filing.pdf', source_entity='Test Co', document_type='business_valuation',
            uploaded_by=user, status='analyzed', total_pages=12, valuation_tier='preview')
        BusinessValuationReport.objects.create(
            document=doc, confidence_score=0.7, business_overview='We build tools.',
            financial_summary=financial_summary, risk_report='Risk one.', valuation_summary='Summary.',
            valuation_low=low, valuation_high=high)
        self.client.force_login(user)
        return self.client.get(reverse('zelda_api:document_valuation', args=[doc.id])).json()

    def test_report_without_a_range_says_so_before_the_unlock(self):
        data = self.preview(None, None)
        self.assertEqual(data['valuation_tier'], 'preview')
        self.assertFalse(data['range_available'])
        self.assertEqual(data['no_range_note'], NO_RANGE_PREVIEW)
        self.assertNotIn('Estimated valuation range', data['unlock_includes'])
        self.assertIn('no numeric range', data['unlock_includes'][0])
        self.assertEqual(data['range_disclosure'], VALUATION_RANGE_DISCLOSURE)
        self.assertNotIn('valuation_low', data)

    def test_report_with_a_range_keeps_the_range_teaser_without_revealing_it(self):
        data = self.preview(1_000_000, 2_000_000)
        self.assertTrue(data['range_available'])
        self.assertEqual(data['no_range_note'], '')
        self.assertIn('Estimated valuation range', data['unlock_includes'])
        self.assertNotIn('valuation_low', data)
        self.assertNotIn('1000000', str(data))

    def test_rejected_statement_discloses_limited_report_before_paid_unlock(self):
        from .disclaimers import UNVERIFIED_STATEMENT_SUMMARY, VALUATION_REJECTED_TABLE_NOTICE

        data = self.preview(None, None, financial_summary=UNVERIFIED_STATEMENT_SUMMARY)
        self.assertEqual(data['valuation_warning'], VALUATION_REJECTED_TABLE_NOTICE)
        self.assertFalse(data['range_available'])
        self.assertEqual(data['unlock_includes'], ['What evidence is missing'])

    def full_report(self, summary):
        from matchmaking.models import InvestorApplication
        user = User.objects.create_user(f'range_full_{abs(hash(summary))}', password='x')
        InvestorApplication.objects.create(user=user, is_premium=True)
        doc = DocumentSource.objects.create(
            filename='filing.pdf', source_entity='Test Co', document_type='business_valuation',
            uploaded_by=user, status='analyzed', total_pages=12, valuation_tier='full')
        BusinessValuationReport.objects.create(
            document=doc, confidence_score=0.7, business_overview='We build tools.', financial_summary='Verified.',
            risk_report='Risk one.', valuation_summary=summary, valuation_low=1_000_000, valuation_high=2_000_000)
        self.client.force_login(user)
        return self.client.get(reverse('zelda_api:document_valuation', args=[doc.id])).json()

    def test_computed_range_is_labelled_enterprise_value(self):
        from .valuation_gate import EV_SUMMARY_PREFIX
        data = self.full_report(f'{EV_SUMMARY_PREFIX} for Test Co: $1 million to $2 million.')
        self.assertEqual(data['valuation_basis_label'], 'Estimated enterprise value (EV/Revenue)')
        older = self.full_report('Applied a revenue multiple.')  # a range saved before the gate
        self.assertEqual(older['valuation_basis_label'], '')

    def test_viewer_without_source_text_access_gets_evidence_marked_unavailable_not_403(self):
        from matchmaking.models import InvestorApplication
        from unittest import mock
        from .authorization import Authorization
        from .vector_models import DocumentChunk, IntelligenceInsight
        user = User.objects.create_user('range_unavailable_viewer', password='x')
        InvestorApplication.objects.create(user=user, is_premium=True)
        doc = DocumentSource.objects.create(
            filename='filing.pdf', source_entity='Test Co', document_type='business_valuation',
            uploaded_by=user, status='analyzed', total_pages=12, valuation_tier='full')
        BusinessValuationReport.objects.create(
            document=doc, confidence_score=0.7, business_overview='We build tools.', financial_summary='Verified.',
            risk_report='Risk one.', valuation_summary='Summary.')
        chunk = DocumentChunk.objects.create(document=doc, chunk_index=0, page_number=3,
                                             raw_text='In 2026 the Company raised $25 million in a Series B.',
                                             token_count=12)
        insight = IntelligenceInsight.objects.create(document=doc, category='Funding', confidence_score=90,
                                                     insight_text='raised $25 million in a Series B')
        insight.source_chunks.set([chunk])
        self.client.force_login(user)
        url = reverse('zelda_api:document_valuation', args=[doc.id])
        readable = self.client.get(url).json()  # positive control
        self.assertEqual((readable['unavailable_evidence'], readable['financial_completeness']['disclosed']), ([], 1))
        with mock.patch.object(Authorization, 'text_permitted', return_value=False):
            response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['unavailable_evidence'], ['Raise amount'])
        self.assertEqual(data['financial_completeness']['disclosed'], 0)
        report_page = (TEMPLATES / 'zelda_valuation_report.html').read_text(encoding='utf-8')
        self.assertIn('Source unavailable to you, not counted: ${escapeHtml(data.unavailable_evidence', report_page)

    def test_pages_showing_a_stored_range_use_its_label(self):
        report_page = (TEMPLATES / 'zelda_valuation_report.html').read_text(encoding='utf-8')
        self.assertIn("data.valuation_basis_label || 'Estimated Valuation Range'", report_page)
        dashboard = (TEMPLATES / 'matchmaking' / 'seller_dashboard.html').read_text(encoding='utf-8')
        self.assertIn('suggested_valuation.range_basis_label', dashboard)
        self.assertIn('enterprise value, not an asking price for equity', dashboard)

    def test_preview_page_renders_the_branch_and_the_disclosure_beside_the_unlock(self):
        source = (TEMPLATES / 'zelda_valuation_report.html').read_text(encoding='utf-8')
        preview = source[source.index('function renderPreview'):]
        preview = preview[:preview.index('create_valuation_purchase_checkout_session')]
        self.assertIn('data.range_available', preview)
        self.assertIn('data.no_range_note', preview)
        self.assertIn('data.range_disclosure', preview)
