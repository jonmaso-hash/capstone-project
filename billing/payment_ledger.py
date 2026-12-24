"""Live Stripe Checkout outcomes and positive payments, for launch analytics.

Recording never raises into checkout or the webhook: a failure is logged and the
billing flow carries on exactly as before. Nothing here grants access or touches
an order. Live mode comes from Stripe's own `livemode` flag; Sandbox sessions are
recorded as not live and excluded by every reader.

A positive live invoice is stored as pending and verified in the background (see
verify_invoice): the webhook never calls Stripe, so a slow or unavailable Stripe
API cannot delay the billing handlers.
"""
import logging
from datetime import datetime, timedelta, timezone as dt_timezone

import stripe
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.db.migrations.recorder import MigrationRecorder
from django.db.models import Q
from django.utils import timezone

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

# One verification attempt waits at most this long on Stripe (connect, read), with no SDK retries;
# the background task retries with backoff instead.
STRIPE_TIMEOUT = (3.05, 10)
# Seconds for each broker connect, read and write while the webhook queues verification. The
# shared producer pool's Redis connections have no socket timeout, so a broker that accepts
# connections but never answers would hold the webhook request open indefinitely.
BROKER_TIMEOUT = 2
RETRY_BASE_SECONDS, RETRY_MAX_SECONDS = 60, 6 * 3600
# An invoice handed to the queue is not handed over again for this long; after that, recovery
# (worker start, later webhooks, the verify_launch_invoices command) treats it as stranded.
LEASE = timedelta(minutes=15)
RECOVERY_BATCH = 25
Invoice = StripeInvoicePayment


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
    """Called by the webhook after signature verification, before any billing handler.

    Database writes only; it never calls Stripe. Returns the IDs of live invoices
    that now await verification, for queue_invoice_verification() to hand to the
    background task once the billing handlers have run. Never raises.
    """
    pending = []
    try:
        event = _plain(event) or {}
        event_type = event.get('type')
        obj = _plain((event.get('data') or {}).get('object')) or {}
        at = _time(event.get('created'))
        if at is None:
            return pending
        if event_type in CHECKOUT_EVENTS and str(obj.get('id') or '').startswith('cs_'):
            with transaction.atomic():
                record = _locked_record(obj, event)
                _fill(record, obj)
                _apply(record, event_type, obj, at)
                record.save()
        elif event_type == 'invoice.paid' and obj.get('id'):
            pending = _record_invoice(event, obj, at)
    except Exception:
        logger.warning('Checkout session ledger unavailable for a Stripe event', exc_info=True)
    return pending


def _invoice_subscription(invoice):
    # API 2025-03-31 moved the subscription under parent.subscription_details.
    details = ((invoice.get('parent') or {}).get('subscription_details') or {})
    return _text(invoice.get('subscription') or details.get('subscription'), 255)


def _record_invoice(event, invoice, at):
    """Store the invoice keyed by its Stripe ID. A positive live amount is pending until
    verified; a Sandbox or $0 invoice needs no lookup. Stripe's own payment time is kept,
    and a redelivery can only move it earlier."""
    amount = _amount(invoice.get('amount_paid'))
    if amount is None:
        return []
    live = _live(invoice, event)
    needs_lookup = live and amount > 0
    paid_at = _time((invoice.get('status_transitions') or {}).get('paid_at')) or at
    invoice_id = _text(invoice['id'], 255)
    with transaction.atomic():
        try:
            with transaction.atomic():
                payment, created = Invoice.objects.get_or_create(stripe_invoice_id=invoice_id, defaults={
                    'livemode': live, 'amount_paid': amount, 'paid_at': paid_at,
                    'stripe_customer_id': _text(invoice.get('customer'), 255),
                    'stripe_subscription_id': _invoice_subscription(invoice),
                    'currency': _text(invoice.get('currency'), 3).lower(),
                    'billing_reason': _text(invoice.get('billing_reason'), 40),
                    'verification': Invoice.PENDING if needs_lookup else Invoice.NOT_NEEDED,
                    'amount_collected': None if needs_lookup or not live else 0,
                    # The webhook hands it to the queue itself; recovery waits out this lease.
                    'next_verification_at': timezone.now() + LEASE if needs_lookup else None,
                })
        except IntegrityError:
            created = False
        if not created:
            payment = Invoice.objects.select_for_update().get(stripe_invoice_id=invoice_id)
            if paid_at < payment.paid_at:
                payment.paid_at = paid_at
                payment.save(update_fields=['paid_at'])
    return [invoice_id] if created and needs_lookup else []


# ── Background verification ──────────────────────────────────────────────────

def queue_invoice_verification(invoice_ids=()):
    """Called by the webhook after its billing handlers have run. Hands new pending
    invoices to the background task, plus any whose verification is overdue (a queue
    outage, a worker that stopped), so ordinary webhook traffic recovers them without
    a scheduler. Gives up on the first queue failure and never raises."""
    try:
        ids = list(invoice_ids)
        ids += [i for i in claim_overdue_invoices() if i not in ids]
        enqueue_verification(ids)
    except Exception:
        logger.warning('Launch invoice verification could not be queued', exc_info=True)


def claim_overdue_invoices(limit=RECOVERY_BATCH, now=None, include_leased=False):
    """Pending live invoices due for another attempt, leased so concurrent callers do not
    queue the same invoice twice. include_leased also takes ones a queue already holds."""
    now = now or timezone.now()
    due = Q(next_verification_at__isnull=True) | Q(next_verification_at__lte=now)
    with transaction.atomic():
        rows = Invoice.objects.select_for_update(skip_locked=True).filter(verification=Invoice.PENDING, livemode=True)
        if not include_leased:
            rows = rows.filter(due)
        ids = list(rows.order_by('next_verification_at', 'pk').values_list('stripe_invoice_id', flat=True)[:limit])
        if ids:
            Invoice.objects.filter(stripe_invoice_id__in=ids).update(next_verification_at=now + LEASE)
    return ids


def enqueue_verification(invoice_ids):
    """Queue one verification task per invoice on a connection of its own with BROKER_TIMEOUT
    socket timeouts. The broker is not retried: on the first failure the invoices not yet queued
    are released for the next recovery pass."""
    from .tasks import verify_launch_invoice
    invoice_ids = list(invoice_ids)
    if not invoice_ids:
        return 0
    queued = 0
    try:
        with verify_launch_invoice.app.connection_for_write(
                connect_timeout=BROKER_TIMEOUT,
                transport_options={'socket_timeout': BROKER_TIMEOUT, 'socket_connect_timeout': BROKER_TIMEOUT},
        ) as connection:
            for invoice_id in invoice_ids:
                verify_launch_invoice.apply_async((invoice_id,), retry=False, connection=connection)
                queued += 1
    except Exception:
        logger.warning('Launch invoice verification queue unavailable; %d invoice(s) left for recovery',
                       len(invoice_ids) - queued, exc_info=True)
        Invoice.objects.filter(stripe_invoice_id__in=invoice_ids[queued:], verification=Invoice.PENDING).update(
            next_verification_at=timezone.now())
    return queued


def retry_delay(attempts):
    """Seconds before attempt number attempts + 1."""
    return min(RETRY_BASE_SECONDS * 2 ** max(attempts - 1, 0), RETRY_MAX_SECONDS)


def _retrieve_invoice(invoice_id):
    """Stripe's view of the invoice, with the off-Stripe amount (API 2026-05-27 and later).
    A dedicated client: bounded timeouts and no SDK retries, whatever the global settings."""
    client = stripe.StripeClient(settings.STRIPE_SECRET_KEY, max_network_retries=0,
                                 http_client=stripe.RequestsClient(timeout=STRIPE_TIMEOUT))
    return client.v1.invoices.retrieve(invoice_id, params={'expand': ['amount_paid_off_stripe']})


def verify_invoice(invoice_id):
    """One verification attempt; the background task and the recovery command call it.

    Returns 'verified', 'rejected', 'retry' (Stripe unavailable or incomplete; stays
    pending) or 'done' (nothing to do). Idempotent: an invoice is verified at most once.
    No row lock is held while Stripe is called.
    """
    if not Invoice.objects.filter(stripe_invoice_id=invoice_id, verification=Invoice.PENDING, livemode=True).exists():
        return 'done'
    try:
        found = _plain(_retrieve_invoice(invoice_id)) or {}
    except Exception as exc:  # timeouts, connection and API errors: try again later
        return _attempt_failed(invoice_id, type(exc).__name__)
    paid, off_stripe = _amount(found.get('amount_paid')), _amount(found.get('amount_paid_off_stripe'))
    if paid is None or off_stripe is None:
        return _attempt_failed(invoice_id, 'Stripe returned no amount_paid / amount_paid_off_stripe')
    matches = found.get('id') == invoice_id and found.get('livemode') is True and off_stripe <= paid
    with transaction.atomic():
        payment = Invoice.objects.select_for_update().filter(stripe_invoice_id=invoice_id).first()
        if payment is None or payment.verification != Invoice.PENDING:
            return 'done'
        payment.verification_attempts += 1
        payment.next_verification_at = None
        payment.verified_at = timezone.now()
        if matches:
            payment.verification, payment.amount_collected = Invoice.VERIFIED, paid - off_stripe
            payment.last_verification_error = ''
        else:
            payment.verification = Invoice.REJECTED
            payment.last_verification_error = 'Stripe returned a different, Sandbox or inconsistent invoice'
            logger.warning('Stripe invoice %s did not match its invoice.paid event; not counted', invoice_id)
        payment.save()
        return 'verified' if matches else 'rejected'


def _attempt_failed(invoice_id, reason):
    with transaction.atomic():
        payment = Invoice.objects.select_for_update().filter(stripe_invoice_id=invoice_id).first()
        if payment is None or payment.verification != Invoice.PENDING:
            return 'done'
        payment.verification_attempts += 1
        payment.last_verification_error = reason[:200]
        # The task retries after retry_delay(); recovery steps in only if that retry never runs.
        payment.next_verification_at = timezone.now() + timedelta(
            seconds=retry_delay(payment.verification_attempts)) + LEASE
        payment.save(update_fields=['verification_attempts', 'last_verification_error', 'next_verification_at'])
    logger.warning('Stripe invoice verification attempt failed (%s); it stays pending', reason)
    return 'retry'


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


def _invoice_owner():
    """Maps an invoice's subscription or customer ID to a user, at read time."""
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

    def owner(sub_id, customer_id):
        if sub_id and sub_id in by_subscription:
            return by_subscription[sub_id]
        return by_customer.get(customer_id) if customer_id else None
    return owner


def first_live_payments(user_ids):
    """Earliest confirmed positive live payment per user, membership or product.

    Product, credit-pack and legacy valuation payments are Checkout sessions
    Stripe reported paid. Membership payments are the Checkout session's first
    charge or any later invoice whose Stripe-collected amount was verified as
    positive, at the invoice's own payment time. Invoices are matched to users at
    read time.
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

    invoices = list(Invoice.objects.filter(
        livemode=True, verification=Invoice.VERIFIED, amount_collected__gt=0,
    ).values_list('stripe_subscription_id', 'stripe_customer_id', 'paid_at'))
    if invoices:
        owner = _invoice_owner()
        for sub_id, customer_id, paid_at in invoices:
            note(owner(sub_id, customer_id), paid_at)
    return first


def pending_live_payments(user_ids):
    """How many of these users' live invoices still await Stripe verification (not counted yet)."""
    user_ids = set(user_ids)
    pending = list(Invoice.objects.filter(livemode=True, verification=Invoice.PENDING).values_list(
        'stripe_subscription_id', 'stripe_customer_id'))
    if not pending:
        return 0
    owner = _invoice_owner()
    return sum(1 for sub_id, customer_id in pending if owner(sub_id, customer_id) in user_ids)
