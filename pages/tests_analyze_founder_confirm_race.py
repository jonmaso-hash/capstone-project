"""
Two analyze-founder confirms that overlap must not do the paid work twice.

confirm_analyze_founder_profile checks "is there a usable deck document yet"
and "does the investor have a credit" before extracting the deck's text, which
is slow. Before this fix a second confirm arriving during that extraction
passed both checks too, so the founder got two documents, two credit charges
and two pipeline runs, and an investor on their last credit could spend it twice.

Each test runs the second confirm to completion from inside the first one's
text extraction -- after the first has passed its early checks -- which is
exactly the interleaving that produced the duplicates.
"""
import tempfile
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from zelda_api.models import AnalysisCreditCharge
from zelda_api.quotas import credits_used
from zelda_api.vector_models import DocumentSource

User = get_user_model()
DECK_TEXT = ('Some deck text about our SaaS product and revenue.', 5)


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class OverlappingConfirmTests(TestCase):

    def setUp(self):
        media = tempfile.TemporaryDirectory()
        self.addCleanup(media.cleanup)
        media_settings = override_settings(MEDIA_ROOT=media.name)
        media_settings.enable()
        self.addCleanup(media_settings.disable)
        self.pipeline = mock.Mock()
        for patcher in (
            mock.patch('zelda_api.tasks.process_document_pipeline.delay', new=self.pipeline),
            mock.patch('zelda_api.entity_verification.request_identity_check', new=mock.Mock()),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def _founder(self, name):
        from matchmaking.models import Application
        user = User.objects.create_user(name, password='x')
        Application.objects.create(
            user=user, company_name=f'{name} Co',
            pitch_deck=SimpleUploadedFile('deck.pdf', b'fake pdf bytes', content_type='application/pdf'),
        )
        return user

    def _investor(self, name, credits_already_used=0):
        from matchmaking.models import InvestorApplication
        user = User.objects.create_user(name, password='x')
        InvestorApplication.objects.create(user=user)
        for i in range(credits_already_used):
            DocumentSource.objects.create(
                filename=f'own{i}.pdf', source_entity='Own', uploaded_by=user, document_type='other',
            )
        return user

    def _confirm(self, investor, founder):
        client = Client()
        client.force_login(investor)
        return lambda: client.post(reverse('zelda_api:analyze_founder_confirm', args=[founder.username]))

    def _overlap(self, first, second):
        """Run `first`; while its deck text is being extracted, run `second` to completion."""
        inner = {'started': False}

        def extract(*args, **kwargs):
            if not inner['started']:
                inner['started'] = True
                inner['response'] = second()
            return DECK_TEXT

        with mock.patch('zelda_api.utils._extract_pdf_text', side_effect=extract):
            outer = first()
        return outer, inner['response']

    def _decks(self, founder):
        return DocumentSource.objects.filter(uploaded_by=founder, document_type='pitch_deck')

    def test_two_investors_confirming_one_founder_create_one_analysis(self):
        founder = self._founder('race_founder')
        first, second = self._investor('race_inv_a'), self._investor('race_inv_b')

        outer, inner = self._overlap(self._confirm(first, founder), self._confirm(second, founder))

        self.assertEqual(inner.json()['status'], 'processing')
        self.assertEqual(outer.status_code, 200)
        self.assertEqual(outer.json()['status'], 'ready')
        self.assertEqual(outer.json()['document_id'], self._decks(founder).get().id)
        self.assertEqual(AnalysisCreditCharge.objects.filter(document__uploaded_by=founder).count(), 1)
        self.assertEqual(self.pipeline.call_count, 1)
        # Only the investor whose analysis was created is charged.
        self.assertEqual(credits_used(second), 1)
        self.assertEqual(credits_used(first), 0)

    def test_one_investor_double_submitting_is_charged_once(self):
        founder = self._founder('double_founder')
        investor = self._investor('double_inv')

        outer, inner = self._overlap(self._confirm(investor, founder), self._confirm(investor, founder))

        self.assertEqual(inner.json()['status'], 'processing')
        self.assertEqual(outer.json()['status'], 'ready')
        self.assertEqual(self._decks(founder).count(), 1)
        self.assertEqual(credits_used(investor), 1)
        self.assertEqual(self.pipeline.call_count, 1)

    def test_last_credit_cannot_be_spent_twice(self):
        investor = self._investor('last_credit_inv', credits_already_used=2)  # 1 of 3 free credits left
        founder_a, founder_b = self._founder('last_credit_a'), self._founder('last_credit_b')

        outer, inner = self._overlap(self._confirm(investor, founder_a), self._confirm(investor, founder_b))

        self.assertEqual(inner.json()['status'], 'processing')
        self.assertEqual(outer.status_code, 402)
        self.assertFalse(self._decks(founder_a).exists())
        self.assertEqual(credits_used(investor), 3)
        self.assertEqual(self.pipeline.call_count, 1)

    def test_single_confirm_still_starts_and_charges_one_analysis(self):
        founder = self._founder('single_founder')
        investor = self._investor('single_inv')

        with mock.patch('zelda_api.utils._extract_pdf_text', return_value=DECK_TEXT):
            response = self._confirm(investor, founder)()

        self.assertEqual(response.json()['status'], 'processing')
        self.assertEqual(self._decks(founder).count(), 1)
        self.assertEqual(credits_used(investor), 1)
        self.assertEqual(self.pipeline.call_count, 1)

    def test_sequential_confirms_for_different_founders_each_charge(self):
        investor = self._investor('seq_inv')
        for name in ('seq_a', 'seq_b'):
            with mock.patch('zelda_api.utils._extract_pdf_text', return_value=DECK_TEXT):
                self.assertEqual(self._confirm(investor, self._founder(name))()
                                 .json()['status'], 'processing')
        self.assertEqual(credits_used(investor), 2)
        self.assertEqual(self.pipeline.call_count, 2)
