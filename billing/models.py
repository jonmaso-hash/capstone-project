from django.conf import settings
from django.db import models
import uuid


class ReportFeedback(models.Model):
    """One editable answer per viewer and report, including optional comments."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    order = models.ForeignKey('ZeldaOrder', null=True, blank=True, on_delete=models.CASCADE)
    document = models.ForeignKey('zelda_api.DocumentSource', null=True, blank=True, on_delete=models.CASCADE)
    report_key = models.CharField(max_length=32, choices=[
        ('entity', 'Entity Integrity'), ('ic_memo', 'IC Memo'),
        ('intelligence_memo', 'Intelligence Memo'), ('truth_delta', 'Truth Delta'),
        ('valuation', 'Business Valuation'),
    ])
    will_use = models.BooleanField(verbose_name='Will use this report')
    comment = models.TextField(blank=True, max_length=2000)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-updated_at']
        constraints = [
            models.CheckConstraint(condition=(
                models.Q(order__isnull=False, document__isnull=True)
                | models.Q(order__isnull=True, document__isnull=False)
            ), name='report_feedback_one_target'),
            models.UniqueConstraint(fields=['user', 'order', 'report_key'], name='report_feedback_unique_order'),
            models.UniqueConstraint(fields=['user', 'document', 'report_key'], name='report_feedback_unique_doc'),
        ]


class ZeldaOrder(models.Model):
    """One paid evidence set; report access never transfers another user's files."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='zelda_orders')
    source_document = models.ForeignKey('zelda_api.DocumentSource', on_delete=models.PROTECT, related_name='product_orders')
    product = models.CharField(max_length=32)
    reports = models.JSONField(default=list)
    # db_default: code from before this field (a rolled-back or not-yet-swapped service) inserts orders without it.
    entity_registration = models.JSONField(default=dict, blank=True, db_default={})
    amount = models.PositiveIntegerField()
    currency = models.CharField(max_length=3, default='usd')
    status = models.CharField(max_length=24, default='awaiting_payment', choices=[
        ('awaiting_payment', 'Awaiting payment'), ('paid', 'Paid'), ('processing', 'Processing'),
        ('ready', 'Ready'), ('failed', 'Could not finish'), ('canceled', 'Canceled'),
    ])
    stripe_session_id = models.CharField(max_length=255, null=True, blank=True, unique=True)
    checkout_url = models.URLField(max_length=1000, blank=True)
    analysis_document = models.ForeignKey('zelda_api.DocumentSource', null=True, blank=True, on_delete=models.PROTECT, related_name='analysis_orders')
    valuation_document = models.ForeignKey('zelda_api.DocumentSource', null=True, blank=True, on_delete=models.PROTECT, related_name='valuation_orders')
    entity_report = models.ForeignKey('zelda_api.EntityVerificationReport', null=True, blank=True, on_delete=models.PROTECT, related_name='product_orders')
    created_at = models.DateTimeField(auto_now_add=True)
    paid_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']


class BundleReassessment(models.Model):
    """Private, versioned comparison; never a payment-based public score boost."""

    order = models.ForeignKey(ZeldaOrder, on_delete=models.CASCADE, related_name='reassessments')
    founder = models.ForeignKey('matchmaking.Application', null=True, blank=True, on_delete=models.CASCADE)
    investor = models.ForeignKey('matchmaking.InvestorApplication', null=True, blank=True, on_delete=models.CASCADE)
    seller = models.ForeignKey('matchmaking.SellerApplication', null=True, blank=True, on_delete=models.CASCADE)
    buyer = models.ForeignKey('matchmaking.BuyerApplication', null=True, blank=True, on_delete=models.CASCADE)
    status = models.CharField(max_length=12, default='queued', choices=[
        ('queued', 'Preparing preview'), ('preview', 'Ready to review'),
        ('applied', 'Applied'), ('kept', 'Kept original'), ('failed', 'Could not prepare'),
    ])
    generation = models.UUIDField(default=uuid.uuid4)
    input_fingerprint = models.CharField(max_length=64, blank=True)
    snapshot = models.JSONField(default=dict, blank=True)
    history = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    applied_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(founder__isnull=False, investor__isnull=False, seller__isnull=True, buyer__isnull=True)
                    | models.Q(founder__isnull=True, investor__isnull=True, seller__isnull=False, buyer__isnull=False)
                ), name='bundle_reassessment_one_pair'),
            models.UniqueConstraint(fields=['order', 'founder', 'investor'], name='bundle_reassessment_venture_pair'),
            models.UniqueConstraint(fields=['order', 'seller', 'buyer'], name='bundle_reassessment_deal_pair'),
        ]


class TruthDeltaCreditWallet(models.Model):
    """Reusable Truth Delta credits purchased by investors/buyers."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='truth_delta_credit_wallet',
    )
    balance = models.PositiveIntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.user.username} — {self.balance} Truth Delta credits"


class TruthDeltaCreditPurchase(models.Model):
    """One Stripe purchase that grants reusable Truth Delta credits."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='truth_delta_credit_purchases',
    )
    credits = models.PositiveSmallIntegerField(default=3)
    amount = models.PositiveIntegerField(default=2500)
    currency = models.CharField(max_length=3, default='usd')
    status = models.CharField(max_length=24, default='awaiting_payment', choices=[
        ('awaiting_payment', 'Awaiting payment'),
        ('paid', 'Paid'),
        ('canceled', 'Canceled'),
    ])
    stripe_session_id = models.CharField(max_length=255, null=True, blank=True, unique=True)
    checkout_url = models.URLField(max_length=1000, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    paid_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']


class TruthDeltaCreditRedemption(models.Model):
    """Audit trail: one wallet credit consumed to create one Truth Delta order."""

    wallet = models.ForeignKey(
        TruthDeltaCreditWallet,
        on_delete=models.PROTECT,
        related_name='redemptions',
    )
    order = models.OneToOneField(
        ZeldaOrder,
        on_delete=models.PROTECT,
        related_name='truth_delta_credit_redemption',
    )
    credits_used = models.PositiveSmallIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']



class Subscription(models.Model):
    """
    Source of truth for a user's Stripe subscription lifecycle. Stripe
    webhooks write here; the fast, cheap `is_premium` boolean already checked
    throughout matchmaking/views.py (request_intro, export_search_csv, etc.)
    stays in sync with this via the webhook handler in billing/views.py.
    """

    class Plan(models.TextChoices):
        FOUNDER_PREMIUM = 'FOUNDER_PREMIUM', 'Founder Premium'
        INVESTOR_PREMIUM = 'INVESTOR_PREMIUM', 'Investor Premium'
        SELLER_PREMIUM = 'SELLER_PREMIUM', 'Seller Premium'
        BUYER_PREMIUM = 'BUYER_PREMIUM', 'Buyer Premium'
        INVESTOR_FIRM = 'INVESTOR_FIRM', 'Investor Firm'

    class Status(models.TextChoices):
        ACTIVE = 'active', 'Active'
        PAST_DUE = 'past_due', 'Past Due'
        CANCELED = 'canceled', 'Canceled'
        INCOMPLETE = 'incomplete', 'Incomplete'

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='subscriptions',
    )
    plan = models.CharField(max_length=20, choices=Plan.choices)
    stripe_customer_id = models.CharField(max_length=255)
    stripe_subscription_id = models.CharField(max_length=255, unique=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.INCOMPLETE)
    current_period_end = models.DateTimeField(null=True, blank=True)
    # Cancelling here asks Stripe to stop at the end of the period the customer
    # already paid for, so access is never taken away mid-period. Stripe remains
    # the source of truth; this mirrors it so the billing page can say what ends
    # and when without a round trip.
    cancel_at_period_end = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(fields=['user', 'status']),
        ]

    def __str__(self):
        return f"{self.user.username} — {self.get_plan_display()} ({self.status})"

    @property
    def is_active(self):
        return self.status == self.Status.ACTIVE


class SubscriptionConsent(models.Model):
    """
    What the customer was told about the recurring charge, and when they agreed.

    Federal law is ROSCA since the FTC's click-to-cancel rule was vacated in
    July 2025, and the strictest state rules (California's amended ARL) ask for
    affirmative consent to the renewal terms, kept on the record. Storing the
    exact text shown — rather than a version number pointing at wording that may
    since have changed — is the point: this row is the evidence of what was
    actually on screen when the box was ticked.

    Written before checkout starts. `billing_state` is filled in afterwards from
    Stripe's billing address, which is the authoritative jurisdiction and is only
    known once the customer has entered it.
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='subscription_consents',
    )
    plan = models.CharField(max_length=20)
    price_usd = models.PositiveIntegerField()
    interval = models.CharField(max_length=20, default='month')
    terms_text = models.TextField(help_text="The exact disclosure shown when consent was given")
    agreed_at = models.DateTimeField(auto_now_add=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    stripe_checkout_session_id = models.CharField(max_length=255, blank=True)
    billing_country = models.CharField(max_length=2, blank=True)
    billing_state = models.CharField(max_length=64, blank=True)

    class Meta:
        ordering = ['-agreed_at']
        indexes = [models.Index(fields=['user', '-agreed_at'])]

    def __str__(self):
        return f"{self.user.username} agreed to {self.plan} at {self.agreed_at:%Y-%m-%d}"


class ZeldaReleaseOptIn(models.Model):
    """A signed-in user asked to hear when a Coming Soon Zelda product launches.

    One row per user and product, so repeat submissions change nothing. When a
    product is released, billing.zelda_release.notify_release() sends each
    opted-in user one in-app notification (the existing notifications app) and
    stamps notified_at so it is never sent twice.
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='zelda_release_opt_ins',
    )
    product = models.CharField(max_length=40)
    created_at = models.DateTimeField(auto_now_add=True)
    notified_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']
        constraints = [models.UniqueConstraint(fields=['user', 'product'], name='zelda_release_opt_in_once')]

    def __str__(self):
        return f"{self.user.username} → {self.product}"


class StripeCheckoutRecord(models.Model):
    """What happened to one Stripe Checkout session, for launch payment analytics.

    Written when a session is opened and from signed Stripe webhooks. It never
    grants access or changes an order: the billing handlers stay the source of
    truth for fulfilment. Times are Stripe's event times, never processing times,
    and the earliest time wins so duplicate or out-of-order deliveries are harmless.
    """

    OPEN, PENDING, PAID, NO_PAYMENT, FAILED, EXPIRED = (
        'open', 'pending', 'paid', 'no_payment_required', 'payment_failed', 'expired')
    STATES = [
        (OPEN, 'Open'), (PENDING, 'Completed, awaiting delayed payment'), (PAID, 'Paid'),
        (NO_PAYMENT, 'Completed, no payment required'), (FAILED, 'Completed, delayed payment failed'),
        (EXPIRED, 'Expired'),
    ]

    stripe_session_id = models.CharField(max_length=255, unique=True)
    livemode = models.BooleanField()
    mode = models.CharField(max_length=20, blank=True)
    purpose = models.CharField(max_length=40, blank=True)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                             related_name='stripe_checkout_records')
    stripe_customer_id = models.CharField(max_length=255, blank=True)
    stripe_subscription_id = models.CharField(max_length=255, blank=True)
    amount_total = models.PositiveIntegerField(null=True, blank=True)
    currency = models.CharField(max_length=3, blank=True)
    state = models.CharField(max_length=24, choices=STATES, default=OPEN)
    opened_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    paid_at = models.DateTimeField(null=True, blank=True)
    failed_at = models.DateTimeField(null=True, blank=True)
    expired_at = models.DateTimeField(null=True, blank=True)
    recorded_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [models.Index(fields=['user', 'livemode'])]

    def __str__(self):
        return f"{self.stripe_session_id} ({self.state})"


class StripeInvoicePayment(models.Model):
    """One paid Stripe invoice, keyed by invoice ID, for launch payment analytics.

    The customer and subscription IDs are stored as Stripe sent them and matched
    to a user when the dashboard reads them, so an invoice that arrives before
    its checkout.session.completed event is still attributed.

    invoice.paid also fires when an invoice is marked paid outside Stripe, and
    the event cannot say so. A positive live invoice is therefore stored as
    pending and verified later by a background task that asks Stripe for
    amount_paid_off_stripe; only a verified, positive amount_collected counts.
    """

    PENDING = 'pending'
    VERIFIED = 'verified'
    REJECTED = 'rejected'
    NOT_NEEDED = 'not_needed'
    VERIFICATION_STATES = [
        (PENDING, 'Awaiting Stripe verification'),
        (VERIFIED, 'Verified with Stripe'),
        (REJECTED, "Stripe's answer did not match the event"),
        (NOT_NEEDED, 'No lookup needed (Sandbox or $0)'),
    ]

    stripe_invoice_id = models.CharField(max_length=255, unique=True)
    livemode = models.BooleanField()
    stripe_customer_id = models.CharField(max_length=255, blank=True)
    stripe_subscription_id = models.CharField(max_length=255, blank=True)
    amount_paid = models.PositiveIntegerField(help_text='amount_paid as the invoice.paid event reported it')
    amount_collected = models.PositiveIntegerField(
        null=True, blank=True, help_text='Paid through Stripe (amount_paid minus amount_paid_off_stripe), once verified')
    currency = models.CharField(max_length=3, blank=True)
    billing_reason = models.CharField(max_length=40, blank=True)
    paid_at = models.DateTimeField(help_text="Stripe's own payment time; verification never changes it")
    verification = models.CharField(max_length=12, choices=VERIFICATION_STATES, default=PENDING)
    verification_attempts = models.PositiveIntegerField(default=0)
    next_verification_at = models.DateTimeField(null=True, blank=True)
    last_verification_error = models.CharField(max_length=200, blank=True)
    verified_at = models.DateTimeField(null=True, blank=True)
    recorded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=['stripe_customer_id']), models.Index(fields=['stripe_subscription_id']),
                   models.Index(fields=['verification', 'next_verification_at'])]

    def __str__(self):
        return f"{self.stripe_invoice_id} ({self.amount_paid} {self.currency}, {self.verification})"
