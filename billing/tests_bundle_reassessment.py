"""The bundle adds a decision, not a payment-based score boost."""
import copy
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.test import Client, SimpleTestCase, TestCase, override_settings, tag
from django.urls import reverse
from django.utils import timezone

from matchmaking.match_components import evaluate_deal_match, evaluate_venture_match
from matchmaking.models import Application, BuyerApplication, InvestorApplication, SellerApplication
from matchmaking.tests import _mock_embedding_generation
from zelda_api.principal import Principal, ORIGIN_TASK
from zelda_api.truth_delta_models import ClaimedDatapoint, TruthDeltaReport, TRUTH_DELTA_SEMANTICS
from zelda_api.vector_models import DocumentSource

from .models import BundleReassessment, ZeldaOrder
from .reassessment import _semantic_inputs, evidence_for, fingerprint, prepare, private_alignment, proposed_result
from .tasks import prepare_bundle_reassessment
from .zelda_catalog import PRODUCTS, REPORTS, role_catalog


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class BundleReassessmentFixtures(TestCase):
    def setUp(self):
        _mock_embedding_generation(self)
        self.owner = get_user_model().objects.create_user('bundle_founder', password='x')
        self.other = get_user_model().objects.create_user('other_founder', password='x')
        self.inv_user = get_user_model().objects.create_user('bundle_investor', password='x')
        self.founder = Application.objects.create(
            user=self.owner, founder_name='Founder', email='founder@example.invalid',
            company_name='Example Co', sector='Software', stage='Seed', description='Software',
            is_private=False, is_premium=True)
        self.investor = InvestorApplication.objects.create(
            user=self.inv_user, full_name='Investor', email='investor@example.invalid',
            company_name='Example Ventures', investment_focus='Software, recurring revenue, customers',
            investment_stage='Seed', is_private=False)
        # Adjacent sector but no embedding: a relevant new semantic component
        # can improve ordering without inventing a second independent source.
        self.focus = [1.0] + [0.0] * 383
        InvestorApplication.objects.filter(pk=self.investor.pk).update(focus_vector=self.focus)
        self.investor.refresh_from_db()
        self.source = DocumentSource.objects.create(uploaded_by=self.owner, source_entity='Example Co',
            filename='evidence.txt', raw_text_full='Company evidence', is_product_input=True, is_external_subject=True)
        self.document = DocumentSource.objects.create(uploaded_by=self.owner, source_entity='Example Co',
            filename='evidence.txt', raw_text_full='Company evidence', status='analyzed', is_external_subject=True)
        self.order = ZeldaOrder.objects.create(user=self.owner, source_document=self.source,
            analysis_document=self.document, product='complete_bundle', reports=list(REPORTS),
            status='ready', amount=4999, paid_at=timezone.now(), finished_at=timezone.now())
        self.record = BundleReassessment.objects.create(order=self.order, founder=self.founder, investor=self.investor)
        self.principal = Principal.for_user(self.owner, ORIGIN_TASK, 'bundle test')
        self.client.force_login(self.owner)

    def url(self, name='bundle_reassessment_detail'):
        args = [self.order.pk] if name in ('bundle_reassessment', 'bundle_reassessment_create') else [self.order.pk, self.record.pk]
        return reverse('billing:' + name, args=args)

    def claim(self, category='customers', *, supported=True, contradicted=False, period='annual', value=100):
        claim = ClaimedDatapoint.objects.create(document=self.document, category=category,
            claimed_value=f'{value} {category}', claimed_value_numeric=value,
            currency='USD', period_kind=period, period_fiscal_year=2025,
            ownership='named', page_number=2)
        observed = value * 10 if contradicted else value
        row = dict(category=category, claim_id=claim.pk, claimed_value=claim.claimed_value,
            claimed_value_numeric=value, observed_value=str(observed) if supported else None,
            observed_value_numeric=observed if supported else None, claim_raw_text=claim.claimed_value,
            claim_currency='USD', observed_currency='USD', observed_source='Independent company filing' if supported else None,
            claim_period_kind=period, observed_period_kind=period, claim_fiscal_year=2025,
            observed_fiscal_year=2025, observed_time_period='FY2025', observed_origin='sec_filing')
        row['observed_role'] = 'can_establish'
        report = TruthDeltaReport.objects.filter(document=self.document).first()
        if report:
            report.details['comparison'].append(row)
            report.save(update_fields=['details'])
        else:
            report = TruthDeltaReport.objects.create(document=self.document,
                engine_version=TRUTH_DELTA_SEMANTICS, details={'comparison': [row]})
        return claim, report

    def embedding(self, text):
        # Controlled arithmetic fixture, never a real-model quality claim.
        return ([0.0, 1.0] + [0.0] * 382) if text.endswith('Supported fact: ') else self.focus

    def ready(self):
        with patch('matchmaking.services.ai_engine.generate_profile_embedding', side_effect=self.embedding):
            digest, data = prepare(self.record, self.principal)
        self.record.input_fingerprint, self.record.snapshot, self.record.status = digest, data, 'preview'
        self.record.save()
        return data

    def decide(self, choice='apply', **kwargs):
        return self.client.post(self.url('bundle_reassessment_decide'), {
            'decision': choice, 'fingerprint': self.record.input_fingerprint, **kwargs})


class BundleReassessmentTests(BundleReassessmentFixtures):
    def test_benefit_only_in_bundle_and_prices_catalogs_unchanged(self):
        self.assertEqual(PRODUCTS['complete_bundle'][1], 4999)
        self.assertIn('exclusive free match reassessment', PRODUCTS['complete_bundle'][2])
        self.assertIn('$37.95', PRODUCTS['complete_bundle'][2])
        for key, product in PRODUCTS.items():
            if key != 'complete_bundle':
                self.assertNotIn('reassessment', product[2])
        self.assertNotIn('complete_bundle', {item['key'] for item in role_catalog(self.inv_user)})

    def test_individual_pack_unpaid_failed_and_processing_have_no_entitlement(self):
        for changes in ({'product': 'truth_delta'}, {'product': 'three_pack'}, {'paid_at': None},
                        {'status': 'failed'}, {'status': 'processing'}):
            with self.subTest(changes=changes):
                for key, value in changes.items():
                    setattr(self.order, key, value)
                self.order.save()
                self.assertEqual(self.client.get(self.url()).status_code, 403)
                self.assertEqual(self.client.post(self.url('bundle_reassessment_create'),
                    {'counterparty': self.investor.pk, 'confirm_subject': 'yes'}).status_code, 403)
                self.order.product, self.order.status, self.order.paid_at = 'complete_bundle', 'ready', timezone.now()
                self.order.save()

    def test_nonowners_including_staff_cannot_read_or_approve(self):
        self.claim()
        self.ready()
        for user in (self.other, self.inv_user):
            user.is_staff = True
            user.save(update_fields=['is_staff'])
            self.client.force_login(user)
            for name in ('bundle_reassessment', 'bundle_reassessment_detail'):
                self.assertEqual(self.client.get(self.url(name)).status_code, 404)
            self.assertEqual(self.decide().status_code, 404)
        self.record.refresh_from_db()
        self.assertEqual(self.record.status, 'preview')

    def test_external_company_is_not_attached_to_owner_profile(self):
        self.source.source_entity = 'Other Company'
        self.source.save(update_fields=['source_entity'])
        self.document.source_entity = 'Other Company'
        self.document.save(update_fields=['source_entity'])
        response = self.client.get(self.url('bundle_reassessment'))
        self.assertContains(response, 'does not match your own Founder or Seller profile')
        self.assertEqual(self.client.post(self.url('bundle_reassessment_create'),
            {'counterparty': self.investor.pk, 'confirm_subject': 'yes'}).status_code, 403)

    def test_preview_requires_confirmation_and_valid_counterparty(self):
        self.assertEqual(self.client.post(self.url('bundle_reassessment_create'),
            {'counterparty': self.investor.pk}).status_code, 403)
        for value in ('', 'bad', '999999'):
            self.assertEqual(self.client.post(self.url('bundle_reassessment_create'),
                {'counterparty': value, 'confirm_subject': 'yes'}).status_code, 404)

    def test_get_never_queues_or_applies_and_queue_is_idempotent(self):
        self.record.delete()
        with patch('billing.tasks.prepare_bundle_reassessment.delay') as task:
            self.assertEqual(self.client.get(self.url('bundle_reassessment')).status_code, 200)
            task.assert_not_called()
            for _ in range(2):
                with self.captureOnCommitCallbacks(execute=True):
                    response = self.client.post(self.url('bundle_reassessment_create'),
                        {'counterparty': self.investor.pk, 'confirm_subject': 'yes'})
                    self.assertEqual(response.status_code, 302)
            self.assertEqual(task.call_count, 1)
        self.assertEqual(BundleReassessment.objects.count(), 1)
        self.assertEqual(BundleReassessment.objects.get().status, 'queued')

    def test_csrf_and_impersonation_cannot_apply(self):
        self.claim()
        self.ready()
        browser = Client(enforce_csrf_checks=True)
        browser.force_login(self.owner)
        self.assertEqual(browser.post(self.url('bundle_reassessment_decide'), {'decision': 'apply'}).status_code, 403)
        self.other.is_staff = True
        self.other.save(update_fields=['is_staff'])
        session = self.client.session
        session['impersonator_id'] = self.other.pk
        session.save()
        self.assertEqual(self.client.post(self.url('bundle_reassessment_decide'),
            {'decision': 'apply', 'fingerprint': self.record.input_fingerprint},
            HTTP_ACCEPT='application/json').status_code, 403)

    def test_missing_evidence_preserves_original_and_calls_no_embedding(self):
        self.claim(supported=False)
        with patch('matchmaking.services.ai_engine.generate_profile_embedding') as embedding:
            _, data = prepare(self.record, self.principal)
        embedding.assert_not_called()
        self.assertEqual(data['original'], data['proposed'])
        self.assertFalse(data['used'])
        self.assertEqual(data['evidence'][0]['status'], 'INSUFFICIENT')

    def test_supported_relevant_evidence_improves_semantic_order_only_after_approval(self):
        self.claim()
        baseline = evaluate_venture_match(self.founder, self.investor)
        data = self.ready()
        self.assertGreater(data['proposed']['score'], data['original']['score'])
        self.assertEqual(data['original']['band'], data['proposed']['band'])
        self.assertTrue(data['used'])
        self.assertEqual(private_alignment(self.principal, self.founder, self.investor, baseline), (baseline, None))
        self.assertEqual(self.decide().status_code, 302)
        updated, record = private_alignment(self.principal, self.founder, self.investor, baseline)
        self.assertGreater(updated.score, baseline.score)
        self.assertEqual(record.pk, self.record.pk)
        # The unmodified contract and the counterparty's view remain original.
        self.assertEqual(evaluate_venture_match(self.founder, self.investor), baseline)
        self.assertEqual(private_alignment(Principal.for_user(self.inv_user, ORIGIN_TASK, 'counterparty'), self.founder, self.investor, baseline), (baseline, None))
        self.assertEqual(self.decide('keep').status_code, 302)
        self.assertEqual(private_alignment(self.principal, self.founder, self.investor, baseline), (baseline, None))

    def test_contextual_inputs_use_only_owner_context_and_supported_numeric_fact(self):
        self.founder.description = 'We manufacture modular conveyors for warehouses. ' * 10
        self.founder.save(update_fields=['description'])
        self.claim(category='revenue', value=1948001)
        self.claim(category='market_size', supported=False)
        evidence, _, _ = evidence_for(self.record, self.principal)
        control, candidates, context = _semantic_inputs(self.record, evidence)
        self.assertLessEqual(len(context), 100)
        self.assertIn('Profile context (self-reported): We manufacture', control)
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]['text'], control + 'Revenue: USD 1,948,001; annual FY2025.')
        self.assertNotIn('Independent company filing', candidates[0]['text'])
        self.assertNotIn('market', candidates[0]['text'])
        data = self.ready()
        self.assertEqual(data['semantic_comparison']['control_text'], control)
        self.assertContains(self.client.get(self.url()), 'self-reported')
        self.assertContains(self.client.get(self.url()), 'Context alone earns no increase.')

    def test_missing_business_context_leaves_alignment_unchanged_without_model_call(self):
        self.claim()
        Application.objects.filter(pk=self.founder.pk).update(description='  ')
        with patch('matchmaking.services.ai_engine.generate_profile_embedding') as embedding:
            _, data = prepare(self.record, self.principal)
        embedding.assert_not_called()
        self.assertFalse(data['used'])
        self.assertEqual(data['original'], data['proposed'])

    def test_decision_controls_name_the_current_state_and_restore_action(self):
        from bs4 import BeautifulSoup
        self.claim()
        self.ready()

        def controls():
            response = self.client.get(self.url())
            form = BeautifulSoup(response.content, 'html.parser').select_one('form.report-actions')
            self.assertEqual(form.get('method'), 'post')
            self.assertIsNotNone(form.select_one('input[name=csrfmiddlewaretoken]'))
            self.assertEqual(form.select_one('input[name=fingerprint]')['value'], self.record.input_fingerprint)
            return response, [(button['value'], button.get_text(strip=True))
                              for button in form.select('button[name=decision]')]

        _, buttons = controls()
        self.assertEqual(buttons, [('apply', 'Apply update'), ('keep', 'Keep original alignment')])
        self.assertEqual(self.decide('apply').status_code, 302)
        response, buttons = controls()
        self.assertContains(response, 'This evidence-backed update is applied')
        self.assertEqual(buttons, [('keep', 'Restore original alignment')])
        self.assertEqual(self.decide('keep').status_code, 302)
        response, buttons = controls()
        self.assertContains(response, 'Your original alignment is retained.')
        self.assertEqual(buttons, [('apply', 'Apply update')])
        self.record.refresh_from_db()
        self.assertEqual(self.record.status, 'kept')
        self.assertIsNone(self.record.applied_at)
        self.assertEqual(len(self.record.history), 2)
        self.source.raw_text_full += ' changed'
        self.source.save(update_fields=['raw_text_full'])
        response = self.client.get(self.url())
        self.assertContains(response, 'historical')
        self.assertIsNone(BeautifulSoup(response.content, 'html.parser').select_one('form.report-actions'))
        self.assertEqual(self.decide('apply').status_code, 409)

    def test_profile_excerpt_is_marked_escaped_and_never_rewrites_saved_inputs(self):
        self.claim()
        for description, shortened in (
                ('We build robots.', False),
                ("We build <script>alert('x')</script> robotics for warehouses. " * 5, True)):
            with self.subTest(shortened=shortened):
                Application.objects.filter(pk=self.founder.pk).update(description=description)
                saved = copy.deepcopy(self.ready())
                digest = self.record.input_fingerprint
                for suffix in ('', '?download=1'):
                    response = self.client.get(self.url() + suffix)
                    self.assertContains(response, 'Business context excerpt used for the comparison')
                    self.assertEqual(response.context['context_truncated'], shortened)
                    self.assertEqual('aria-label="excerpt shortened"' in response.content.decode(), shortened)
                    if shortened:
                        self.assertContains(response, '&lt;script&gt;')
                        self.assertNotContains(response, "<script>alert('x')</script>")
                self.record.refresh_from_db()
                self.assertEqual(self.record.snapshot, saved)
                self.assertEqual(self.record.input_fingerprint, digest)
        # A historical snapshot cannot establish whether its original full
        # description was shortened; keep the excerpt label without guessing.
        Application.objects.filter(pk=self.founder.pk).update(description='Changed profile')
        response = self.client.get(self.url())
        self.assertContains(response, 'historical')
        self.assertContains(response, 'Business context excerpt used for the comparison')
        self.assertNotContains(response, 'aria-label="excerpt shortened"')

    def test_context_alone_or_a_worse_fact_earns_no_increase(self):
        self.claim()
        for enriched in (self.focus, [0.8, 0.6] + [0.0] * 382):
            def embed(text):
                return self.focus if text.endswith('Supported fact: ') else enriched
            with self.subTest(enriched=enriched[:2]), patch(
                    'matchmaking.services.ai_engine.generate_profile_embedding', side_effect=embed):
                _, data = prepare(self.record, self.principal)
            self.assertEqual(data['original'], data['proposed'])
            self.assertFalse(data['used'])

    def test_only_increment_above_context_and_original_is_credited(self):
        from dataclasses import replace
        from matchmaking.match_score import build_result
        self.claim()
        evidence, _, _ = evidence_for(self.record, self.principal)
        base = evaluate_venture_match(self.founder, self.investor)
        for original, control, enriched, expected in ((40, 70, 90, 60), (70, 40, 90, 90), (90, 40, 70, 90)):
            def vector(value):
                x = value / 100
                return [x, (1 - x*x)**0.5] + [0.0] * 382
            baseline = build_result([replace(s, value=original) if s.key == 'semantic' else s for s in base.signals])
            comparison = {'control_vector': vector(control), 'candidates': [
                {'ref': evidence[0]['ref'], 'vector': vector(enriched)}]}
            result, used = proposed_result(self.record, baseline, evidence, comparison)
            with self.subTest(original=original, control=control):
                self.assertAlmostEqual(next(s.value for s in result.signals if s.key == 'semantic'), expected)
                self.assertEqual(bool(used), expected > original)

    def test_conflicting_supported_periods_are_not_cherry_picked_and_duplicates_do_not_stack(self):
        self.claim(value=100)
        self.claim(value=100)
        evidence, _, _ = evidence_for(self.record, self.principal)
        self.assertEqual(len(_semantic_inputs(self.record, evidence)[1]), 1)
        self.claim(value=200)
        with patch('matchmaking.services.ai_engine.generate_profile_embedding') as embedding:
            _, data = prepare(self.record, self.principal)
        embedding.assert_not_called()
        self.assertEqual(data['original'], data['proposed'])
        self.assertFalse(data['used'])

    def test_same_value_in_different_periods_is_ambiguous(self):
        self.claim(value=100)
        _, report = self.claim(value=100)
        report.details['comparison'][1].update(observed_fiscal_year=2024, claim_fiscal_year=2024,
                                               observed_time_period='FY2024')
        report.save()
        evidence, _, _ = evidence_for(self.record, self.principal)
        self.assertEqual(_semantic_inputs(self.record, evidence)[1], [])

    def test_changed_algorithm_invalidates_legacy_approval_without_changing_history(self):
        self.claim()
        self.ready()
        self.decide()
        self.record.refresh_from_db()
        history = copy.deepcopy(self.record.history)
        baseline = evaluate_venture_match(self.founder, self.investor)
        with patch('billing.reassessment.VERSION', 'bundle-alignment.3'):
            self.assertEqual(self.decide().status_code, 409)
            self.assertEqual(private_alignment(self.principal, self.founder, self.investor, baseline), (baseline, None))
        self.record.refresh_from_db()
        self.assertEqual(self.record.status, 'applied')
        self.assertEqual(self.record.history, history)

    def test_unrelated_evidence_and_numeric_mandate_give_no_semantic_boost(self):
        self.claim(category='employees')
        with patch('matchmaking.services.ai_engine.generate_profile_embedding') as embedding:
            _, data = prepare(self.record, self.principal)
        embedding.assert_not_called()
        self.assertEqual(data['original'], data['proposed'])
        self.claim()
        self.investor.investment_focus = 'Software with at least 10000 customers'
        self.investor.save(update_fields=['investment_focus'])
        with patch('matchmaking.services.ai_engine.generate_profile_embedding') as embedding:
            _, data = prepare(self.record, self.principal)
        embedding.assert_not_called()
        self.assertEqual(data['original'], data['proposed'])

    def test_contradictions_are_shown_and_prevent_all_boosts(self):
        self.claim()
        self.claim(category='revenue', contradicted=True)
        data = self.ready()
        self.assertTrue(any(item['status'] == 'CONTRADICTED' for item in data['evidence']))
        self.assertEqual(data['original'], data['proposed'])
        self.assertContains(self.client.get(self.url()), 'Contradicted')
        baseline = evaluate_venture_match(self.founder, self.investor)
        self.assertEqual(proposed_result(self.record, baseline, data['evidence'], self.focus), (baseline, []))

    def test_old_semantics_wrong_claim_and_failed_verification_never_boost(self):
        claim, report = self.claim()
        for change in ('old', 'wrong_claim', 'failed', 'analysis_failed'):
            with self.subTest(change=change):
                report.engine_version = 'td.1' if change == 'old' else TRUTH_DELTA_SEMANTICS
                report.details['comparison'][0]['claim_id'] = claim.pk + 999 if change == 'wrong_claim' else claim.pk
                report.save()
                self.document.verification_failed_at = timezone.now() if change == 'failed' else None
                self.document.status = 'error' if change == 'analysis_failed' else 'analyzed'
                self.document.save(update_fields=['verification_failed_at', 'status'])
                data = self.ready()
                self.assertEqual(data['original'], data['proposed'])
                self.assertFalse(data['used'])

    def test_informational_observation_and_dissent_do_not_earn_a_boost(self):
        _, report = self.claim()
        report.details['comparison'][0]['observed_role'] = 'informational_only'
        report.save()
        data = self.ready()
        self.assertEqual(data['original'], data['proposed'])
        report.details['comparison'][0]['observed_role'] = 'can_establish'
        report.details['comparison'][0]['corroboration'] = [dict(
            source='Dissenting source', value_numeric=999, agrees=False, role='can_corroborate')]
        report.save()
        data = self.ready()
        self.assertTrue(data['evidence'][0]['contains_conflict'])
        self.assertEqual(data['original'], data['proposed'])
        self.assertContains(self.client.get(self.url()), 'Disagrees')

    def test_new_report_requires_fresh_approval_and_preserves_prior_snapshot(self):
        self.claim()
        old = self.ready()
        self.decide()
        TruthDeltaReport.objects.create(document=self.document, engine_version=TRUTH_DELTA_SEMANTICS,
            details={'comparison': []})
        self.assertEqual(self.decide().status_code, 409)
        with patch('billing.tasks.prepare_bundle_reassessment.delay') as task, self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(self.url('bundle_reassessment_create'),
                {'counterparty': self.investor.pk, 'confirm_subject': 'yes'})
        self.assertEqual(response.status_code, 302)
        task.assert_called_once()
        self.record.refresh_from_db()
        self.assertEqual(self.record.status, 'queued')
        self.assertIsNone(self.record.applied_at)
        self.assertEqual(self.record.history[0]['snapshot'], old)

    def test_unavailable_or_invalid_local_vectors_leave_alignment_unchanged(self):
        self.claim()
        for vector in ([], [float('nan')] * 384, [1, 0]):
            with self.subTest(vector_length=len(vector)):
                with patch('matchmaking.services.ai_engine.generate_profile_embedding', return_value=vector):
                    _, data = prepare(self.record, self.principal)
                self.assertEqual(data['original'], data['proposed'])
                self.assertIsNone(data['semantic_comparison'])

    def test_changed_profile_source_or_report_invalidates_preview_and_overlay(self):
        self.claim()
        self.ready()
        self.decide()
        baseline = evaluate_venture_match(self.founder, self.investor)
        self.source.raw_text_full += ' changed'
        self.source.save(update_fields=['raw_text_full'])
        self.assertEqual(self.decide().status_code, 409)
        self.assertContains(self.client.get(self.url()), 'historical')
        self.assertEqual(private_alignment(self.principal, self.founder, self.investor, baseline), (baseline, None))
        # Restoring text doesn't bypass a profile or report change.
        self.source.raw_text_full = 'Company evidence'
        self.source.save(update_fields=['raw_text_full'])
        InvestorApplication.objects.filter(pk=self.investor.pk).update(investment_focus='Different mandate')
        self.assertEqual(self.decide().status_code, 409)

    def test_private_or_inactive_counterparty_loses_access_and_overlay(self):
        self.claim()
        self.ready()
        self.decide()
        baseline = evaluate_venture_match(self.founder, self.investor)
        InvestorApplication.objects.filter(pk=self.investor.pk).update(is_private=True)
        self.assertEqual(self.client.get(self.url()).status_code, 403)
        self.assertEqual(private_alignment(self.principal, self.founder, self.investor, baseline), (baseline, None))
        InvestorApplication.objects.filter(pk=self.investor.pk).update(is_private=False)
        get_user_model().objects.filter(pk=self.inv_user.pk).update(is_active=False)
        self.assertEqual(self.client.get(self.url()).status_code, 403)

    def test_stale_browser_form_cannot_apply_a_different_preview(self):
        self.claim()
        self.ready()
        self.assertEqual(self.decide(fingerprint='stale').status_code, 409)
        self.assertEqual(self.client.get(self.url('bundle_reassessment_decide')).status_code, 405)
        self.assertEqual(self.decide('invalid').status_code, 400)

    def test_worker_saves_preview_without_applying_and_ignores_old_generation(self):
        self.claim()
        before = DocumentSource.objects.count(), TruthDeltaReport.objects.count(), ZeldaOrder.objects.count()
        with patch('matchmaking.services.ai_engine.generate_profile_embedding', side_effect=self.embedding):
            prepare_bundle_reassessment(self.record.pk, str(self.record.generation))
        self.record.refresh_from_db()
        self.assertEqual(self.record.status, 'preview')
        self.assertIsNone(self.record.applied_at)
        self.assertEqual(before, (DocumentSource.objects.count(), TruthDeltaReport.objects.count(), ZeldaOrder.objects.count()))
        with patch('billing.reassessment.prepare') as prepare_mock:
            prepare_bundle_reassessment(self.record.pk, '00000000-0000-0000-0000-000000000000')
        prepare_mock.assert_not_called()

    def test_worker_failure_is_retryable_and_never_updates_alignment(self):
        with patch('billing.reassessment.prepare', side_effect=RuntimeError('Local comparison unavailable')):
            prepare_bundle_reassessment(self.record.pk, str(self.record.generation))
        self.record.refresh_from_db()
        self.assertEqual(self.record.status, 'failed')
        self.assertContains(self.client.get(self.url()), 'could not finish')
        self.assertEqual(self.decide().status_code, 409)

    def test_html_exports_are_separate_escaped_complete_and_without_decision_forms(self):
        self.claim()
        self.ready()
        self.record.snapshot['gaps'].append('Last limitation <script>alert(1)</script>')
        self.record.save(update_fields=['snapshot'])
        response = self.client.get(self.url() + '?download=1')
        self.assertEqual(response.status_code, 200)
        self.assertIn('attachment;', response['Content-Disposition'])
        self.assertContains(response, '&lt;script&gt;alert(1)&lt;/script&gt;')
        self.assertNotContains(response, '<form')
        self.assertNotContains(response, 'csrfmiddlewaretoken')
        for internal in ('evidence_vector', 'control_vector', 'control_text', 'semantic_comparison'):
            self.assertNotContains(response, internal)
        self.assertNotContains(response, '33.33')
        report_url = reverse('billing:zelda_report', args=[self.order.pk, 'truth_delta'])
        report = self.client.get(report_url + '?download=1')
        self.assertEqual(report.status_code, 200)
        self.assertIn('zelda-truth-delta-', report['Content-Disposition'])
        self.assertContains(report, 'Truth Delta Report')
        self.assertContains(report, 'not investment advice')
        self.assertContains(self.client.get(report_url), 'Print / Save as PDF')

    def test_original_truth_delta_source_version_does_not_change_with_later_verification(self):
        _, report = self.claim()
        report.summary = 'Original saved evidence summary'
        report.save(update_fields=['summary'])
        self.ready()
        report.summary = 'Changed after the preview'
        report.save(update_fields=['summary'])
        url = reverse('billing:bundle_reassessment_original', args=[self.order.pk, self.record.pk])
        response = self.client.get(url + '?download=1')
        self.assertContains(response, 'Original saved evidence summary')
        self.assertNotContains(response, 'Changed after the preview')
        self.assertIn('attachment;', response['Content-Disposition'])
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_print_and_download_keep_evidence_in_order_with_readable_coverage(self):
        self.claim(category='revenue', value=1948000)
        self.claim(category='market_size', supported=False)
        self.ready()
        for suffix in ('', '?download=1'):
            response = self.client.get(self.url() + suffix)
            html = response.content.decode()
            self.assertContains(response, '1,948,000 USD')
            self.assertContains(response, 'Establishing source')
            self.assertContains(response, 'Total Addressable Market Size')
            self.assertNotContains(response, 'Market_Size')
            self.assertNotContains(response, '1948000.0 USD')
            self.assertNotContains(response, 'No revenue statement was extracted')
            self.assertContains(response, 'The saved analysis has no revenue section summary.')
            self.assertContains(response, 'They do not determine whether the individual claims above are supported.')
            self.assertEqual(html.count('Used in this proposed alignment update.'), 1)
            self.assertLess(html.index('C2'), html.index('Document-section coverage and limitations'))
            self.assertContains(response, 'display: block !important')
            self.assertContains(response, 'body.d-flex')
            self.assertContains(response, '.skip-link')
            self.assertContains(response, 'card evidence-finding')

    def test_seller_annual_revenue_comparison_and_currency_period_controls(self):
        seller_user = get_user_model().objects.create_user('bundle_seller')
        buyer_user = get_user_model().objects.create_user('bundle_buyer')
        seller = SellerApplication.objects.create(user=seller_user, seller_name='Seller',
            email='seller@example.invalid', company_name='Seller Co', industry='Manufacturing',
            description='A manufacturer', reporting_currency='USD')
        buyer = BuyerApplication.objects.create(user=buyer_user, full_name='Buyer',
            email='buyer@example.invalid', company_name='Buyer Co', acquisition_thesis='Manufacturing',
            reporting_currency='USD', target_revenue_min=50, target_revenue_max=150)
        # Pure computation control isolates the financial admission rules.
        record = BundleReassessment(order=self.order, seller=seller, buyer=buyer)
        self.claim(category='revenue')
        evidence, _, _ = evidence_for(self.record, self.principal)
        baseline = evaluate_deal_match(seller, buyer)
        revised, used = proposed_result(record, baseline, evidence)
        self.assertGreaterEqual(revised.band, baseline.band)
        self.assertGreater(revised.score, baseline.score)
        self.assertTrue(used)
        buyer.budget_min, buyer.budget_max = 1, 10
        seller.asking_price = 1000
        mismatched = evaluate_deal_match(seller, buyer)
        self.assertEqual(proposed_result(record, mismatched, evidence), (mismatched, []))
        buyer.budget_min, buyer.budget_max = None, None
        seller.asking_price = 0
        for changes in ({'observed_currency': 'EUR'}, {'observed_period_kind': 'quarterly'},
                        {'observed_fiscal_year': 2024}, {'observed_value_numeric': 999}):
            altered = copy.deepcopy(evidence)
            altered[0]['rows'][0].update(changes)
            self.assertEqual(proposed_result(record, baseline, altered), (baseline, []))

    def test_approval_is_visible_on_purchasers_dashboard_only(self):
        self.claim()
        self.ready()
        self.decide()
        response = self.client.get(reverse('matchmaking:founder_dashboard'))
        self.assertContains(response, 'Your applied evidence update')
        self.client.force_login(self.inv_user)
        response = self.client.get(reverse('matchmaking:investor_dashboard'))
        self.assertNotContains(response, 'Your applied evidence update')

    def test_seller_can_review_and_apply_a_supported_revenue_comparison(self):
        seller_user = get_user_model().objects.create_user('paid_seller')
        buyer_user = get_user_model().objects.create_user('paid_buyer')
        seller = SellerApplication.objects.create(user=seller_user, seller_name='Seller',
            email='seller@example.invalid', company_name='Seller Co', industry='Manufacturing',
            description='A manufacturer', reporting_currency='USD')
        buyer = BuyerApplication.objects.create(user=buyer_user, full_name='Buyer',
            email='buyer@example.invalid', company_name='Buyer Co', acquisition_thesis='Manufacturing',
            reporting_currency='USD', target_revenue_min=50, target_revenue_max=150)
        source = DocumentSource.objects.create(uploaded_by=seller_user, source_entity='Seller Co', filename='cim.txt')
        self.document = DocumentSource.objects.create(uploaded_by=seller_user, source_entity='Seller Co', filename='cim.txt', status='analyzed')
        self.order = ZeldaOrder.objects.create(user=seller_user, source_document=source, analysis_document=self.document,
            product='complete_bundle', reports=list(REPORTS), status='ready', amount=4999, paid_at=timezone.now())
        self.record = BundleReassessment.objects.create(order=self.order, seller=seller, buyer=buyer)
        self.principal = Principal.for_user(seller_user, ORIGIN_TASK, 'seller comparison')
        self.client.force_login(seller_user)
        self.claim(category='revenue')
        data = self.ready()
        self.assertEqual(data['original']['band'], 'NOTABLE')
        self.assertEqual(data['proposed']['band'], 'STRONG')
        self.assertContains(self.client.get(self.url()), 'Strong')
        self.assertEqual(self.decide().status_code, 302)
        result, record = private_alignment(self.principal, seller, buyer, evaluate_deal_match(seller, buyer))
        self.assertEqual(result.band.label, 'Strong')
        self.assertEqual(record.pk, self.record.pk)


@tag('real_model')
class FounderSemanticModelTests(BundleReassessmentFixtures):
    """Predeclared positive control: real pinned embeddings, synthetic verdicts.

    CI provisions the cache. A missing model fails loudly; it never skips or
    substitutes vectors. Local web-only environments must explicitly exclude
    this tag and report that limitation.
    """
    def test_supported_arr_can_improve_a_relevant_manufacturing_pair(self):
        from matchmaking.services.ai_engine import generate_profile_embedding, calculate_similarity
        description = 'We manufacture modular conveyors for warehouses.'
        focus = 'Manufacturing companies with annual recurring revenue and established customers'
        founder_vector = generate_profile_embedding(description)
        focus_vector = generate_profile_embedding(focus)
        self.assertEqual(len(founder_vector), 384, 'Provision the pinned offline model cache before this test.')
        self.assertEqual(len(focus_vector), 384)
        Application.objects.filter(pk=self.founder.pk).update(
            description=description, description_vector=founder_vector, sector='Manufacturing')
        InvestorApplication.objects.filter(pk=self.investor.pk).update(
            investment_focus=focus, focus_vector=focus_vector)
        self.claim(category='arr', value=2000000)
        digest, data = prepare(self.record, self.principal)
        comparison = data['semantic_comparison']
        self.assertIsNotNone(comparison)
        control = calculate_similarity(comparison['control_vector'], focus_vector)
        enriched = calculate_similarity(comparison['candidates'][0]['vector'], focus_vector)
        original_semantic = calculate_similarity(founder_vector, focus_vector)
        print('Founder real-model control: original=%0.4f context=%0.4f enriched=%0.4f original_score=%s proposed_score=%s' % (
            original_semantic, control, enriched, data['original']['score'], data['proposed']['score']))
        self.assertGreater(enriched, max(control, original_semantic))
        self.assertGreater(data['proposed']['score'], data['original']['score'])
        self.assertEqual(data['used'], [data['evidence'][0]['ref']])
        self.record.input_fingerprint, self.record.snapshot, self.record.status = digest, data, 'preview'
        self.record.save()
        self.assertEqual(self.decide().status_code, 302)
        baseline = evaluate_venture_match(self.founder, self.investor)
        updated, selected = private_alignment(self.principal, self.founder, self.investor, baseline)
        self.assertGreater(updated.score, baseline.score)
        self.assertEqual(selected.pk, self.record.pk)
        self.source.raw_text_full += ' changed'
        self.source.save(update_fields=['raw_text_full'])
        self.assertEqual(private_alignment(self.principal, self.founder, self.investor, baseline), (baseline, None))
        self.assertEqual(self.decide().status_code, 409)


class EvidencePresentationTests(SimpleTestCase):
    def test_financial_formatting_preserves_value_and_precision(self):
        from .templatetags.report_presentation import evidence_value
        for value, expected in (
                (1948000.0, '1,948,000'), (11.0, '11'), (0, '0'),
                (Decimal('1234.0012300'), '1,234.00123'),
                (Decimal('-2345.67'), '-2,345.67'), ('$1.5M', '$1.5M'),
                (None, 'Not stated')):
            with self.subTest(value=value):
                self.assertEqual(evidence_value(value), expected)

    def test_coverage_wording_changes_no_arbitrary_notes(self):
        from .templatetags.report_presentation import section_coverage_note
        self.assertEqual(section_coverage_note('No revenue statement was extracted from the document.'),
                         'The saved analysis has no revenue section summary.')
        self.assertEqual(section_coverage_note('[QA FIXTURE] Not model output.'), '[QA FIXTURE] Not model output.')
