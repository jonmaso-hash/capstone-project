"""
A deck written in prose, not "Label: value" lines (IC Memo QA deck D, Brindle Bay; order 0a7ffdfa).

The three earlier QA decks state each figure on its own labelled line. Brindle Bay states the same
kinds of fact in first-person sentences under plain-English slide titles ("Why we exist", "What we
built", "Where we are"). Read at 8897dda, ten records came out of ten slides:

  * "Net revenue for the same quarter was $410,000." became "$410,000." and "Net revenue for calendar
    2025 was $1.1 million" became "$1.1 million" -- the memo said neither revenue figure was dated;
  * "Who we are: Dr. Imani Okoro, founder and CEO, ..." was split at "Dr." and the memo said no name
    was stated for the founder;
  * nothing was read from the problem slide, the 18% commission, gross bookings, students served, the
    two signed contracts, the 31 employees or the use of proceeds, and the memo called each of them
    not disclosed;
  * "1,340 tutors were active on the platform" and the use of proceeds were filed as the Product.

CHUNKS is the stored chunk text of that QA document, verbatim. The expectations are the answer key
written before the deck was generated (scratchpad decks/answer_key_brindle.md).
"""
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase

from .intelligence_pipeline import ZeldaIntelligencePipelineV2

CHUNKS = (
    (0, 1, 'Brindle Bay Tutoring, Inc.', 'Brindle Bay Tutoring, Inc.\nSeries A, December 2026\nPortland, Oregon. We started in 2023.\nBrindle Bay Tutoring | Fictional company for software QA testing, not an offer to sell securities Slide 1', 32),
    (1, 2, 'Why we exist', 'Why we exist\nFamilies in our pilot districts told us they wait an average of 19 days for a vetted\nmath tutor.\nBrindle Bay Tutoring | Fictional company for software QA testing, not an offer to sell securities Slide 2', 40),
    (2, 3, 'What we built', 'What we built\nA marketplace that matches K-12 students with background-checked tutors for live\nonline sessions.\nWe take an 18% commission on every booked session.\nBrindle Bay Tutoring | Fictional company for software QA testing, not an offer to sell securities Slide 3', 43),
    (3, 4, 'Where we are', 'Where we are\nGross bookings reached $2.4 million in Q3 2026 (July through September).\nNet revenue for the same quarter was $410,000.\n1,340 tutors were active on the platform as of October 1, 2026.\nWe have served 9,800 students since launch.\nBrindle Bay Tutoring | Fictional company for software QA testing, not an offer to sell securities Slide 4', 59),
    (4, 5, 'Last year', 'Last year\nNet revenue for calendar 2025 was $1.1 million.\nBrindle Bay Tutoring | Fictional company for software QA testing, not an offer to sell securities Slide 5', 28),
    (5, 6, 'Who we are', 'Who we are\nDr. Imani Okoro, founder and CEO, former district math coordinator.\nTomás Reyna, head of operations.\nWe employ 31 people full time.\nBrindle Bay Tutoring | Fictional company for software QA testing, not an offer to sell securities Slide 6', 42),
    (6, 7, 'Districts', 'Districts\nWe signed our first two school-district contracts in 2026.\nOur goal is 40 district contracts by June 2028.\nBrindle Bay Tutoring | Fictional company for software QA testing, not an offer to sell securities Slide 7', 37),
    (7, 8, 'What this deck leaves out', 'What this deck leaves out\nThis deck does not include our current cash balance or monthly burn.\nTutor retention and student cohort data are not included in this deck.\nBrindle Bay Tutoring | Fictional company for software QA testing, not an offer to sell securities Slide 8', 47),
    (8, 9, 'Funding so far', 'Funding so far\n$2.0 million seed in 2025, led by Cedar Hollow Angels.\nBrindle Bay Tutoring | Fictional company for software QA testing, not an offer to sell securities Slide 9', 31),
    (9, 10, 'The raise', 'The raise\nWe are raising $5 million in a Series A. Terms will be set with the lead investor.\nAbout half of the round will go to district sales; the rest to tutor recruiting and\nproduct.\nBrindle Bay Tutoring | Fictional company for software QA testing, not an offer to sell securities Slide 10', 54),

)


class ProseDeckEvidenceTests(TestCase):
    """Every answer-key sentence becomes one record, whole, under its own kind and slide."""

    @classmethod
    def setUpTestData(cls):
        from zelda_api import truth_delta_tasks
        from zelda_api.vector_models import DocumentChunk, DocumentSource
        cls.user = get_user_model().objects.create_user('brindle_owner', password='x')
        cls.doc = DocumentSource.objects.create(
            filename='brindle_bay.pdf', source_entity='Brindle Bay Tutoring, Inc.',
            uploaded_by=cls.user, document_type='pitch_deck', status='analyzing')
        for index, page, title, text, tokens in CHUNKS:
            DocumentChunk.objects.create(document=cls.doc, chunk_index=index, page_number=page,
                                         section_title=title, raw_text=text, token_count=tokens)
        pipeline = ZeldaIntelligencePipelineV2()
        pipeline.used_chunks = set()
        pipeline._analyze_document(cls.doc, '')
        with mock.patch.object(truth_delta_tasks.verify_document_truth_delta, 'delay'):
            truth_delta_tasks.extract_claims_from_insights(cls.doc.id)

    def records(self):
        return [(i.category, i.insight_text, sorted(i.source_chunks.values_list('page_number', flat=True)))
                for i in self.doc.insights.all()]

    def assertRecord(self, category, text, page):
        self.assertIn((category, text, [page]), self.records())

    def test_team_names_and_roles_are_whole(self):
        self.assertRecord('Team', 'Dr. Imani Okoro, founder and CEO, former district math coordinator', 6)
        self.assertRecord('Team', 'Tomás Reyna, head of operations', 6)
        self.assertRecord('Team', 'We employ 31 people full time', 6)

    def test_problem_and_product_slides_are_read_from_their_titles(self):
        self.assertRecord('Problem', 'Families in our pilot districts told us they wait an average of 19 days '
                                     'for a vetted math tutor', 2)
        self.assertRecord('Product', 'A marketplace that matches K-12 students with background-checked tutors '
                                     'for live online sessions', 3)

    def test_the_commission_is_pricing_never_revenue(self):
        self.assertRecord('Revenue', 'We take an 18% commission on every booked session', 3)
        self.assertFalse(self.doc.claimed_datapoints.filter(claimed_value__icontains='commission').exists())

    def test_both_net_revenue_figures_keep_their_subject_and_period(self):
        self.assertRecord('Revenue', 'Net revenue for the same quarter was $410,000.', 4)
        self.assertRecord('Revenue', 'Net revenue for calendar 2025 was $1.1 million', 5)
        annual = self.doc.claimed_datapoints.get(claimed_value__contains='calendar 2025')
        self.assertEqual(annual.category, 'revenue')
        self.assertEqual(str(annual.period_end), '2025-12-31')

    def test_gross_bookings_stay_apart_from_revenue_with_the_quarter_they_name(self):
        self.assertRecord('Bookings', 'Gross bookings reached $2.4 million in Q3 2026 (July through September). '
                                      'Net revenue for the same quarter was $410,000.', 4)
        revenue = [c.claimed_value for c in self.doc.claimed_datapoints.filter(category='revenue')]
        self.assertFalse([v for v in revenue if '2.4 million' in v], revenue)

    def test_students_tutors_contracts_and_the_target_are_four_kinds(self):
        self.assertRecord('Reach', 'We have served 9,800 students since launch', 4)
        self.assertRecord('Supply', '1,340 tutors were active on the platform as of October 1, 2026.', 4)
        self.assertRecord('Contracts', 'We signed our first two school-district contracts in 2026.', 7)
        self.assertRecord('Targets', 'Our goal is 40 district contracts by June 2028.', 7)
        self.assertFalse(self.doc.claimed_datapoints.filter(category__in=('customers', 'usage')).exists())
        self.assertFalse([r for r in self.records() if r[0] == 'Product' and 'tutors were active' in r[1]])

    def test_use_of_proceeds_and_the_deck_s_own_gaps(self):
        self.assertRecord('Funding', 'About half of the round will go to district sales; the rest to tutor '
                                     'recruiting and product', 10)
        self.assertRecord('Disclosure gaps', 'This deck does not include our current cash balance or monthly burn', 8)
        self.assertRecord('Disclosure gaps', 'Tutor retention and student cohort data are not included in this deck', 8)

    def test_only_the_checkable_figures_become_claims(self):
        self.assertEqual(sorted((c.category, c.claimed_value) for c in self.doc.claimed_datapoints.all()), [
            ('employees', 'We employ 31 people full time'),
            ('revenue', 'Net revenue for calendar 2025 was $1.1 million'),
            ('revenue', 'Net revenue for the same quarter was $410,000.'),
        ])

    def test_the_readiness_rubric_credits_what_the_deck_states(self):
        from zelda_api.grounded_context import GroundedContext
        from zelda_api.memo_readiness import calculate
        from zelda_api.principal import ORIGIN_TASK, Principal
        context = GroundedContext.build(Principal.for_user(self.user, ORIGIN_TASK, 'test'), self.doc)
        lines = {line.label: line for line in calculate(context).lines}
        for label in ('Problem stated', 'Product described', 'Founder or team named', 'Business model stated',
                      'Use of funds', 'Revenue figure'):
            self.assertTrue(lines[label].met, label)


class DeckCoverageTests(TestCase):
    """Whether "not disclosed" may stand: every content sentence held by a record, or not."""

    def test_brindle_bay_as_read_at_8897dda_was_not_covered(self):
        from .deck_coverage import uncovered_sentences
        texts = [chunk[3] for chunk in CHUNKS]
        records_8897dda = ['$410,000.', '$1.1 million', '$2.0 million seed in 2025, led by Cedar Hollow Angels',
                           'raising $5 million in a Series A']
        missing = uncovered_sentences(texts, records_8897dda)
        self.assertIn('We take an 18% commission on every booked session', missing)
        self.assertIn('Net revenue for the same quarter was $410,000.', missing)

    def test_every_answer_key_sentence_is_now_held_by_a_record(self):
        from .deck_coverage import uncovered_sentences
        from .vector_models import DocumentSource, DocumentChunk
        user = get_user_model().objects.create_user('brindle_cov', password='x')
        doc = DocumentSource.objects.create(filename='brindle_bay.pdf', source_entity='Brindle Bay Tutoring, Inc.',
                                            uploaded_by=user, document_type='pitch_deck', status='analyzing')
        for index, page, title, text, tokens in CHUNKS:
            DocumentChunk.objects.create(document=doc, chunk_index=index, page_number=page, section_title=title,
                                         raw_text=text, token_count=tokens)
        pipeline = ZeldaIntelligencePipelineV2()
        pipeline.used_chunks = set()
        pipeline._analyze_document(doc, '')
        missing = uncovered_sentences([c[3] for c in CHUNKS], doc.insights.values_list('insight_text', flat=True))
        # Only the title slide and the raise's terms line are left: nothing the answer key asks for.
        title = CHUNKS[0][3]
        self.assertTrue(missing, 'the title slide is never a record, so coverage stays incomplete')
        doc.refresh_from_db()
        self.assertEqual(doc.extraction_uncovered_sentences, len(missing))   # stored at ingest as a count
        self.assertEqual([m for m in missing if m not in title and m != 'Terms will be set with the lead investor'],
                         [], missing)
