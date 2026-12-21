"""
A sparse deck that states traction and financials in words, not figures (IC Memo QA deck C, Fernway Soil Sensors;
order 73ada1ef).

Read at 8e304db (and still at 3b9723d), slides 4 and 7 kept no record of three lines:

  * "Strong interest from growers and vineyard managers" and "Waitlist growing every month": the company's own
    claim of interest, with no figure. The memo could only call traction unquantified, or say nothing;
  * "Financial projections available on request": the deck says projections exist and can be had, and the memo
    said no projections were provided.

The interest lines are kept as the company's unquantified claim (category Interest), never as a customer count or
any other claim; the projections line is kept as an availability note (category Available on request), which
discloses none of the projections' figures. CHUNKS is the stored chunk text of that QA document, verbatim.
"""
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase

from .intelligence_pipeline import ZeldaIntelligencePipelineV2

FOOTER = 'Fictional company created for software QA. Not a real offering.'
CHUNKS = (
    (0, 1, 'Fernway Soil Sensors — Seed Deck', 'Fernway Soil Sensors — Seed Deck\nLow-cost wireless soil-moisture '
     f'sensors for vineyards\nBased in Paso Robles, California. Founded 2025\nFictional company created for software QA '
     f'testing\n{FOOTER} Slide 1', 38),
    (1, 2, 'Problem', 'Problem\nGrowers overwater because they cannot see moisture at root depth across every\nblock\n'
     f'Water costs and drought restrictions are rising\n{FOOTER} Slide 2', 33),
    (2, 3, 'Solution', 'Solution\nSolar-powered sensor stakes that report soil moisture every 15 minutes to a phone\napp\n'
     f'Target hardware cost under $40 per sensor\n{FOOTER} Slide 3', 34),
    (3, 4, 'Traction', 'Traction\nPilots with three vineyards in San Luis Obispo County\nStrong interest from growers and '
     f'vineyard managers\nWaitlist growing every month\n{FOOTER} Slide 4', 33),
    (4, 5, 'Market', f'Market\nAgtech is a multi-billion-dollar market\nVineyards are our beachhead\n{FOOTER} Slide 5', 22),
    (5, 6, 'Team', 'Team\nPriya Nandakumar, Founder & CEO — agricultural engineer\nSupported by experienced advisors\n'
     f'{FOOTER} Slide 6', 25),
    (6, 7, 'Financials', f'Financials\nFinancial projections available on request\n{FOOTER} Slide 7', 18),
    (7, 8, 'The Ask', f'The Ask\nWe are raising a seed round to scale manufacturing and sales\n{FOOTER} Slide 8', 25),
)


def analyse(chunks, name='fernway'):
    from zelda_api import truth_delta_tasks
    from zelda_api.vector_models import DocumentChunk, DocumentSource
    user = get_user_model().objects.create_user(f'{name}_owner', password='x')
    doc = DocumentSource.objects.create(filename=f'{name}.pdf', source_entity='Fernway Soil Sensors',
                                        uploaded_by=user, document_type='pitch_deck', status='analyzing')
    for index, page, title, text, tokens in chunks:
        DocumentChunk.objects.create(document=doc, chunk_index=index, page_number=page, section_title=title,
                                     raw_text=text, token_count=tokens)
    pipeline = ZeldaIntelligencePipelineV2()
    pipeline.used_chunks = set()
    pipeline._analyze_document(doc, '')
    with mock.patch.object(truth_delta_tasks.verify_document_truth_delta, 'delay'):
        truth_delta_tasks.extract_claims_from_insights(doc.id)
    return doc


def records(doc):
    return [(i.category, i.insight_text, sorted(i.source_chunks.values_list('page_number', flat=True)))
            for i in doc.insights.all()]


class SparseDeckEvidenceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.doc = analyse(CHUNKS)

    def test_the_interest_lines_are_the_company_s_unquantified_claim(self):
        self.assertIn(('Interest', 'Strong interest from growers and vineyard managers', [4]), records(self.doc))
        self.assertIn(('Interest', 'Waitlist growing every month', [4]), records(self.doc))

    def test_the_projections_line_is_an_availability_note(self):
        self.assertIn(('Available on request', 'Financial projections available on request', [7]), records(self.doc))
        self.assertFalse([r for r in records(self.doc) if r[0] == 'Targets'])

    def test_neither_becomes_a_claim_or_a_count(self):
        self.assertFalse(self.doc.claimed_datapoints.exists())
        traction = [r for r in records(self.doc) if r[0] == 'Traction']
        self.assertEqual(traction, [('Traction', 'Pilots with three vineyards in San Luis Obispo County', [4])])

    def test_the_other_records_are_unchanged(self):
        self.assertEqual(sorted(r for r in records(self.doc) if r[0] not in ('Interest', 'Available on request')), sorted([
            ('Problem', 'Growers overwater because they cannot see moisture at root depth across every block', [2]),
            ('Market', 'Agtech is a multi-billion-dollar market', [5]),
            ('Team', 'Priya Nandakumar, Founder & CEO — agricultural engineer', [6]),
            ('Product', 'Solar-powered sensor stakes that report soil moisture every 15 minutes to a phone app', [3]),
            ('Product', 'Target hardware cost under $40 per sensor', [3]),
            ('Traction', 'Pilots with three vineyards in San Luis Obispo County', [4]),
            ('Funding', 'The Ask: We are raising a seed round to scale manufacturing and sales', [8]),
        ]))


class InterestRuleTests(TestCase):
    """The rules alone: what they take and what they leave."""

    def setUp(self):
        self.p = ZeldaIntelligencePipelineV2.__new__(ZeldaIntelligencePipelineV2)

    def test_unquantified_interest_is_kept_and_a_figure_is_left_to_the_figure_rules(self):
        for sentence in ('Waitlist growing every month', 'Strong interest from growers and vineyard managers',
                         'Signed letters of intent from regional distributors', 'Growing inbound demand from clinics'):
            self.assertEqual(self.p._prose_metric(sentence), 'interest', sentence)
        for sentence in ('2,000 growers on our waitlist', 'Three LOIs signed in 2026', 'Water costs are rising',
                         'We have strong opinions about irrigation'):
            self.assertNotEqual(self.p._prose_metric(sentence), 'interest', sentence)

    def test_on_request_needs_a_document(self):
        for sentence in ('Financial projections available on request', 'Audited financials provided upon request',
                         'Data room available on request'):
            self.assertEqual(self.p._prose_metric(sentence), 'on_request', sentence)
        for sentence in ('Demos available on request', 'Projected revenue of $2M by 2027',
                         'Our goal is 40 district contracts by June 2028'):
            self.assertNotEqual(self.p._prose_metric(sentence), 'on_request', sentence)
