"""Live Stripe Checkout outcomes and positive payments, for launch analytics.

Recording never raises into checkout or the webhook: a failure is logged and the
billing flow carries on exactly as before. Nothing here grants access or touches
an order. Live mode comes from Stripe's own `livemode` flag; Sandbox sessions are
recorded as not live and excluded by every reader.
"""
import logging
from datetime import datetime, timezone as dt_timezone

import stripe
from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.db.migrations.recorder import MigrationRecorder

from .models import StripeCheckoutRecord as Record, StripeInvoicePayment, Subscription

logger = logging.getLogger(__name__)

LEDGER_MIGRATION = ('billing', '0010_launch_payment_ledger')
CHECKOUT_EVENTS = (
    'checkout.session.completed', 'checkout.session.expired',
    'checkout.session.async_payment_succeeded', 'checkout.session.async_payment_failed',
)
# A terminal state is never replaced; only open/pending move forward.
TERMINAL = {Record.PAID, Record.NO_PAYMENT, Record.FAILED, Record.EXPIRED}
FINISHED = TERMINAL | {Record.PENDING}  # the customer completed or abandoned Checkout


def _plain(obj):
    if isinstance(obj, stripe.StripeObject):
        obj = obj.to_dict()
    return obj if isinstance(obj, dict) else None


def _time(value):
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return datetime.fromtimestamp(value, tz=dt_timezone.utc)


def _earliest(current, new):
    return new if current is None or (new is not None and new < current) else current


def _text(value, limit):
    return value[:limit] if isinstance(value, str) else ''


def _amount(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _live(obj, event=None):
    """Stripe's flag decides. A cs_test_ Checkout ID is never live whatever the flag says;
    invoice IDs carry no mode prefix, so for invoices the flag is the only signal."""
    flag = obj.get('livemode')
    if flag is None and event is not None:
        flag = event.get('livemode')
    object_id = str(obj.get('id') or '')
    return flag is True and not object_id.startswith('cs_test_')


def _purpose(session):
    metadata = session.get('metadata') or {}
    purpose = metadata.get('purpose')
    if purpose in ('zelda_product', 'truth_delta_credit_pack', 'valuation_purchase'):
        return purpose
    if session.get('mode') == 'subscription':
        return 'firm' if metadata.get('plan') == Subscription.Plan.INVESTOR_FIRM else 'membership'
    return 'other'


def _user_id(session):
    metadata = session.get('metadata') or {}
    raw = metadata.get('user_id') or session.get('client_reference_id')
    try:
        user_id = int(raw)
    except (TypeError, ValueError):
        return None
    return user_id if get_user_model().objects.filter(pk=user_id).exists() else None


def _locked_record(session, event=None):
    """Create on first sight, then lock the row so concurrent deliveries serialize."""
    session_id = session.get('id')
    defaults = {
        'livemode': _live(session, event), 'mode': _text(session.get('mode'), 20),
        'purpose': _purpose(session), 'user_id': _user_id(session),
        'opened_at': _time(session.get('created')), 'expires_at': _time(session.get('expires_at')),
    }
    try:
        with transaction.atomic():
            Record.objects.get_or_create(stripe_session_id=session_id, defaults=defaults)
    except IntegrityError:
        pass  # another delivery created it first
    return Record.objects.select_for_update().get(stripe_session_id=session_id)


def _fill(record, session):
    record.user_id = record.user_id or _user_id(session)
    record.stripe_customer_id = record.stripe_customer_id or _text(session.get('customer'), 255)
    record.stripe_subscription_id = record.stripe_subscription_id or _text(session.get('subscription'), 255)
    if record.amount_total is None:
        record.amount_total = _amount(session.get('amount_total'))
    record.currency = record.currency or _text(session.get('currency'), 3).lower()
    record.opened_at = record.opened_at or _time(session.get('created'))
    record.expires_at = record.expires_at or _time(session.get('expires_at'))


def _apply(record, event_type, session, at):
    if event_type == 'checkout.session.expired':
        # A completed session cannot expire; a contradicting event changes nothing.
        if record.completed_at is None and record.state not in TERMINAL:
            record.state = Record.EXPIRED
        if record.state == Record.EXPIRED:
            record.expired_at = _earliest(record.expired_at, at)
        return
    if record.state == Record.EXPIRED:
        return  # an expired session cannot later complete
    # Every other event means the customer finished Checkout.
    record.completed_at = _earliest(record.completed_at, at)
    if event_type == 'checkout.session.async_payment_succeeded' or (
            event_type == 'checkout.session.completed' and session.get('payment_status') == 'paid'):
        if record.state not in (Record.FAILED, Record.NO_PAYMENT):
            record.state = Record.PAID
            record.paid_at = _earliest(record.paid_at, at)
    elif event_type == 'checkout.session.async_payment_failed':
        if record.state not in TERMINAL:
            record.state = Record.FAILED
        if record.state == Record.FAILED:
            record.failed_at = _earliest(record.failed_at, at)
    elif session.get('payment_status') == 'no_payment_required':
        if record.state not in TERMINAL:
            record.state = Record.NO_PAYMENT
    elif record.state not in TERMINAL:  # completed, payment still processing
        record.state = Record.PENDING


def record_checkout_opened(session):
    """Called right after Checkout returns a session; records it as open."""
    try:
        session = _plain(session)
        if not session or not str(session.get('id') or '').startswith('cs_'):
            return
        with transaction.atomic():
            record = _locked_record(session)
            _fill(record, session)
            record.save()
    except Exception:
        logger.warning('Checkout session ledger unavailable when opening a session', exc_info=True)


def record_stripe_event(event):
    """Called by the webhook after signature verification, before any billing handler."""
    try:
        event = _plain(event) or {}
        event_type = event.get('type')
        obj = _plain((event.get('data') or {}).get('object')) or {}
        at = _time(event.get('created'))
        if at is None:
            return
        if event_type in CHECKOUT_EVENTS and str(obj.get('id') or '').startswith('cs_'):
            with transaction.atomic():
                record = _locked_record(obj, event)
                _fill(record, obj)
                _apply(record, event_type, obj, at)
                record.save()
        elif event_type == 'invoice.paid' and obj.get('id'):
            _record_invoice(event, obj, at)
    except Exception:
        logger.warning('Checkout session ledger unavailable for a Stripe event', exc_info=True)


def _invoice_subscription(invoice):
    # API 2025-03-31 moved the subscription under parent.subscription_details.
    details = ((invoice.get('parent') or {}).get('subscription_details') or {})
    return _text(invoice.get('subscription') or details.get('subscription'), 255)


def _record_invoice(event, invoice, at):
    amount = _amount(invoice.get('amount_paid'))
    if amount is None:
        return
    live = _live(invoice, event)
    if live and amount > 0:
        # invoice.paid also fires when payment is recorded outside Stripe.
        verified = _plain(stripe.Invoice.retrieve(invoice['id'], expand=['amount_paid_off_stripe'])) or {}
        paid = _amount(verified.get('amount_paid'))
        off_stripe = _amount(verified.get('amount_paid_off_stripe'))
        if (verified.get('id') != invoice['id'] or verified.get('livemode') is not True
                or paid is None or off_stripe is None or off_stripe > paid):
            logger.warning('Stripe invoice payment could not be verified for the launch ledger')
            return
        amount = paid - off_stripe
    paid_at = _time((invoice.get('status_transitions') or {}).get('paid_at')) or at
    with transaction.atomic():
        try:
            with transaction.atomic():
                payment, created = StripeInvoicePayment.objects.get_or_create(
                    stripe_invoice_id=_text(invoice['id'], 255), defaults={
                        'livemode': live, 'amount_paid': amount, 'paid_at': paid_at,
                        'stripe_customer_id': _text(invoice.get('customer'), 255),
                        'stripe_subscription_id': _invoice_subscription(invoice),
                        'currency': _text(invoice.get('currency'), 3).lower(),
                        'billing_reason': _text(invoice.get('billing_reason'), 40),
                    })
        except IntegrityError:
            created = False
        if not created:
            payment = StripeInvoicePayment.objects.select_for_update().get(stripe_invoice_id=invoice['id'])
            if paid_at < payment.paid_at:
                payment.paid_at = paid_at
                payment.save(update_fields=['paid_at'])


# ── Readers ──────────────────────────────────────────────────────────────────

def tracking_started_at():
    """When this ledger's migration was applied; nothing earlier was recorded."""
    app, name = LEDGER_MIGRATION
    return MigrationRecorder.Migration.objects.filter(app=app, name=name).values_list('applied', flat=True).first()


def checkout_outcomes(user_ids, now):
    """Counts of live Checkout sessions for these users, by outcome."""
    states = list(Record.objects.filter(user_id__in=user_ids, livemode=True).values_list('state', 'expires_at'))
    counts = {state: 0 for state, _ in Record.STATES}
    overdue = 0
    for state, expires_at in states:
        counts[state] += 1
        if state == Record.OPEN and expires_at and expires_at < now:
            overdue += 1
    return counts, overdue


def first_live_payments(user_ids):
    """Earliest confirmed positive live payment per user, membership or product.

    Product, credit-pack and legacy valuation payments are Checkout sessions
    Stripe reported paid. Membership payments are the Checkout session's first
    charge or any later invoice with a positive Stripe-collected amount. Invoices
    are matched to users at read time.
    """
    user_ids = set(user_ids)
    first = {}

    def note(user_id, at):
        if user_id in user_ids and at is not None:
            first[user_id] = _earliest(first.get(user_id), at)

    for user_id, paid_at in Record.objects.filter(
            user_id__in=user_ids, livemode=True, state=Record.PAID, amount_total__gt=0,
    ).values_list('user_id', 'paid_at'):
        note(user_id, paid_at)

    invoices = list(StripeInvoicePayment.objects.filter(livemode=True, amount_paid__gt=0).values_list(
        'stripe_subscription_id', 'stripe_customer_id', 'paid_at'))
    if invoices:
        by_subscription, by_customer = {}, {}
        for sub_id, customer_id, user_id in Subscription.objects.values_list(
                'stripe_subscription_id', 'stripe_customer_id', 'user_id'):
            by_subscription[sub_id] = user_id
            by_customer.setdefault(customer_id, user_id)
        for sub_id, customer_id, user_id in Record.objects.filter(user__isnull=False, livemode=True).values_list(
                'stripe_subscription_id', 'stripe_customer_id', 'user_id'):
            if sub_id:
                by_subscription.setdefault(sub_id, user_id)
            if customer_id:
                by_customer.setdefault(customer_id, user_id)
        for sub_id, customer_id, paid_at in invoices:
            note(by_subscription.get(sub_id) if sub_id else None, paid_at)
            if not (sub_id and sub_id in by_subscription):
                note(by_customer.get(customer_id) if customer_id else None, paid_at)
    return first
