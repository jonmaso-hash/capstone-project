"""Launch payment ledger: Checkout outcomes and first payments from signed Stripe events.

Every event goes through the real webhook view with a real Stripe signature, so
the ledger sees exactly the object type production sends. Times are Stripe event
times; the earliest wins, so duplicate and out-of-order deliveries are harmless.
"""
import json
import socket
import threading
import time
from datetime import datetime, timedelta, timezone as dt_timezone
from io import StringIO
from unittest import mock

import stripe
from celery.exceptions import Retry
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from kombu.exceptions import OperationalError

from config.celery import app as celery_app

from matchmaking.models import Application
from matchmaking.tests import _mock_embedding_generation
from zelda_api.vector_models import DocumentSource
from .models import (StripeCheckoutRecord as Record, StripeInvoicePayment, Subscription,
                     TruthDeltaCreditPurchase, ZeldaOrder)
from .payment_ledger import (LEASE, _retrieve_invoice, checkout_outcomes, claim_overdue_invoices,
                             first_live_payments, record_checkout_opened, verify_invoice)
from .tasks import recover_launch_invoices_on_worker_start
from .tests import FAKE_STRIPE_SETTINGS
from .tests_webhook_signed import SIGNING_SECRET, _signature_header

User = get_user_model()
T0 = 1_800_000_000  # a fixed Stripe timestamp


PENDING, VERIFIED, REJECTED = StripeInvoicePayment.PENDING, StripeInvoicePayment.VERIFIED, StripeInvoicePayment.REJECTED
VERIFY_TASK = celery_app.tasks['billing.tasks.verify_launch_invoice']
RECOVER_TASK = celery_app.tasks['billing.tasks.recover_launch_invoice_verification']


def at(seconds):
    return datetime.fromtimestamp(T0 + seconds, tz=dt_timezone.utc)


def stripe_invoice(invoice_id, paid, off_stripe=0, livemode=True, **overrides):
    """Stripe's answer to an invoice lookup with amount_paid_off_stripe expanded."""
    return stripe.Invoice.construct_from({'id': invoice_id, 'object': 'invoice', 'livemode': livemode,
                                          'amount_paid': paid, 'amount_paid_off_stripe': off_stripe, **overrides}, None)


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'],
                   **{**FAKE_STRIPE_SETTINGS, 'STRIPE_WEBHOOK_SECRET': SIGNING_SECRET})
class LedgerWebhookTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user('ledger_buyer', password='x')
        self.document = DocumentSource.objects.bulk_create([DocumentSource(
            uploaded_by=self.user, filename='deck.pdf', source_entity='Co', is_product_input=True)])[0]
        # The webhook only queues verification; tests run the queued task themselves.
        queue = mock.patch.object(VERIFY_TASK, 'apply_async')
        self.queue = queue.start()
        self.addCleanup(queue.stop)

    def queued(self):
        return [call.args[0][0] for call in self.queue.call_args_list]

    def verify(self, invoice_id, answer):
        """Run one background verification with Stripe's answer (or failure) mocked."""
        retrieve = mock.Mock(side_effect=answer) if isinstance(answer, Exception) else mock.Mock(return_value=answer)
        with mock.patch('billing.payment_ledger._retrieve_invoice', retrieve):
            outcome = VERIFY_TASK.apply(args=(invoice_id,)).get()
        return outcome, retrieve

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
        """invoice.paid through the webhook, then the verification task it queued, if any."""
        before = len(self.queue.call_args_list)
        self.post('invoice.paid', invoice, created=created, livemode=livemode)
        retrieve = mock.Mock(return_value=stripe_invoice(invoice['id'], invoice['amount_paid'], off_stripe, livemode))
        with mock.patch('billing.payment_ledger._retrieve_invoice', retrieve):
            for call in self.queue.call_args_list[before:]:
                VERIFY_TASK.apply(args=call.args[0]).get()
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

    def trial(self):
        self.post('checkout.session.completed',
                  self.membership_session(amount=0, payment_status='no_payment_required'), created=10)

    def test_manually_paid_invoice_after_trial_does_not_count(self):
        self.trial()
        retrieve = self.post_invoice(self.invoice('in_live_manual', 2500, paid_offset=20), created=21,
                                     off_stripe=2500)
        retrieve.assert_called_once_with('in_live_manual')
        payment = StripeInvoicePayment.objects.get()
        self.assertEqual((payment.verification, payment.amount_paid, payment.amount_collected), (VERIFIED, 2500, 0))
        self.assertEqual(first_live_payments([self.user.pk]), {})
        self.post_invoice(self.invoice('in_live_collected', 2500, paid_offset=40), created=41)
        self.assertEqual(first_live_payments([self.user.pk]), {self.user.pk: at(40)})

    def test_mixed_invoice_records_only_the_stripe_collected_amount(self):
        self.trial()
        self.post_invoice(self.invoice('in_live_mixed', 2500, paid_offset=20), created=21, off_stripe=1500)
        self.assertEqual(StripeInvoicePayment.objects.get().amount_collected, 1000)
        self.assertEqual(first_live_payments([self.user.pk]), {self.user.pk: at(20)})

    def test_a_mismatched_stripe_answer_is_rejected_and_never_counts(self):
        self.trial()
        answers = {'in_live_bad0': stripe_invoice('in_live_bad0', 2500, livemode=False),
                   'in_live_bad1': stripe_invoice('in_live_bad1', 2500, id='in_other'),
                   'in_live_bad2': stripe_invoice('in_live_bad2', 2500, off_stripe=3000)}
        for invoice_id, answer in answers.items():
            with self.subTest(invoice_id):
                self.post('invoice.paid', self.invoice(invoice_id, 2500, paid_offset=20), created=21)
                with self.assertLogs('billing.payment_ledger', level='WARNING'):
                    outcome, _ = self.verify(invoice_id, answer)
                self.assertEqual(outcome, 'rejected')
                self.assertEqual(StripeInvoicePayment.objects.get(stripe_invoice_id=invoice_id).verification, REJECTED)
        self.assertEqual(first_live_payments([self.user.pk]), {})

    def test_an_incomplete_stripe_answer_stays_pending(self):
        self.trial()
        self.post('invoice.paid', self.invoice('in_live_partial', 2500, paid_offset=20), created=21)
        answer = stripe.Invoice.construct_from({'id': 'in_live_partial', 'livemode': True, 'amount_paid': 2500}, None)
        with self.assertLogs('billing.payment_ledger', level='WARNING'):
            outcome, _ = self.verify('in_live_partial', answer)
        self.assertEqual((outcome, StripeInvoicePayment.objects.get().verification), ('retry', PENDING))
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

    # ── Background verification ─────────────────────────────────────────────

    def test_the_webhook_never_waits_for_stripe_and_queues_only_after_billing(self):
        self.trial()
        order = []
        slow_stripe = mock.Mock(side_effect=lambda *a, **k: time.sleep(5))
        self.queue.side_effect = lambda *a, **k: order.append('queued')
        with mock.patch('billing.payment_ledger._retrieve_invoice', slow_stripe), \
                mock.patch('matchmaking.product_analytics.track',
                           side_effect=lambda name, *a, **k: order.append(name)):
            started = time.monotonic()
            self.post('invoice.paid', self.invoice('in_live_slow', 2500, paid_offset=20), created=21)
            elapsed = time.monotonic() - started
        slow_stripe.assert_not_called()
        self.assertLess(elapsed, 2)
        self.assertEqual(order.count('queued'), 1)
        self.assertLess(order.index('purchase_completed'), order.index('queued'))  # billing handler first
        self.assertEqual(self.queue.call_args.args, (('in_live_slow',),))
        self.assertIs(self.queue.call_args.kwargs['retry'], False)
        self.assertIn('connection', self.queue.call_args.kwargs)  # its own connection, with socket timeouts
        payment = StripeInvoicePayment.objects.get()
        self.assertEqual((payment.verification, payment.amount_collected, payment.paid_at), (PENDING, None, at(20)))
        self.assertEqual(first_live_payments([self.user.pk]), {})

    def test_unavailable_stripe_keeps_it_pending_then_it_counts_once_at_its_payment_time(self):
        self.trial()
        self.post('invoice.paid', self.invoice('in_live_late', 2500, paid_offset=20), created=21)
        with self.assertLogs('billing.payment_ledger', level='WARNING'):
            outcome, _ = self.verify('in_live_late', stripe.APIConnectionError('Request timed out'))
        payment = StripeInvoicePayment.objects.get()
        self.assertEqual((outcome, payment.verification, payment.verification_attempts), ('retry', PENDING, 1))
        self.assertEqual(payment.last_verification_error, 'APIConnectionError')
        # Recovery waits out the task's own retry (60 s) plus the lease.
        self.assertGreater(payment.next_verification_at, timezone.now() + LEASE + timedelta(seconds=50))
        with self.assertLogs('billing.payment_ledger', level='WARNING'):
            self.verify('in_live_late', stripe.APIConnectionError('Request timed out'))
        payment.refresh_from_db()
        self.assertEqual(payment.verification_attempts, 2)
        self.assertGreater(payment.next_verification_at, timezone.now() + LEASE + timedelta(seconds=110))
        self.assertEqual(first_live_payments([self.user.pk]), {})

        outcome, retrieve = self.verify('in_live_late', stripe_invoice('in_live_late', 2500))
        payment.refresh_from_db()
        self.assertEqual((outcome, payment.verification, payment.amount_collected), ('verified', VERIFIED, 2500))
        self.assertEqual(payment.paid_at, at(20))  # Stripe's payment time, not the verification time
        self.assertEqual(first_live_payments([self.user.pk]), {self.user.pk: at(20)})

        # A duplicate task, a redelivered event and a recovery pass change nothing.
        outcome, retrieve = self.verify('in_live_late', stripe_invoice('in_live_late', 2500, off_stripe=2500))
        self.assertEqual(outcome, 'done')
        retrieve.assert_not_called()
        queued = len(self.queued())
        self.post('invoice.paid', self.invoice('in_live_late', 2500, paid_offset=20), created=40)
        self.assertEqual(len(self.queued()), queued)
        self.assertEqual(claim_overdue_invoices(now=timezone.now() + timedelta(days=30)), [])
        payment.refresh_from_db()
        self.assertEqual((StripeInvoicePayment.objects.count(), payment.verification, payment.amount_collected,
                          payment.verification_attempts), (1, VERIFIED, 2500, 3))
        self.assertEqual(first_live_payments([self.user.pk]), {self.user.pk: at(20)})

    def test_two_racing_verifications_record_the_first_finished_answer_only(self):
        self.trial()
        self.post('invoice.paid', self.invoice('in_live_race', 2500, paid_offset=20), created=21)
        outcomes = []

        def first_task_waiting_on_stripe(invoice_id):
            # While this task waits on Stripe (no lock held), a second task verifies the invoice.
            with mock.patch('billing.payment_ledger._retrieve_invoice',
                            return_value=stripe_invoice(invoice_id, 2500, off_stripe=2500)):
                outcomes.append(verify_invoice(invoice_id))
            return stripe_invoice(invoice_id, 2500)

        with mock.patch('billing.payment_ledger._retrieve_invoice', side_effect=first_task_waiting_on_stripe):
            outcomes.append(verify_invoice('in_live_race'))
        payment = StripeInvoicePayment.objects.get()
        self.assertEqual(outcomes, ['verified', 'done'])
        self.assertEqual((payment.verification, payment.amount_collected, payment.verification_attempts),
                         (VERIFIED, 0, 1))
        self.assertEqual(first_live_payments([self.user.pk]), {})

    def test_the_task_retries_with_backoff_then_leaves_it_to_recovery(self):
        self.trial()
        self.post('invoice.paid', self.invoice('in_live_retry', 2500, paid_offset=20), created=21)
        with mock.patch('billing.payment_ledger._retrieve_invoice', side_effect=stripe.APIConnectionError('down')), \
                mock.patch.object(VERIFY_TASK, 'retry', side_effect=Retry()) as retry, \
                self.assertLogs('billing.payment_ledger', level='WARNING'):
            VERIFY_TASK.push_request(retries=0, is_eager=False)
            try:
                with self.assertRaises(Retry):
                    VERIFY_TASK.run('in_live_retry')
            finally:
                VERIFY_TASK.pop_request()
            retry.assert_called_once_with(countdown=60)
            VERIFY_TASK.push_request(retries=VERIFY_TASK.max_retries, is_eager=False)
            try:
                self.assertEqual(VERIFY_TASK.run('in_live_retry'), 'retry')  # spent: no more retries, no error
            finally:
                VERIFY_TASK.pop_request()
        retry.assert_called_once()
        payment = StripeInvoicePayment.objects.get()
        self.assertEqual((payment.verification, payment.verification_attempts), (PENDING, 2))

    def test_the_stripe_lookup_is_bounded_and_requests_the_off_stripe_amount(self):
        with mock.patch('billing.payment_ledger.stripe.StripeClient') as client_class:
            _retrieve_invoice('in_live_x')
        kwargs = client_class.call_args.kwargs
        self.assertEqual(kwargs['max_network_retries'], 0)
        self.assertIsInstance(kwargs['http_client'], stripe.RequestsClient)
        self.assertEqual(kwargs['http_client']._timeout, (3.05, 10))
        client_class.return_value.v1.invoices.retrieve.assert_called_once_with(
            'in_live_x', params={'expand': ['amount_paid_off_stripe']})

    def test_a_queue_outage_leaves_it_pending_and_a_later_webhook_recovers_it(self):
        self.trial()
        self.queue.side_effect = OperationalError('broker unavailable')
        with self.assertLogs('billing.payment_ledger', level='WARNING') as logs:
            started = time.monotonic()
            self.post('invoice.paid', self.invoice('in_live_outage', 2500, paid_offset=20), created=21)
            elapsed = time.monotonic() - started
        self.assertLess(elapsed, 2)
        self.assertIn('queue unavailable', '\n'.join(logs.output))
        payment = StripeInvoicePayment.objects.get()
        self.assertEqual(payment.verification, PENDING)
        self.assertLessEqual(payment.next_verification_at, timezone.now())  # released for recovery
        self.queue.side_effect = None
        self.queue.reset_mock()
        self.post('checkout.session.expired', self.membership_session(session_id='cs_live_other', subscription='',
                                                                        payment_status='unpaid'), created=30)
        self.assertEqual(self.queued(), ['in_live_outage'])
        self.post('checkout.session.expired', self.membership_session(session_id='cs_live_other2', subscription='',
                                                                        payment_status='unpaid'), created=31)
        self.assertEqual(self.queued(), ['in_live_outage'])  # leased: not queued twice
        outcome, _ = self.verify('in_live_outage', stripe_invoice('in_live_outage', 2500))
        self.assertEqual(outcome, 'verified')
        self.assertEqual(first_live_payments([self.user.pk]), {self.user.pk: at(20)})

    def test_a_broker_that_accepts_but_never_answers_cannot_hold_the_webhook(self):
        self.trial()
        listener = socket.create_server(('127.0.0.1', 0))
        listener.settimeout(0.2)
        held, stop = [], threading.Event()

        def hang_every_connection():
            # Accept and never answer; drop each connection after 8 s so a regression fails, not hangs.
            while not stop.is_set():
                try:
                    held.append((time.monotonic(), listener.accept()[0]))
                except OSError:
                    pass
                for opened, conn in list(held):
                    if time.monotonic() - opened > 8:
                        conn.close()

        thread = threading.Thread(target=hang_every_connection, daemon=True)
        thread.start()
        conf = celery_app.conf
        saved = conf.broker_write_url, conf.task_always_eager

        def restore():
            # Under the CELERY_ namespace the prefixed key wins over the plain one.
            conf.broker_write_url, conf.CELERY_TASK_ALWAYS_EAGER = saved
            stop.set()
            thread.join(2)
            for _, conn in held:
                conn.close()
            listener.close()

        self.addCleanup(restore)
        conf.broker_write_url = f'redis://127.0.0.1:{listener.getsockname()[1]}/0'
        conf.CELERY_TASK_ALWAYS_EAGER = False
        self.assertFalse(conf.task_always_eager)
        self.queue.side_effect = lambda *args, **kwargs: type(VERIFY_TASK).apply_async(VERIFY_TASK, *args, **kwargs)
        with self.assertLogs('billing.payment_ledger', level='WARNING') as logs:
            started = time.monotonic()
            self.post('invoice.paid', self.invoice('in_live_hung', 2500, paid_offset=20), created=21)
            elapsed = time.monotonic() - started
        self.assertTrue(held)  # it really reached the hung broker
        self.assertLess(elapsed, 6)
        self.assertIn('queue unavailable', '\n'.join(logs.output))
        payment = StripeInvoicePayment.objects.get()
        self.assertEqual((payment.verification, payment.paid_at), (PENDING, at(20)))
        self.assertLessEqual(payment.next_verification_at, timezone.now())  # released for recovery

    def test_a_worker_start_recovers_stranded_invoices(self):
        self.trial()
        self.post('invoice.paid', self.invoice('in_live_stranded', 2500, paid_offset=20), created=21)
        # The queued task was lost (worker killed, broker flushed) and its lease ran out.
        StripeInvoicePayment.objects.update(next_verification_at=timezone.now() - timedelta(minutes=1))
        with mock.patch.object(RECOVER_TASK, 'apply_async') as recover:
            recover_launch_invoices_on_worker_start(sender=None)
        recover.assert_called_once_with(countdown=15, retry=False)
        self.queue.reset_mock()
        self.assertEqual(RECOVER_TASK.apply().get(), 1)
        self.assertEqual(self.queued(), ['in_live_stranded'])
        self.assertEqual(RECOVER_TASK.apply().get(), 0)  # leased now
        outcome, _ = self.verify('in_live_stranded', stripe_invoice('in_live_stranded', 2500))
        self.assertEqual((outcome, first_live_payments([self.user.pk])), ('verified', {self.user.pk: at(20)}))

    def test_the_recovery_command_verifies_without_a_worker(self):
        self.trial()
        self.post('invoice.paid', self.invoice('in_live_cmd', 2500, paid_offset=20), created=21)
        out = StringIO()
        with mock.patch('billing.payment_ledger._retrieve_invoice',
                        return_value=stripe_invoice('in_live_cmd', 2500)) as retrieve:
            call_command('verify_launch_invoices', stdout=out)
            retrieve.assert_not_called()  # its queued task still holds it
            call_command('verify_launch_invoices', '--include-queued', stdout=out)
        retrieve.assert_called_once_with('in_live_cmd')
        self.assertIn('1 pending invoice(s) attempted: verified 1, rejected 0, retry 0, done 0.', out.getvalue())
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
        self.assertEqual(self.queued(), [])
        self.assertEqual(set(Record.objects.values_list('livemode', flat=True)), {False})
        sandbox = StripeInvoicePayment.objects.get()
        self.assertEqual((sandbox.livemode, sandbox.verification), (False, StripeInvoicePayment.NOT_NEEDED))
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
