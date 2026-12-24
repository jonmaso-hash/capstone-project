"""Launch payment ledger: Checkout outcomes and first payments from signed Stripe events.

Every event goes through the real webhook view with a real Stripe signature, so
the ledger sees exactly the object type production sends. Times are Stripe event
times; the earliest wins, so duplicate and out-of-order deliveries are harmless.
"""
import json
from datetime import datetime, timedelta, timezone as dt_timezone
from unittest import mock

import stripe
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from matchmaking.models import Application
from matchmaking.tests import _mock_embedding_generation
from zelda_api.vector_models import DocumentSource
from .models import (StripeCheckoutRecord as Record, StripeInvoicePayment, Subscription,
                     TruthDeltaCreditPurchase, ZeldaOrder)
from .payment_ledger import checkout_outcomes, first_live_payments, record_checkout_opened
from .tests import FAKE_STRIPE_SETTINGS
from .tests_webhook_signed import SIGNING_SECRET, _signature_header

User = get_user_model()
T0 = 1_800_000_000  # a fixed Stripe timestamp


def at(seconds):
    return datetime.fromtimestamp(T0 + seconds, tz=dt_timezone.utc)


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'],
                   **{**FAKE_STRIPE_SETTINGS, 'STRIPE_WEBHOOK_SECRET': SIGNING_SECRET})
class LedgerWebhookTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user('ledger_buyer', password='x')
        self.document = DocumentSource.objects.bulk_create([DocumentSource(
            uploaded_by=self.user, filename='deck.pdf', source_entity='Co', is_product_input=True)])[0]

    def post(self, event_type, obj, created, livemode=True, event_id='evt_1'):
        obj = {'livemode': livemode, **obj}
        payload = json.dumps({'id': event_id, 'object': 'event', 'api_version': '2026-06-24.dahlia',
                              'type': event_type, 'created': T0 + created, 'livemode': livemode,
                              'data': {'object': obj}})
        response = self.client.post(reverse('billing:stripe_webhook'), data=payload,
                                    content_type='application/json',
                                    HTTP_STRIPE_SIGNATURE=_signature_header(payload))
        self.assertEqual(response.status_code, 200, response.content)
        return response

    def order_session(self, session_id='cs_live_order', payment_status='paid', amount=499):
        order = ZeldaOrder.objects.filter(stripe_session_id=session_id).first() or ZeldaOrder.objects.create(
            user=self.user, source_document=self.document, product='ic_memo', amount=amount,
            stripe_session_id=session_id)
        return {'id': session_id, 'object': 'checkout.session', 'mode': 'payment', 'status': 'complete',
                'payment_status': payment_status, 'amount_total': order.amount, 'currency': 'usd',
                'created': T0 - 60, 'expires_at': T0 + 86400,
                'metadata': {'purpose': 'zelda_product', 'order_id': str(order.pk), 'user_id': str(self.user.pk)}}

    def membership_session(self, session_id='cs_live_member', amount=2500, payment_status='paid',
                           subscription='sub_live_1', customer='cus_live_1'):
        return {'id': session_id, 'object': 'checkout.session', 'mode': 'subscription', 'status': 'complete',
                'payment_status': payment_status, 'amount_total': amount, 'currency': 'usd',
                'created': T0 - 60, 'customer': customer, 'subscription': subscription,
                'client_reference_id': str(self.user.pk),
                'metadata': {'user_id': str(self.user.pk), 'plan': Subscription.Plan.FOUNDER_PREMIUM}}

    def invoice(self, invoice_id, amount, paid_offset, subscription='sub_live_1', customer='cus_live_1', nested=True):
        obj = {'id': invoice_id, 'object': 'invoice', 'customer': customer, 'amount_paid': amount,
               'currency': 'usd', 'billing_reason': 'subscription_cycle',
               'status_transitions': {'paid_at': T0 + paid_offset}}
        if nested:  # API 2025-03-31 and later
            obj['parent'] = {'subscription_details': {'subscription': subscription}}
        else:
            obj['subscription'] = subscription
        return obj

    def post_invoice(self, invoice, created, *, off_stripe=0, livemode=True):
        verified = stripe.Invoice.construct_from({
            'id': invoice['id'], 'livemode': livemode, 'amount_paid': invoice['amount_paid'],
            'amount_paid_off_stripe': off_stripe,
        }, None)
        with mock.patch('stripe.Invoice.retrieve', return_value=verified) as retrieve:
            self.post('invoice.paid', invoice, created=created, livemode=livemode)
        return retrieve

    # ── Duplicates and ordering ─────────────────────────────────────────────

    def test_duplicate_completed_events_record_one_paid_session_at_the_first_time(self):
        session = self.order_session()
        self.post('checkout.session.completed', session, created=10)
        self.post('checkout.session.completed', session, created=10)
        record = Record.objects.get()
        self.assertEqual((record.state, record.paid_at, record.completed_at), (Record.PAID, at(10), at(10)))
        self.assertEqual((record.purpose, record.user, record.amount_total, record.livemode),
                         ('zelda_product', self.user, 499, True))
        self.assertEqual(first_live_payments([self.user.pk]), {self.user.pk: at(10)})

    def test_an_older_redelivery_moves_times_earlier_never_later(self):
        session = self.order_session()
        self.post('checkout.session.completed', session, created=30, event_id='evt_late')
        self.post('checkout.session.completed', session, created=10, event_id='evt_early')
        self.post('checkout.session.completed', session, created=50, event_id='evt_later')
        self.assertEqual(Record.objects.get().paid_at, at(10))

    def test_async_success_before_its_completed_event_stays_paid(self):
        unpaid = self.order_session(payment_status='unpaid')
        self.post('checkout.session.async_payment_succeeded', {**unpaid, 'payment_status': 'paid'}, created=500)
        self.post('checkout.session.completed', unpaid, created=10)
        record = Record.objects.get()
        self.assertEqual((record.state, record.paid_at, record.completed_at), (Record.PAID, at(500), at(10)))

    # ── Delayed payments ────────────────────────────────────────────────────

    def test_delayed_payment_is_pending_until_it_succeeds(self):
        unpaid = self.order_session(payment_status='unpaid')
        self.post('checkout.session.completed', unpaid, created=10)
        self.assertEqual(Record.objects.get().state, Record.PENDING)
        self.assertEqual(first_live_payments([self.user.pk]), {})
        self.post('checkout.session.async_payment_succeeded', {**unpaid, 'payment_status': 'paid'}, created=3600)
        self.assertEqual(Record.objects.get().state, Record.PAID)
        self.assertEqual(first_live_payments([self.user.pk]), {self.user.pk: at(3600)})

    def test_failed_delayed_payment_is_finished_not_abandoned_and_not_a_payment(self):
        unpaid = self.order_session(payment_status='unpaid')
        self.post('checkout.session.completed', unpaid, created=10)
        self.post('checkout.session.async_payment_failed', unpaid, created=3600)
        self.post('checkout.session.async_payment_succeeded', {**unpaid, 'payment_status': 'paid'}, created=3700)
        record = Record.objects.get()
        self.assertEqual((record.state, record.failed_at, record.paid_at), (Record.FAILED, at(3600), None))
        counts, _ = checkout_outcomes([self.user.pk], at(9000))
        self.assertEqual((counts[Record.FAILED], counts[Record.EXPIRED]), (1, 0))
        self.assertEqual(first_live_payments([self.user.pk]), {})

    # ── Expiry ──────────────────────────────────────────────────────────────

    def test_expired_session_ignores_a_contradicting_completion(self):
        session = self.order_session(session_id='cs_live_exp', payment_status='unpaid')
        self.post('checkout.session.expired', {**session, 'status': 'expired'}, created=86400)
        self.post('checkout.session.expired', {**session, 'status': 'expired'}, created=86400)
        self.post('checkout.session.completed', {**session, 'payment_status': 'paid'}, created=90000)
        record = Record.objects.get()
        self.assertEqual((record.state, record.expired_at, record.paid_at), (Record.EXPIRED, at(86400), None))

    def test_completed_session_ignores_a_contradicting_expiry(self):
        session = self.order_session(session_id='cs_live_done')
        self.post('checkout.session.completed', session, created=10)
        self.post('checkout.session.expired', session, created=86400)
        record = Record.objects.get()
        self.assertEqual((record.state, record.expired_at), (Record.PAID, None))

    # ── Memberships, $0 trials and invoices ────────────────────────────────

    def test_zero_dollar_trial_counts_from_the_first_positive_invoice(self):
        self.post('checkout.session.completed',
                  self.membership_session(amount=0, payment_status='no_payment_required'), created=10)
        retrieve = self.post_invoice(self.invoice('in_live_trial', 0, paid_offset=10), created=11)
        retrieve.assert_not_called()
        record = Record.objects.get()
        self.assertEqual((record.state, record.paid_at), (Record.NO_PAYMENT, None))
        self.assertEqual(first_live_payments([self.user.pk]), {})
        self.post_invoice(self.invoice('in_live_first', 2500, paid_offset=14 * 86400), created=14 * 86400 + 5)
        self.assertEqual(first_live_payments([self.user.pk]), {self.user.pk: at(14 * 86400)})

    def test_manually_paid_invoice_after_trial_does_not_count(self):
        self.post('checkout.session.completed',
                  self.membership_session(amount=0, payment_status='no_payment_required'), created=10)
        retrieve = self.post_invoice(self.invoice('in_live_manual', 2500, paid_offset=20), created=21,
                                     off_stripe=2500)
        retrieve.assert_called_once_with('in_live_manual', expand=['amount_paid_off_stripe'])
        self.assertEqual(StripeInvoicePayment.objects.get().amount_paid, 0)
        self.assertEqual(first_live_payments([self.user.pk]), {})
        self.post_invoice(self.invoice('in_live_collected', 2500, paid_offset=40), created=41)
        self.assertEqual(first_live_payments([self.user.pk]), {self.user.pk: at(40)})

    def test_mixed_invoice_records_only_the_stripe_collected_amount(self):
        self.post('checkout.session.completed',
                  self.membership_session(amount=0, payment_status='no_payment_required'), created=10)
        self.post_invoice(self.invoice('in_live_mixed', 2500, paid_offset=20), created=21, off_stripe=1500)
        self.assertEqual(StripeInvoicePayment.objects.get().amount_paid, 1000)
        self.assertEqual(first_live_payments([self.user.pk]), {self.user.pk: at(20)})

    def test_unverified_invoice_does_not_count(self):
        invoice = self.invoice('in_live_unverified', 2500, paid_offset=20)
        base = {'id': invoice['id'], 'livemode': True, 'amount_paid': 2500}
        for verified in (base, {**base, 'amount_paid_off_stripe': 3000},
                         {**base, 'livemode': False, 'amount_paid_off_stripe': 0},
                         {**base, 'id': 'in_wrong', 'amount_paid_off_stripe': 0}):
            with self.subTest(verified=verified), mock.patch('stripe.Invoice.retrieve', return_value=verified), \
                    self.assertLogs('billing.payment_ledger', level='WARNING'):
                self.post('invoice.paid', invoice, created=21)
                self.assertFalse(StripeInvoicePayment.objects.exists())

    def test_invoice_lookup_failure_does_not_block_the_webhook(self):
        self.post('checkout.session.completed',
                  self.membership_session(amount=0, payment_status='no_payment_required'), created=10)
        with mock.patch('stripe.Invoice.retrieve', side_effect=stripe.APIConnectionError('unavailable')), \
                mock.patch('matchmaking.product_analytics.track') as track, \
                self.assertLogs('billing.payment_ledger', level='WARNING'):
            self.post('invoice.paid', self.invoice('in_live_unavailable', 2500, paid_offset=20), created=21)
        self.assertTrue(any(call.args[0] == 'purchase_completed' for call in track.call_args_list))
        self.assertFalse(StripeInvoicePayment.objects.exists())
        self.assertEqual(first_live_payments([self.user.pk]), {})

    def test_invoice_before_checkout_completed_is_still_attributed(self):
        self.post_invoice(self.invoice('in_live_race', 1250, paid_offset=8), created=9)
        self.assertFalse(Subscription.objects.exists())
        self.assertEqual(first_live_payments([self.user.pk]), {})
        self.post('checkout.session.completed', self.membership_session(amount=1250), created=10)
        self.assertEqual(first_live_payments([self.user.pk]), {self.user.pk: at(8)})

    def test_duplicate_invoice_is_one_payment_and_legacy_invoice_shape_works(self):
        self.post('checkout.session.completed', self.membership_session(), created=100)
        for _ in range(2):
            self.post_invoice(self.invoice('in_live_legacy', 2500, paid_offset=50, nested=False), created=60)
        self.assertEqual(StripeInvoicePayment.objects.get().stripe_subscription_id, 'sub_live_1')
        self.assertEqual(first_live_payments([self.user.pk]), {self.user.pk: at(50)})

    def test_earliest_payment_across_membership_and_products(self):
        self.post('checkout.session.completed', self.order_session(), created=7200)
        self.post('checkout.session.completed', self.membership_session(), created=3600)
        self.post_invoice(self.invoice('in_live_m1', 2500, paid_offset=3590), created=3601)
        self.assertEqual(first_live_payments([self.user.pk]), {self.user.pk: at(3590)})

    def test_credit_pack_payment_counts(self):
        purchase = TruthDeltaCreditPurchase.objects.create(user=self.user, stripe_session_id='cs_live_pack')
        self.post('checkout.session.completed', {
            'id': 'cs_live_pack', 'object': 'checkout.session', 'mode': 'payment', 'status': 'complete',
            'payment_status': 'paid', 'amount_total': purchase.amount, 'currency': 'usd',
            'metadata': {'purpose': 'truth_delta_credit_pack', 'credit_purchase_id': str(purchase.pk),
                         'user_id': str(self.user.pk)}}, created=20)
        self.assertEqual(Record.objects.get().purpose, 'truth_delta_credit_pack')
        self.assertEqual(first_live_payments([self.user.pk]), {self.user.pk: at(20)})

    # ── Sandbox ─────────────────────────────────────────────────────────────

    def test_sandbox_is_recorded_as_not_live_and_never_counted(self):
        self.post('checkout.session.completed', self.order_session(session_id='cs_test_sbx'), created=10, livemode=False)
        self.post('checkout.session.expired', self.order_session(session_id='cs_test_sbx2'), created=10, livemode=False)
        self.post('checkout.session.completed', self.membership_session(session_id='cs_test_m', subscription='sub_test',
                                                                         customer='cus_test'), created=10, livemode=False)
        # Invoice IDs look the same in both modes; only livemode marks this one as Sandbox.
        retrieve = self.post_invoice(self.invoice('in_1SandboxShaped', 2500, 5,
                                                  subscription='sub_test', customer='cus_test'),
                                     created=10, livemode=False)
        retrieve.assert_not_called()
        self.assertEqual(set(Record.objects.values_list('livemode', flat=True)), {False})
        self.assertFalse(StripeInvoicePayment.objects.get().livemode)
        counts, _ = checkout_outcomes([self.user.pk], at(10))
        self.assertEqual(sum(counts.values()), 0)
        self.assertEqual(first_live_payments([self.user.pk]), {})

    def test_a_sandbox_invoice_for_a_live_subscription_is_not_a_payment(self):
        self.post('checkout.session.completed', self.membership_session(), created=100)
        self.post_invoice(self.invoice('in_1SandboxShaped', 2500, 50), created=60, livemode=False)
        self.assertFalse(StripeInvoicePayment.objects.get().livemode)
        self.assertEqual(first_live_payments([self.user.pk]), {self.user.pk: at(100)})

    def test_a_test_prefixed_session_is_never_live_whatever_the_flag(self):
        self.post('checkout.session.completed', self.order_session(session_id='cs_test_flag'), created=10, livemode=True)
        self.assertFalse(Record.objects.get().livemode)

    # ── Failure isolation ───────────────────────────────────────────────────

    def test_a_ledger_failure_never_changes_billing(self):
        with mock.patch('billing.payment_ledger._locked_record', side_effect=RuntimeError('ledger down')), \
                self.assertLogs('billing.payment_ledger', level='WARNING'):
            self.post('checkout.session.completed', self.membership_session(), created=10)
        self.assertTrue(Subscription.objects.filter(stripe_subscription_id='sub_live_1', status='active').exists())
        self.assertFalse(Record.objects.exists())

    def test_an_event_without_a_stripe_time_is_not_recorded(self):
        payload = json.dumps({'id': 'evt_x', 'object': 'event', 'type': 'checkout.session.completed',
                              'livemode': True, 'data': {'object': self.membership_session()}})
        self.client.post(reverse('billing:stripe_webhook'), data=payload, content_type='application/json',
                         HTTP_STRIPE_SIGNATURE=_signature_header(payload))
        self.assertFalse(Record.objects.exists())


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'], **FAKE_STRIPE_SETTINGS)
class LedgerOpenedSessionTests(TestCase):
    def setUp(self):
        _mock_embedding_generation(self)
        self.user = User.objects.create_user('ledger_founder', password='x')
        Application.objects.create(user=self.user, founder_name='F', email='f@t.com', company_name='FCo',
                                   sector='SaaS', stage='Seed', description='test', is_private=False)
        verify = mock.patch('billing.views.verify_membership_price', side_effect=lambda plan, price_id: price_id)
        verify.start()
        self.addCleanup(verify.stop)

    @mock.patch('billing.views.stripe.checkout.Session.create')
    def test_membership_checkout_records_an_open_live_session(self, create):
        create.return_value = stripe.checkout.Session.construct_from({
            'id': 'cs_live_open', 'object': 'checkout.session', 'url': 'https://checkout.stripe.com/c/x',
            'livemode': True, 'mode': 'subscription', 'status': 'open', 'created': T0, 'expires_at': T0 + 86400,
            'amount_total': 2500, 'currency': 'usd', 'client_reference_id': str(self.user.pk),
            'metadata': {'user_id': str(self.user.pk), 'plan': 'FOUNDER_PREMIUM'}}, 'sk_test_fake')
        self.client.force_login(self.user)
        response = self.client.post(reverse('billing:create_checkout_session'), {'agree_to_renewal': 'on'})
        self.assertEqual(response.status_code, 302)
        record = Record.objects.get()
        self.assertEqual((record.state, record.livemode, record.purpose, record.user, record.opened_at,
                          record.expires_at), (Record.OPEN, True, 'membership', self.user, at(0), at(86400)))
        counts, overdue = checkout_outcomes([self.user.pk], at(86401))
        self.assertEqual((counts[Record.OPEN], overdue), (1, 1))

    @mock.patch('billing.views.stripe.checkout.Session.create')
    def test_a_mock_session_is_ignored_and_checkout_still_redirects(self, create):
        create.return_value = mock.Mock(url='https://checkout.stripe.com/fake')
        self.client.force_login(self.user)
        response = self.client.post(reverse('billing:create_checkout_session'), {'agree_to_renewal': 'on'})
        self.assertRedirects(response, 'https://checkout.stripe.com/fake', fetch_redirect_response=False)
        self.assertFalse(Record.objects.exists())

    def test_opening_never_overwrites_a_recorded_outcome(self):
        Record.objects.create(stripe_session_id='cs_live_known', livemode=True, state=Record.EXPIRED,
                              expired_at=at(5))
        record_checkout_opened({'id': 'cs_live_known', 'livemode': True, 'created': T0})
        self.assertEqual(Record.objects.get().state, Record.EXPIRED)
