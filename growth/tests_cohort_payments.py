"""Metrics 20 (checkout abandonment) and 21 (signup to first payment) on the dashboard."""
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone

from billing.models import StripeCheckoutRecord as Record, StripeInvoicePayment, Subscription
from billing.payment_ledger import tracking_started_at
from .cohort_metrics import build_dashboard
from .cohort_tracking import enroll
from .models import LaunchCohort

User = get_user_model()


@override_settings(MIXPANEL_TOKEN='')
class CohortPaymentMetricTests(TestCase):
    def setUp(self):
        self.tracked_from = tracking_started_at()
        self.start = self.tracked_from + timedelta(microseconds=1)
        self.now = self.start + timedelta(days=20)
        self.cohort = LaunchCohort.objects.create(starts_at=self.start, enabled=True)
        self.members = []
        for i in range(4):
            user = User.objects.create_user(f'pay_member_{i}')
            User.objects.filter(pk=user.pk).update(date_joined=self.start + timedelta(hours=i))
            self.members.append(User.objects.get(pk=user.pk))
        enroll(self.cohort.pk)
        self.outsider = User.objects.create_user('pay_outsider')  # never enrolled: enroll() is not run again

    def record(self, user, session_id, state, live=True, **fields):
        return Record.objects.create(stripe_session_id=session_id, livemode=live, user=user, state=state, **fields)

    def invoice(self, invoice_id, subscription, collected, paid_at, verification=StripeInvoicePayment.VERIFIED,
                amount_paid=None):
        return StripeInvoicePayment.objects.create(
            stripe_invoice_id=invoice_id, livemode=True, stripe_subscription_id=subscription,
            amount_paid=collected if amount_paid is None else amount_paid, paid_at=paid_at, verification=verification,
            amount_collected=None if verification == StripeInvoicePayment.PENDING else collected)

    def metric(self, number):
        return next(card for group in build_dashboard(self.cohort, now=self.now)['groups']
                    for card in group['cards'] if card['id'] == number)

    def note(self):
        return f'Tracked from {self.tracked_from:%Y-%m-%d %H:%M} UTC.'

    def test_both_metrics_are_measured(self):
        self.assertEqual(self.metric(20)['status'], 'Measured')
        self.assertEqual(self.metric(21)['status'], 'Measured')
        self.assertEqual(build_dashboard(self.cohort, now=self.now)['measured_count'], 25)

    def test_abandonment_counts_expired_over_finished_and_shows_open_separately(self):
        a, b, c, d = self.members
        self.record(a, 'cs_live_1', Record.EXPIRED)
        self.record(a, 'cs_live_2', Record.PAID, amount_total=499)
        self.record(b, 'cs_live_3', Record.PENDING)
        self.record(c, 'cs_live_4', Record.NO_PAYMENT, amount_total=0)
        self.record(c, 'cs_live_4f', Record.FAILED, amount_total=499)  # finished Checkout: not abandoned
        self.record(d, 'cs_live_5', Record.OPEN, expires_at=self.now - timedelta(hours=1))
        self.record(d, 'cs_live_6', Record.OPEN, expires_at=self.now + timedelta(hours=1))
        self.record(a, 'cs_test_7', Record.EXPIRED, live=False)      # Sandbox
        self.record(self.outsider, 'cs_live_8', Record.EXPIRED)      # not a member
        self.assertEqual(self.metric(20)['value'],
                         '1/5 (20.0%) expired; 2 still open (1 past their expiry with no Stripe event yet); '
                         '1 completed, awaiting delayed payment; 1 completed, delayed payment failed. ' + self.note())

    def test_abandonment_without_finished_sessions_says_so(self):
        self.record(self.members[0], 'cs_live_open', Record.OPEN)
        self.assertEqual(self.metric(20)['value'],
                         'No finished live Checkout sessions yet; 1 still open. ' + self.note())

    def test_first_payment_uses_the_earliest_live_positive_payment(self):
        a, b, c, d = self.members
        # a: product paid 2 h after signup; a membership invoice 1 h after signup wins.
        self.record(a, 'cs_live_a', Record.PAID, amount_total=499, paid_at=a.date_joined + timedelta(hours=2))
        self.record(a, 'cs_live_am', Record.PAID, amount_total=2500, stripe_subscription_id='sub_a',
                    paid_at=a.date_joined + timedelta(hours=3))
        self.invoice('in_a', 'sub_a', 2500, a.date_joined + timedelta(hours=1))
        # b: $0 trial checkout, first positive invoice 3 days later (subscription known from Subscription).
        self.record(b, 'cs_live_b', Record.NO_PAYMENT, amount_total=0, paid_at=None)
        Subscription.objects.create(user=b, plan='FOUNDER_PREMIUM', stripe_customer_id='cus_b',
                                    stripe_subscription_id='sub_b', status='active')
        self.invoice('in_b0', 'sub_b', 0, b.date_joined, verification=StripeInvoicePayment.NOT_NEEDED)
        self.invoice('in_b1', 'sub_b', 2500, b.date_joined + timedelta(days=3))
        # c: Sandbox only. d: delayed payment still pending.
        self.record(c, 'cs_test_c', Record.PAID, live=False, amount_total=499, paid_at=c.date_joined)
        self.record(d, 'cs_live_d', Record.PENDING, amount_total=499)
        self.assertEqual(self.metric(21)['value'],
                         '2/4 (50.0%) paid; median 36.5 hours, mean 36.5 hours. ' + self.note())

    def test_first_payment_with_none_yet(self):
        self.assertEqual(self.metric(21)['value'], 'No confirmed live payments yet (0/4 (0.0%) paid). ' + self.note())

    def test_cohort_started_before_tracking_is_flagged_incomplete(self):
        self.cohort.starts_at = self.tracked_from - timedelta(days=1)
        self.cohort.save(update_fields=['starts_at'])
        self.assertIn('Incomplete: the cohort started before payment tracking', self.metric(20)['value'])
        self.assertIn('Incomplete: the cohort started before payment tracking', self.metric(21)['value'])

    def test_days_are_used_for_long_waits(self):
        a = self.members[0]
        self.record(a, 'cs_live_slow', Record.PAID, amount_total=499, paid_at=a.date_joined + timedelta(days=5))
        self.assertIn('median 5.0 days, mean 5.0 days', self.metric(21)['value'])

    def test_pending_and_off_stripe_invoices_are_not_payments_and_pending_ones_are_disclosed(self):
        a, b, c, _ = self.members
        for user, sub in ((a, 'sub_a'), (b, 'sub_b'), (c, 'sub_c')):
            Subscription.objects.create(user=user, plan='FOUNDER_PREMIUM', stripe_customer_id=f'cus_{sub}',
                                        stripe_subscription_id=sub, status='active')
        # a: verified as paid entirely outside Stripe. b: still awaiting verification. c: verified, collected.
        self.invoice('in_off', 'sub_a', 0, a.date_joined + timedelta(hours=1), amount_paid=2500)
        self.invoice('in_wait', 'sub_b', 2500, b.date_joined + timedelta(hours=1), StripeInvoicePayment.PENDING)
        self.invoice('in_ok', 'sub_c', 2500, c.date_joined + timedelta(hours=2))
        self.invoice('in_out', 'sub_x', 2500, self.start, StripeInvoicePayment.PENDING)  # nobody's: not disclosed
        self.assertEqual(self.metric(21)['value'],
                         '1/4 (25.0%) paid; median 2.0 hours, mean 2.0 hours. '
                         '1 invoice awaiting Stripe verification, not counted yet. ' + self.note())

    def test_no_payments_yet_still_discloses_pending_invoices(self):
        a = self.members[0]
        Subscription.objects.create(user=a, plan='FOUNDER_PREMIUM', stripe_customer_id='cus_a',
                                    stripe_subscription_id='sub_a', status='active')
        self.invoice('in_w1', 'sub_a', 2500, a.date_joined, StripeInvoicePayment.PENDING)
        self.invoice('in_w2', 'sub_a', 2500, a.date_joined, StripeInvoicePayment.PENDING)
        self.assertEqual(self.metric(21)['value'],
                         'No confirmed live payments yet (0/4 (0.0%) paid). '
                         '2 invoices awaiting Stripe verification, not counted yet. ' + self.note())
