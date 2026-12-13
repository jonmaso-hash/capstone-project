import re
import uuid
import hashlib
import secrets
from django.db import models
from django.db.models import Q
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import FileExtensionValidator
from django.contrib.auth.models import User
from django.contrib.auth.hashers import make_password, check_password
from django.utils import timezone
from datetime import timedelta
from pgvector.django import VectorField
from .validators import MaxFileSizeValidator
from .currencies import CURRENCY_CHOICES

REVIEW_STATUS_CHOICES = [
    ('APPROVED', 'Approved'),
    ('PENDING', 'Pending Review'),
    ('DENIED', 'Denied'),
]

# Founder/Seller Premium's monthly highlight perk — a 24-hour visibility
# boost the owner can trigger once every 30 days, replacing the old "full
# counterpart identity in digest" benefit (which let founders/sellers
# identify and solicit investors/buyers directly, off-platform).
HIGHLIGHT_DURATION = timedelta(hours=24)
HIGHLIGHT_COOLDOWN = timedelta(days=30)

# A founder/seller gets a free 24-hour window to fix typos/refine their
# vector-field answers right after saving — editing again inside that window
# just pushes the window out another 24 hours rather than starting the
# 30-day lock early. The 30-day lock only actually begins once 24 hours
# pass with no further edits.
VECTOR_FIELD_EDIT_GRACE_PERIOD = timedelta(hours=24)
VECTOR_FIELD_LOCK_DURATION = timedelta(days=30)

# "Profile complete" is measured everywhere (analytics.py's funnel,
# growth_metrics.py's platform insights) as description_vector__isnull=False.
# Without a floor, a one-word description ("test", "TBD") used to count as
# complete the instant the post_save signal saw any non-empty text at all.
# 10 words is deliberately low — just enough to exclude placeholder text
# without rejecting a real, if brief, one-sentence description.
MIN_FOUNDER_DESCRIPTION_WORDS = 10


def founder_description_meets_word_count(description):
    """Gates AI match-vector generation for Application.description (and
    therefore the 'profile complete' signal derived from description_vector
    everywhere it's read) on a minimum word count."""
    return bool(description) and len(description.split()) >= MIN_FOUNDER_DESCRIPTION_WORDS


class ApplicationQuerySet(models.QuerySet):
    def discoverable(self):
        """
        The one place every bulletin board/matchmaking/search surface should
        filter through — private (incognito) profiles were already excluded
        everywhere via is_private=False; archived profiles (a founder
        between ventures, pausing fundraising) now get the same treatment
        without needing every call site updated by hand.
        """
        return self.filter(is_private=False, archived_at__isnull=True, is_internal_profile=False)


class Application(models.Model):
    # Fields that feed the AI match vector — editing any of these re-locks
    # the group for 30 days (see vector_fields_locked below).
    VECTOR_FIELDS = ['description', 'sector', 'stage', 'extra_info', 'reason_for_capital', 'geography']

    objects = ApplicationQuerySet.as_manager()
    reporting_currency = models.CharField(max_length=3, blank=True, default='', choices=CURRENCY_CHOICES,
        help_text='The reporting currency for every money amount on this profile. Choose only after confirming all amounts use it.')

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='match_founder_profile'
    )
    
    pitch_video = models.FileField(
        upload_to='pitch_videos/%Y/%m/',
        blank=True,
        null=True,
        validators=[
            FileExtensionValidator(allowed_extensions=['mp4', 'mov', 'webm']),
            MaxFileSizeValidator(max_mb=200),
        ],
        help_text="Upload a short 1-3 minute video pitch (MP4, MOV, WEBM). Max 200MB."
    )
    
    allow_direct_messages = models.BooleanField(
        default=False, 
        help_text="If True, verified users can bypass the matchmaking radar to initiate a Deal Room chat."
    )
    
    geography = models.CharField(
    max_length=255,
    blank=True,
    null=True
    )

    description_embedding = models.JSONField(
    blank=True,
    null=True
    )
    
    zelda_summary = models.TextField(
    blank=True,
    null=True
)

    zelda_risk_assessment = models.TextField(
    blank=True,
    null=True
)

    zelda_last_analysis = models.DateTimeField(
    blank=True,
    null=True
)
    
    description_vector = models.JSONField(blank=True, null=True)

    # Multi-vector chunking — additive, additional to description_vector
    # above (which stays exactly as-is and keeps serving every existing
    # call site unchanged). Each chunk is embedded from a specific,
    # already-existing free-text/structured field rather than an invented
    # category with no source text. Populated lazily by matchmaking/signals.py,
    # same pattern as description_vector.
    problem_solution_vector = models.JSONField(blank=True, null=True, help_text="Embedding of 'description' (Executive Summary).")
    capital_plan_vector = models.JSONField(blank=True, null=True, help_text="Embedding of 'reason_for_capital'.")
    market_context_vector = models.JSONField(blank=True, null=True, help_text="Embedding of sector/stage/geography combined.")

    # Postgres-only ANN fast path — a real pgvector column (fixed 768-dim,
    # separate from the full-size description_vector above) with an HNSW
    # index, used by find_similar_startups to avoid an O(n) Python cosine
    # scan at scale. On SQLite this field exists in Django's model state but
    # has no underlying column (see migration 0049) — nothing outside the
    # postgres-guarded code path in find_similar_startups/signals.py may
    # touch it.
    description_vector_pg = VectorField(dimensions=384, blank=True, null=True)

    # Basic Info
    company_name = models.CharField(max_length=255)
    company_website = models.URLField(max_length=500, blank=True, null=True)
    founder_name = models.CharField(max_length=255)
    email = models.EmailField(max_length=254)
    phone_number = models.CharField(max_length=50, blank=True, null=True)
    linkedin_url = models.URLField(max_length=500, blank=True, null=True)
    
    
    # Fields causing FieldError
    description = models.TextField(verbose_name="Executive Summary")
    reason_for_capital = models.TextField(blank=True, null=True)
    extra_info = models.TextField(blank=True, null=True)
    pitch_deck = models.FileField(
        upload_to='decks/',
        validators=[FileExtensionValidator(['pdf', 'pptx']), MaxFileSizeValidator(max_mb=25)],
        blank=True, null=True,
    )
    prior_amount_raised = models.DecimalField(max_digits=15, decimal_places=2, default=0)
    company_size = models.PositiveIntegerField(null=True, blank=True) # Alias to fix FieldError
    
    # Zelda AI Engine Fields
    sector = models.CharField(max_length=100, default='Other')
    stage = models.CharField(max_length=100, default='Seed')
    raising_amount = models.DecimalField(max_digits=15, decimal_places=2, default=0)
    current_revenue = models.DecimalField(max_digits=15, decimal_places=2, null=True, blank=True)
    # What period current_revenue covers. Blank means unknown -- every row
    # saved before this field existed, and any figure written by a path that
    # does not ask (see set_current_revenue). Never inferred or backfilled:
    # an unknown period stays unknown.
    #
    # 'arr' is a revenue METRIC, not a period, kept here as the smallest
    # change. A later split into period + metric maps it mechanically to
    # (annual, recurring). Nothing annualizes or converts between these.
    REVENUE_PERIOD_CHOICES = [
        ('monthly', 'Monthly'),
        ('annual', 'Annual (a full fiscal year)'),
        ('ttm', 'Trailing 12 months'),
        ('arr', 'Annual recurring run-rate (ARR)'),
    ]
    revenue_period = models.CharField(max_length=10, choices=REVENUE_PERIOD_CHOICES, blank=True, default='')
    # The date the figure was true, as the founder states it. Optional.
    revenue_as_of = models.DateField(null=True, blank=True)
    monthly_burn_rate = models.DecimalField(max_digits=15, decimal_places=2, null=True, blank=True)
    team_size = models.PositiveIntegerField(null=True, blank=True)
    years_in_business = models.PositiveIntegerField(default=0)
    
    # Metadata
    is_private = models.BooleanField(default=False)
    is_internal_profile = models.BooleanField(
        default=False,
        db_index=True,
        help_text=(
            "Staff-only test/demo/audit profile. Internal profiles remain usable by "
            "their owner and by explicit Zelda workflows, but are excluded from "
            "marketplace discovery, matching, public feeds, and Explore."
        ),
    )
    # Per-field disclosure, {field_name: level}. Absent keys fall back to the
    # declared default in NEW_PROFILE_FIELD_VISIBILITY -- never to PUBLIC. See
    # can_view_profile_field, the single authority every surface asks.
    field_visibility = models.JSONField(default=dict, blank=True)
    field_visibility_defaults_applied_at = models.DateTimeField(
        null=True, blank=True,
        help_text="When the one-time backfill wrote this profile's starting visibility. "
                  "Distinguishes 'migrated, then the founder cleared it' from 'never migrated', "
                  "which an empty field_visibility alone cannot.",
    )
    archived_at = models.DateTimeField(
        null=True, blank=True,
        help_text="Set when the founder archives this profile — hidden from discovery like is_private, "
                   "but distinct so the owner can tell 'paused' apart from 'incognito' and reactivate it.",
    )
    is_verified = models.BooleanField(default=False)
    is_premium = models.BooleanField(default=False, help_text="Founder Premium: Featured Placement on the bulletin board.")
    is_staff_featured = models.BooleanField(default=False, help_text="Staff-curated Featured Placement — independent of paid premium status.")
    is_hidden_by_staff = models.BooleanField(default=False, help_text="Hides this pitch deck/video from everyone except the owner and staff.")
    last_highlight_at = models.DateTimeField(
        null=True, blank=True,
        help_text="Founder Premium: last time the monthly 24-hour highlight boost was activated.",
    )
    review_status = models.CharField(max_length=20, choices=REVIEW_STATUS_CHOICES, default='APPROVED')
    denial_reason = models.TextField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True) # Fixes Admin E035
    updated_at = models.DateTimeField(auto_now=True)
    vector_fields_updated_at = models.DateTimeField(null=True, blank=True)
    # Separate from updated_at (which bumps on any field edit) — investors
    # care specifically about deck freshness, not "did they touch the form."
    pitch_deck_uploaded_at = models.DateTimeField(null=True, blank=True)

    # Pitch Videos section — social actions on pitch_video (above), each
    # independently disable-able by the owner via pitch_video_*_enabled so
    # a founder can keep the engagement mechanics social-media users expect
    # without being forced into all of them.
    pitch_video_likes = models.ManyToManyField(
        settings.AUTH_USER_MODEL, related_name='liked_founder_pitch_videos', blank=True
    )
    pitch_video_saves = models.ManyToManyField(
        settings.AUTH_USER_MODEL, related_name='saved_founder_pitch_videos', blank=True
    )
    pitch_video_comments_enabled = models.BooleanField(default=True)
    pitch_video_shares_enabled = models.BooleanField(default=True)
    pitch_video_show_like_count = models.BooleanField(default=True)
    pitch_video_notify_on_comments = models.BooleanField(default=True)
    PITCH_VIDEO_VISIBILITY_CHOICES = [
        ('SITE_WIDE', 'Everyone (Pitch Videos section)'),
        ('ROLE_ONLY', 'Investors only'),
        ('PROFILE_ONLY', 'Off — profile page only'),
    ]
    pitch_video_visibility = models.CharField(
        max_length=20, choices=PITCH_VIDEO_VISIBILITY_CHOICES, default='SITE_WIDE'
    )

    zelda_score = models.DecimalField(max_digits=5, decimal_places=2, default=0.00)
    runway_months = models.DecimalField(max_digits=5, decimal_places=1, null=True, blank=True, default=None)

    def save(self, *args, **kwargs):
        # Validated here rather than in clean(): full_clean() is not called on
        # save, so a view assigning field_visibility directly would otherwise
        # persist an unknown key or a bogus level unchecked. A stored value the
        # authority does not recognise falls back to the field's default, so
        # this is about rejecting mistakes loudly rather than about safety.
        validate_profile_field_visibility(self.field_visibility)
        super().save(*args, **kwargs)

    @property
    def vector_fields_complete(self):
        """
        True only when every VECTOR_FIELDS entry has a real value. The lock
        is meant to keep the matching algorithm stable once an investor can
        actually see a real, fully-formed profile — locking a half-filled
        profile just penalizes someone still onboarding and serves no
        anti-gaming purpose, since there's nothing stable to protect yet.
        """
        return all(getattr(self, field) for field in self.VECTOR_FIELDS)

    @property
    def vector_fields_locked(self):
        if not self.vector_fields_complete:
            return False
        if not self.vector_fields_updated_at:
            return False
        grace_ends_at = self.vector_fields_updated_at + VECTOR_FIELD_EDIT_GRACE_PERIOD
        now = timezone.now()
        if now < grace_ends_at:
            return False
        return now < grace_ends_at + VECTOR_FIELD_LOCK_DURATION

    @property
    def vector_fields_unlock_at(self):
        if not self.vector_fields_complete:
            return None
        if not self.vector_fields_updated_at:
            return None
        return self.vector_fields_updated_at + VECTOR_FIELD_EDIT_GRACE_PERIOD + VECTOR_FIELD_LOCK_DURATION

    def set_current_revenue(self, value):
        """
        Assign the revenue amount from a path that does not ask for its period
        (the Zelda dashboard sliders, the direct-upload API). If the amount
        actually changes, the stored period and as-of date no longer describe
        it, so they become unknown rather than silently attaching to the new
        figure. An unchanged amount keeps them. Does not save.
        """
        from decimal import Decimal, InvalidOperation
        try:
            new = Decimal(str(value)) if value not in (None, '') else None
        except (InvalidOperation, ValueError):
            new = value     # unparseable: certainly not the stored amount
        if new != self.current_revenue:
            self.revenue_period = ''
            self.revenue_as_of = None
        self.current_revenue = value

    @property
    def completion_percentage(self):
        """Dynamically computes the data density score for the Zelda AI matrix."""
        tracked_fields = [
            self.company_name, self.company_website, self.founder_name,
            self.email, self.phone_number, self.description, self.sector,
            self.stage, self.raising_amount, self.current_revenue, self.pitch_deck
        ]
        filled_fields = sum(1 for field in tracked_fields if field)
        return int((filled_fields / len(tracked_fields)) * 100)

    @property
    def approximate_founding_year(self):
        """
        years_in_business ("Years Since Founding") stays a plain duration
        count — no schema change — but the profile display wants an actual
        year, so this derives one. Approximate because a duration entered at
        any point during the year rounds to the same value; good enough for
        display, not used anywhere in scoring.
        """
        if not self.years_in_business:
            return None
        return timezone.now().year - self.years_in_business

    @property
    def funding_stage(self):
        """Alias property to ensure seamless template compatibility across app contexts."""
        return self.stage

    @property
    def location(self):
        return self.geography

    @property
    def is_highlighted(self):
        return bool(self.last_highlight_at) and timezone.now() - self.last_highlight_at < HIGHLIGHT_DURATION

    @property
    def can_activate_highlight(self):
        if not self.is_premium:
            return False
        if not self.last_highlight_at:
            return True
        return timezone.now() - self.last_highlight_at >= HIGHLIGHT_COOLDOWN

    def activate_highlight(self):
        self.last_highlight_at = timezone.now()
        self.save(update_fields=['last_highlight_at'])

    @property
    def is_archived(self):
        return self.archived_at is not None

    def archive(self):
        """Hides from discovery (see ApplicationQuerySet.discoverable) while keeping every
        document, Zelda report, and Truth Delta history intact — reversible via unarchive()."""
        self.archived_at = timezone.now()
        self.save(update_fields=['archived_at'])

    def unarchive(self):
        self.archived_at = None
        self.save(update_fields=['archived_at'])

    # Canonical Verified Funded helpers — the ONLY thing allowed to produce
    # these is a Connection that reached the mutually-confirmed 'FUNDED'
    # state (see connection_action_view's FUNDED/CONFIRM_FUNDED/DENY_FUNDED
    # handling). Never derive this from a profile field, user-entered text,
    # uploaded document, or AI inference — Zelda can analyze a transaction,
    # but only the counterparty-confirmed status can verify one. Read
    # straight off the querysets rather than a cached counter so there is
    # no duplicated state to drift out of sync.
    @property
    def verified_funding_count(self):
        return self.connections.filter(status='FUNDED').count()

    @property
    def has_verified_funding(self):
        return self.connections.filter(status='FUNDED').exists()

    def to_foundry_envelope(self):
        return {
        "origin": "application",
        "timestamp": self.updated_at.isoformat(),
        "payload": {
            "company_name": self.company_name,
            "sector": self.sector,
            "stage": self.stage,
            "raising_amount": float(self.raising_amount),
            "completion_percentage": self.completion_percentage,
        }
    }

    class Meta:
        # is_private + review_status are filtered together on every single
        # matching/dashboard/bulletin-board query in the app (founder_dashboard,
        # investor_dashboard, founder_bulletin_board, global_search, etc.) —
        # this is the single most-repeated query shape in the whole codebase.
        indexes = [
            models.Index(fields=['is_private', 'review_status']),
        ]


class InvestorApplicationQuerySet(models.QuerySet):
    def discoverable(self):
        """See ApplicationQuerySet.discoverable — same is_private/archived_at pattern."""
        return self.filter(is_private=False, archived_at__isnull=True, is_internal_profile=False)


class InvestorApplication(models.Model):
    """
    Investor Profile Mandate Engine
    Manages search priority targets and ticket capacities for venture funds and angels.
    """
    objects = InvestorApplicationQuerySet.as_manager()
    reporting_currency = models.CharField(max_length=3, blank=True, default='', choices=CURRENCY_CHOICES,
        help_text='The reporting currency for every money amount on this profile. Choose only after confirming all amounts use it.')

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="match_investor_profile"  # Matches views.py getattr lookups
    )
    allow_direct_messages = models.BooleanField(
        default=False,
        help_text="If True, verified users can bypass the matchmaking radar to initiate a Deal Room chat."
    )
    portfolio_raw_text = models.TextField(
    blank=True,
    null=True
    )

    focus_embedding = models.JSONField(
    blank=True,
    null=True
    )
    
    investment_thesis_summary = models.TextField(
    blank=True,
    null=True
    )

    last_portfolio_analysis = models.DateTimeField(
    blank=True,
    null=True
    )
    
    location = models.CharField(
    max_length=255,
    blank=True,
    null=True
    )
    
    full_name = models.CharField(max_length=255)
    email = models.EmailField(max_length=254)
    phone = models.CharField(max_length=50, blank=True, null=True)
    company_name = models.CharField(max_length=255)
    website = models.URLField(max_length=500, blank=True, null=True)
    linkedin_url = models.URLField(max_length=500, blank=True, null=True)
    
    # Focus Metrics for Similarity Processing Layouts
    investment_focus = models.TextField()
    investment_stage = models.CharField(max_length=100)
    investment_amount = models.CharField(max_length=100, default='Unspecified', verbose_name="Target Ticket Size")
    # Structured, optional hard-filter counterpart to investment_amount's free
    # text above — mirrors BuyerApplication's budget_min/max, which made this
    # exact tradeoff for the same reason (deal-economics matching needs real
    # numbers). Null means "not declared", which fails the hard filter open
    # rather than excluding anyone.
    ticket_size_min = models.DecimalField(max_digits=15, decimal_places=2, null=True, blank=True, verbose_name="Minimum Check Size")
    ticket_size_max = models.DecimalField(max_digits=15, decimal_places=2, null=True, blank=True, verbose_name="Maximum Check Size")
    # Zelda AI Cache Layer Vectors
    focus_vector = models.JSONField(blank=True, null=True, help_text="Stores embeddings array")

    # Multi-vector chunking — additive, additional to focus_vector above
    # (which stays exactly as-is for every existing call site). Embedded
    # from investment_thesis_summary, falling back to investment_focus when
    # blank, since not every investor fills in the optional thesis summary.
    thesis_vector = models.JSONField(blank=True, null=True, help_text="Embedding of investment_thesis_summary (or investment_focus if blank).")
    # Asymmetric weights an investor sets themselves — "if my profile
    # emphasizes X, weigh X higher." Not normalized to sum to 1 in the DB.
    #
    # NOTHING CONSUMES THESE. The Match Score contract's semantic component
    # (matchmaking/match_components.py::semantic_signal) compares whole-
    # profile vectors and never reads the chunk vectors above or these
    # weights, so an investor who sets them changes nothing. The only
    # reader, get_weighted_chunk_score, was deleted with the legacy blends
    # it served.
    #
    # The fields and their form section are kept deliberately, so the
    # inconsistency stays visible rather than being resolved by default:
    # either chunk-level preferences get wired into the contract, or the
    # fields and the "Advanced matching preferences" section come out.
    # Both are product decisions and neither belongs in a cleanup PR.
    weight_problem_solution = models.FloatField(default=0.334, help_text="How much to weigh problem/solution fit (0-1).")
    weight_capital_plan = models.FloatField(default=0.333, help_text="How much to weigh capital-plan/use-of-funds fit (0-1).")
    weight_market_context = models.FloatField(default=0.333, help_text="How much to weigh sector/stage/geography fit (0-1).")

    # Postgres-only ANN twin of focus_vector — see Application.description_vector_pg
    # for the full rationale. No consumer wired yet (find_similar_startups is
    # founder-to-founder only); this exists so an investor-to-investor
    # lookalike search can reuse the same HNSW-indexed column later without
    # another migration.
    focus_vector_pg = VectorField(dimensions=384, blank=True, null=True)

    # Visibility and Log Infrastructure
    is_private = models.BooleanField(default=False)
    is_internal_profile = models.BooleanField(
        default=False,
        db_index=True,
        help_text=(
            "Staff-only test/demo/audit profile. Internal profiles remain usable by "
            "their owner and by explicit Zelda workflows, but are excluded from "
            "marketplace discovery, matching, public feeds, and Explore."
        ),
    )
    archived_at = models.DateTimeField(
        null=True, blank=True,
        help_text="Set when the investor archives this mandate — hidden from discovery like is_private, "
                   "but distinct so the owner can tell 'paused' apart from 'incognito' and reactivate it.",
    )
    is_verified = models.BooleanField(default=False)
    is_premium = models.BooleanField(default=False, help_text="Premium tier: bypasses the daily outreach cap.")
    review_status = models.CharField(max_length=20, choices=REVIEW_STATUS_CHOICES, default='APPROVED')
    denial_reason = models.TextField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Investor Profile"
        verbose_name_plural = "Investor Profiles"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=['is_private', 'review_status']),
        ]
        
    def to_foundry_envelope(self):
        return {
        "origin": "investor_application",
        "timestamp": self.updated_at.isoformat(),
        "payload": {
            "company_name": self.company_name,
            "investment_focus": self.investment_focus,
            "investment_stage": self.investment_stage,
            "investment_amount": self.investment_amount,
            "completion_percentage": self.completion_percentage,
        }
    }
        
    @property
    def completion_percentage(self):
        """Dynamically computes the mandate specification density for recommendations."""
        tracked_fields = [
            self.full_name, self.email, self.phone, self.company_name,
            self.website, self.investment_focus, self.investment_stage,
            self.investment_amount
        ]
        filled_fields = sum(1 for field in tracked_fields if field)
        return int((filled_fields / len(tracked_fields)) * 100)

    @property
    def is_archived(self):
        return self.archived_at is not None

    def archive(self):
        self.archived_at = timezone.now()
        self.save(update_fields=['archived_at'])

    def unarchive(self):
        self.archived_at = None
        self.save(update_fields=['archived_at'])

    # Canonical Verified Funded helpers — mirrors Application's (see that
    # model's docstring for the invariant: only a counterparty-confirmed
    # Connection.status == 'FUNDED' may produce these, never a profile
    # field, claim, or AI inference).
    @property
    def verified_funding_count(self):
        return self.connections.filter(status='FUNDED').count()

    @property
    def has_verified_funding(self):
        return self.connections.filter(status='FUNDED').exists()

    def __str__(self):
        return f"{self.company_name} Investment Mandate ({self.full_name})"


class Connection(models.Model):
    """
    Handshake Request Mapping Architecture
    Tracks platform introductions between investors and founders.
    """
    investor = models.ForeignKey(InvestorApplication, on_delete=models.CASCADE, related_name="connections")
    founder = models.ForeignKey(Application, on_delete=models.CASCADE, related_name="connections")
    status = models.CharField(max_length=50, default="pending")
    initiated_by = models.CharField(
        max_length=20,
        choices=[('INVESTOR', 'Investor'), ('FOUNDER', 'Founder'), ('STAFF', 'Staff (Manual Intro)')],
        default='INVESTOR',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    # Deliberately separate from updated_at, which is NOT a reliable proxy
    # for these — Deal Pulse's toggle_deal_attention/update_deal_notes both
    # explicitly touch updated_at on notes/attention edits that can happen
    # long after acceptance (or after FUNDED), so updated_at drifts. Only
    # connection_action_view sets these, exactly once each, at the real
    # transition — see get_deal_activity_timeline in deal_activity.py,
    # which needs a genuinely provable timestamp for these two events.
    accepted_at = models.DateTimeField(null=True, blank=True)
    funded_at = models.DateTimeField(null=True, blank=True)

    # Deal Pulse — investor's own manual triage on top of the connection's
    # actual status, plus private working notes.
    needs_attention = models.BooleanField(default=False)
    notes = models.TextField(blank=True)

    class Meta:
        unique_together = ("investor", "founder")
        verbose_name = "Platform Connection"
        verbose_name_plural = "Platform Connections"


class MatchFeedback(models.Model):
    """
    Engagement Logging Matrix
    Stores user interaction votes (upvotes/downvotes) to fine-tune recommendation systems.
    """
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    application = models.ForeignKey(Application, on_delete=models.CASCADE, related_name="feedback")
    investor = models.ForeignKey(InvestorApplication, on_delete=models.CASCADE, related_name="feedback")
    vote = models.IntegerField(choices=[(1, "Upvote"), (-1, "Downvote")])
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Match Feedback"
        verbose_name_plural = "Match Feedbacks"


class InvestorShortlist(models.Model):
    """
    Investor-owned saved-company state.

    This is intentionally separate from MatchFeedback: "Relevant / Not
    Relevant" teaches recommendation quality, while Shortlist means "save this
    company for my own review." Neither action implies the other.
    """
    investor = models.ForeignKey(
        InvestorApplication,
        on_delete=models.CASCADE,
        related_name="shortlist_entries",
    )
    application = models.ForeignKey(
        Application,
        on_delete=models.CASCADE,
        related_name="shortlisted_by",
    )
    saved_at = models.DateTimeField(auto_now_add=True)
    note = models.TextField(blank=True)

    class Meta:
        ordering = ["-saved_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["investor", "application"],
                name="unique_investor_shortlist_entry",
            ),
        ]

    def __str__(self):
        return f"{self.investor} saved {self.application}"


class AIMatch(models.Model):
    """
    Cached RAW SEMANTIC SIMILARITY for one investor<->founder pair — kept
    fresh by matchmaking/match_cache.py whenever either side's vector
    changes or the founder logs a milestone.

    `score` here is cosine similarity x100 and nothing else: no rule
    signals, no basis, no band. It is an INPUT to the Match Score
    contract (matchmaking/match_score.py), never a synonym for it, and
    must never be rendered as "% fit" or compared against a match
    threshold. Observed range across the whole database is 0-41.6, which
    is why the two thresholds that were once set against it — the weekly
    digest at 50 and priority alerts at 80 — could never fire.

    Consumers ask for the pairing and its freshness here, then evaluate
    the contract to decide what the pairing is worth.

    last_changed_at/change_reason track *why* a row is fresh — separate
    from created_at, which only reflects when this pair was first scored —
    so the digest can say "founder completed a milestone" rather than
    showing a static number.

    A duplicate `confidence_score` column used to hold an exact copy of
    `score`. Nothing ever read it, and "confidence" collides with the
    report vocabulary settled in PRs #13-#17, where it means something
    specific and different. Removed rather than renamed.

    score_generated_at is separate again from last_changed_at: it updates
    on *every* recompute (matchmaking/match_cache.py::upsert_match), even
    when the score barely moves and last_changed_at deliberately doesn't
    bump (see SCORE_CHANGE_EPSILON) — so it answers "when was this number
    last verified against current data," while last_changed_at answers
    "when did something happen worth telling the user about." Conflating
    the two would make either question unanswerable.
    """
    investor = models.ForeignKey(InvestorApplication, on_delete=models.CASCADE, related_name="ai_matches")
    application = models.ForeignKey(Application, on_delete=models.CASCADE, related_name="ai_matches")
    score = models.DecimalField(
    max_digits=6,
    decimal_places=3
)
    match_reason = models.TextField(
    blank=True,
    null=True
)
    geography = models.CharField(

    max_length=255,

    blank=True,

    null=True

)

    created_at = models.DateTimeField(auto_now_add=True)
    score_generated_at = models.DateTimeField(null=True, blank=True)
    last_changed_at = models.DateTimeField(null=True, blank=True)
    change_reason = models.CharField(max_length=255, blank=True)

    class Meta:
        verbose_name = "AI Match"
        verbose_name_plural = "AI Matches"
        ordering = ["-score"]
        constraints = [
            models.UniqueConstraint(fields=['investor', 'application'], name='unique_investor_application_match'),
        ]

class ConnectionRequest(models.Model):
    founder = models.ForeignKey('Application', on_delete=models.CASCADE, related_name='inbound_requests')
    investor = models.ForeignKey('InvestorApplication', on_delete=models.CASCADE, related_name='outbound_requests')
    status = models.CharField(
        max_length=20, 
        choices=[('PENDING', 'Pending'), ('ACCEPTED', 'Accepted'), ('DECLINED', 'Declined')],
        default='PENDING'
    )
    created_at = models.DateTimeField(auto_now_add=True)
    

class PitchDeckViewSession(models.Model):
    """One row per browser session that opened a founder's pitch deck viewer."""
    founder = models.ForeignKey(Application, on_delete=models.CASCADE, related_name='deck_view_sessions')
    viewer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    client_session_id = models.CharField(max_length=64)
    started_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('founder', 'viewer', 'client_session_id')


class PitchDeckSlideTime(models.Model):
    """
    Append-only per-slide duration deltas reported by the viewer via sendBeacon.
    The client resets its local accumulator after each successful send, so these
    rows are incremental, not cumulative — analytics just SUM them per slide.
    """
    session = models.ForeignKey(PitchDeckViewSession, on_delete=models.CASCADE, related_name='slide_times')
    slide_number = models.PositiveIntegerField()
    duration_seconds = models.FloatField()
    recorded_at = models.DateTimeField(auto_now_add=True)


class PitchVideoView(models.Model):
    """
    One row per browser session that played a founder's pitch video —
    unlike PitchDeckSlideTime (append-only per-slide deltas), video has a
    single linear timeline, so this tracks the furthest playback position
    reached per session directly, updated in place as the viewer watches.
    """
    founder = models.ForeignKey(Application, on_delete=models.CASCADE, related_name='video_view_sessions')
    viewer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    client_session_id = models.CharField(max_length=64)
    video_duration_seconds = models.FloatField()
    max_watched_seconds = models.FloatField(default=0)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ('founder', 'viewer', 'client_session_id')


class ProfileView(models.Model):
    """
    Unified profile-view log covering all four account types. Founder/seller
    profile-view counts still primarily come from InvestorInterestEvent /
    AcquisitionInterestEvent (which predate this model and already have
    timestamps), so this exists to close two real gaps: investor/buyer had
    no view tracking at all, and nothing anywhere tracked time-on-page.
    """
    viewed_user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='profile_views_received')
    viewer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='profile_views_made')
    session_key = models.CharField(max_length=40, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    duration_seconds = models.FloatField(null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=['viewed_user', '-created_at']),
            models.Index(fields=['session_key']),
        ]


class MessageThread(models.Model):
    """
    Actual messages live in Stream Chat (external), so this is the local
    proxy for "have these two users ever messaged" — one row per unique
    pair, get-or-created wherever a chat channel is created. user_a/user_b
    are always stored in id order so the same pair can't create two rows
    regardless of who initiated.
    """
    user_a = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='message_threads_as_a')
    user_b = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='message_threads_as_b')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('user_a', 'user_b')

    @classmethod
    def log_thread(cls, user_1, user_2):
        if not user_1 or not user_2 or user_1.id == user_2.id:
            return
        lo, hi = sorted([user_1, user_2], key=lambda u: u.id)
        cls.objects.get_or_create(user_a=lo, user_b=hi)


class FundraisingLead(models.Model):
    """
    A founder's personal outreach tracker — most leads here won't be
    registered Interlink Foundry members, so this is deliberately decoupled
    from Connection (which represents a specific platform intro-request).
    """
    STAGE_CHOICES = [
        ('LEADS', 'Leads'),
        ('CONTACTED', 'Contacted'),
        ('MEETING_BOOKED', 'Meeting Booked'),
        ('DUE_DILIGENCE', 'Due Diligence'),
        ('TERM_SHEET', 'Term Sheet'),
    ]
    founder = models.ForeignKey(Application, on_delete=models.CASCADE, related_name='fundraising_leads')
    investor_name = models.CharField(max_length=255)
    firm_name = models.CharField(max_length=255, blank=True)
    contact_email = models.EmailField(blank=True)
    stage = models.CharField(max_length=20, choices=STAGE_CHOICES, default='LEADS')
    notes = models.TextField(blank=True)
    deleted_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-updated_at']

    def __str__(self):
        return f"{self.investor_name} ({self.get_stage_display()})"


class Follow(models.Model):
    # The person clicking the follow button
    follower = models.ForeignKey(
        settings.AUTH_USER_MODEL, 
        related_name='following_relationships', 
        on_delete=models.CASCADE
    )
    # The person being followed
    following = models.ForeignKey(
        settings.AUTH_USER_MODEL, 
        related_name='follower_relationships', 
        on_delete=models.CASCADE
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        # Prevents duplicate follow records in the database
        unique_together = ('follower', 'following')


class FounderMilestone(models.Model):
    """
    Founder-posted progress updates (revenue, customers, product launches,
    hiring). Investors following the founder are notified when one is posted.
    """
    MILESTONE_TYPES = [
        ('revenue', 'Revenue Milestone'),
        ('customers', 'Customer Milestone'),
        ('product_launch', 'Product Launch'),
        ('hiring', 'Hiring Update'),
        ('funding', 'Funding Update'),
        ('other', 'Other'),
    ]
    founder = models.ForeignKey(Application, on_delete=models.CASCADE, related_name='milestones')
    milestone_type = models.CharField(max_length=20, choices=MILESTONE_TYPES)
    title = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.founder.company_name}: {self.title}"

    def __str__(self):
        return f"{self.follower.username} follows {self.following.username}"
    
class InvestorInterestEvent(models.Model):
    """
    Silent background tracking of investor-founder interactions.
    Costs nothing to log now, becomes the foundation for Success
    Vector Score and outcome-based predictions later.
    """
    EVENT_TYPES = [
        ('video_play',        'Pitch Video Played'),
        ('view',              'Profile View'),
        ('thumbs_up',         'Thumbs Up'),
        ('thumbs_down',       'Thumbs Down'),
        ('analyze',           'Analyzed with Zelda'),
        ('memo_view',         'Viewed Intelligence Memo'),
        ('truth_delta_view',  'Viewed Truth Delta'),
        ('intro_request',     'Requested Introduction'),
        ('message_sent',      'Sent Direct Message'),
        ('funded',            'Deal Funded'),
    ]

    investor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='investor_events'
    )
    founder = models.ForeignKey(
        'matchmaking.Application',
        on_delete=models.CASCADE,
        related_name='interest_events'
    )
    event_type = models.CharField(max_length=20, choices=EVENT_TYPES)
    created_at = models.DateTimeField(auto_now_add=True)
    metadata = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['founder', '-created_at']),
            models.Index(fields=['investor', '-created_at']),
            models.Index(fields=['event_type']),
        ]

    def __str__(self):
        return f"{self.investor.username} → {self.founder.company_name} [{self.get_event_type_display()}]"


def log_investor_event(investor_user, founder_application, event_type, metadata=None):
    """
    Fire-and-forget event logger. Never breaks the calling view,
    even if logging itself fails.
    """
    from ops.impersonation import is_impersonating
    if is_impersonating():  # staff viewing as this user aren't the user
        return
    if not investor_user or not getattr(investor_user, 'is_authenticated', False):
        return
    if not founder_application:
        return
    try:
        InvestorInterestEvent.objects.create(
            investor=investor_user,
            founder=founder_application,
            event_type=event_type,
            metadata=metadata or {}
        )
    except Exception as e:
        import logging
        logging.getLogger(__name__).warning(f"Failed to log investor event: {str(e)}")


class APIKey(models.Model):
    """
    Enterprise API tier — lets external firms consume the public matchmaking
    data programmatically. Distinct from the internal SessionAuthentication/
    TokenAuthentication used by the site's own logged-in-user API calls.
    Keys are issued manually by staff via admin for now (no self-serve UI).
    """
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='api_keys')
    firm_name = models.CharField(max_length=255, help_text="External firm/organization this key belongs to")
    key_hash = models.CharField(max_length=64, unique=True, editable=False)
    key_suffix = models.CharField(max_length=4, editable=False)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_used_at = models.DateTimeField(null=True, blank=True)

    def save(self, *args, **kwargs):
        if not self.key_hash:
            raw_key = secrets.token_hex(32)
            self.key_hash = self.digest(raw_key)
            self.key_suffix = raw_key[-4:]
            self._issued_key = raw_key
        super().save(*args, **kwargs)

    @staticmethod
    def digest(raw_key):
        # Keys have 256 bits of randomness; SHA-256 supports indexed lookup
        # without storing a reusable credential or depending on SECRET_KEY.
        return hashlib.sha256(raw_key.encode('utf-8')).hexdigest()

    def take_issued_key(self):
        """Only available once on the instance that generated the key."""
        return self.__dict__.pop('_issued_key', None)

    def __str__(self):
        return f"{self.firm_name} (···{self.key_suffix})"


COMPANY_SUFFIXES_RE = re.compile(r'(inc|llc|corp|ltd|co|group|holdings)$')


def _normalize_company_string(s):
    """Lowercase, strip non-alphanumerics, then strip one trailing
    corporate suffix (Inc/LLC/Corp/etc.) if present. Never returns an
    empty string when the input had real content — falls back to the
    un-suffix-stripped form rather than over-stripping to ''."""
    normalized = re.sub(r'[^a-z0-9]', '', (s or '').lower())
    stripped = COMPANY_SUFFIXES_RE.sub('', normalized)
    return stripped if stripped else normalized


def company_matches_email_domain(company_name, email):
    """Lenient business-email check: normalized company name and the
    email's domain label (before the TLD) must overlap, either direction.
    "Interlink Foundry" matches interlinkfoundry.com, interlink.com, and
    foundryinc.com. Never raises on malformed input — just returns False."""
    if not company_name or not email or '@' not in email:
        return False
    domain = email.rsplit('@', 1)[-1]
    if '.' not in domain:
        return False
    domain_label = domain.split('.')[0]
    normalized_company = _normalize_company_string(company_name)
    normalized_domain = _normalize_company_string(domain_label)
    if not normalized_company or not normalized_domain:
        return False
    return normalized_domain in normalized_company or normalized_company in normalized_domain


def _resolve_company_name(user):
    """Which profile's company name governs the business-email check, for
    users who may have more than one role — same founder > investor >
    seller > buyer priority accounts/views.py::profile() already uses."""
    for attr in ('match_founder_profile', 'match_investor_profile', 'match_seller_profile', 'match_buyer_profile'):
        profile = getattr(user, attr, None)
        if profile:
            return profile.company_name
    return None


class BusinessEmailVerification(models.Model):
    """
    Evidence that the user controlled a mailbox whose domain matched the
    company name on their Interlink profile at verification time.

    This is deliberately narrower than the per-role is_verified flag and
    narrower than authority to represent the company. Completing this OTP
    flow does not mutate a role profile and does not establish ownership,
    title, employment, or legal authority. FK (not OneToOne) preserves past
    attempts for support/audit; callers should treat a VERIFIED row as the
    mailbox-control fact.
    """
    STATUS_CHOICES = [
        ('PENDING', 'Pending'),
        ('VERIFIED', 'Verified'),
        ('EXPIRED', 'Expired'),
        ('LOCKED', 'Locked'),
    ]

    MAX_ATTEMPTS = 5
    CODE_EXPIRY = timedelta(minutes=30)

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='business_email_verifications')
    business_email = models.EmailField(max_length=254)
    code_hash = models.CharField(max_length=128, editable=False)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default='PENDING')
    attempts = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    verified_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [models.Index(fields=['user', 'status'])]
        constraints = [models.UniqueConstraint(
            fields=['user'], condition=models.Q(status='PENDING'),
            name='one_pending_business_email_code',
        )]

    def save(self, *args, **kwargs):
        if not self.pk:
            if not self.code_hash and self.status == 'PENDING':
                raw_code = f"{secrets.randbelow(1000000):06d}"
                self.code_hash = make_password(raw_code)
                self._issued_code = raw_code
            if not self.expires_at:
                self.expires_at = timezone.now() + self.CODE_EXPIRY
        super().save(*args, **kwargs)

    def take_issued_code(self):
        return self.__dict__.pop('_issued_code', None)

    def matches_code(self, submitted_code):
        return (len(submitted_code) == 6 and submitted_code.isascii()
                and submitted_code.isdigit() and bool(self.code_hash)
                and check_password(submitted_code, self.code_hash))

    def __str__(self):
        return f"{self.user.username} — {self.business_email} [{self.status}]"


def business_email_verified(user):
    """Whether Interlink has a completed company-email OTP for this user."""
    if not user or not getattr(user, 'is_authenticated', False):
        return False
    return BusinessEmailVerification.objects.filter(user=user, status='VERIFIED').exists()


class CompanyRepresentationAttestation(models.Model):
    """
    A user's explicit statement that they are authorized to represent the
    named company on Interlink Foundry.

    This is a SELF-ATTESTATION, not independent verification by Interlink.
    It is intentionally separate from BusinessEmailVerification (mailbox
    control) and role-profile is_verified (staff/admin verification).
    History is preserved: updating or withdrawing an attestation closes the
    previous row instead of overwriting it.
    """
    RELATIONSHIP_CHOICES = [
        ('FOUNDER_OWNER', 'Founder / Owner'),
        ('OFFICER_EXECUTIVE', 'Officer / Executive'),
        ('EMPLOYEE', 'Employee'),
        ('INVESTOR_REPRESENTATIVE', 'Investor / Fund Representative'),
        ('BUYER_REPRESENTATIVE', 'Buyer / Acquirer Representative'),
        ('SELLER_REPRESENTATIVE', 'Seller Representative'),
        ('AUTHORIZED_ADVISOR', 'Authorized Advisor'),
        ('OTHER', 'Other'),
    ]

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='company_representation_attestations',
    )
    company_name = models.CharField(max_length=255)
    relationship = models.CharField(max_length=32, choices=RELATIONSHIP_CHOICES)
    role_title = models.CharField(max_length=255, blank=True)
    authorized_to_represent = models.BooleanField(default=False)
    attested_at = models.DateTimeField(auto_now_add=True)
    withdrawn_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-attested_at']
        indexes = [
            models.Index(fields=['user', 'withdrawn_at'], name='matchmaking_user_id_bdb29f_idx'),
            models.Index(fields=['company_name'], name='matchmaking_company_75861a_idx'),
        ]

    def __str__(self):
        state = 'active' if self.withdrawn_at is None else 'withdrawn'
        return f"{self.user.username} — {self.company_name} [{state}]"


def current_company_representation(user, company_name=None):
    """Return the user's current active self-attestation, if one exists."""
    if not user or not getattr(user, 'is_authenticated', False):
        return None
    qs = CompanyRepresentationAttestation.objects.filter(
        user=user,
        authorized_to_represent=True,
        withdrawn_at__isnull=True,
    )
    if company_name:
        qs = qs.filter(company_name__iexact=company_name)
    return qs.first()


class Firm(models.Model):
    """
    An investor-side team plan: one $5,000/mo subscription (billing/models
    .py's Subscription.Plan.INVESTOR_FIRM) covers up to MAX_SEATS investor
    seats. verified_domain is extracted from the founding member's own
    verified BusinessEmailVerification — the same self-serve verification
    pipeline individual users already go through, not a separate one — so
    a firm is just "everyone who's verified an email on this domain," and
    joining (see billing/views.py::join_firm) needs no separate approval.
    Each seat gets Investor Premium's monthly AI-analysis allowance but a
    higher weekly sub-cap (see zelda_api/quotas.py's FIRM_WEEKLY_CREDIT_
    FRACTION) since team diligence work is burstier than one person's.
    """
    MAX_SEATS = 100

    name = models.CharField(max_length=255)
    verified_domain = models.CharField(max_length=255, unique=True)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='owned_firm')
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.name} ({self.verified_domain})"


class FirmMembership(models.Model):
    """OneToOne on user — one firm per person. See Firm's docstring for the join rules."""
    firm = models.ForeignKey(Firm, on_delete=models.CASCADE, related_name='memberships')
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='firm_membership')
    joined_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.user.username} @ {self.firm.name}"


class DataRoomDocument(models.Model):
    """
    Founder-uploaded due-diligence document (cap table, financials, legal/IP).
    Deliberately not routed through zelda_api.DocumentSource — that model's
    status field is a chunking/embedding/analysis pipeline state machine,
    a poor fit for a document that is never meant to be AI-analyzed. Titles
    are visible to any connected investor (see can_view_data_room); whether
    the file itself needs a separate, founder-approved DataRoomAccessRequest
    depends on `visibility` (see can_download_data_room_document).
    """
    CATEGORY_CHOICES = [
        ('PITCH_DECK', 'Pitch Deck'),
        ('BUSINESS_PLAN', 'Business Plan'),
        ('MEMO', 'Memo'),
        ('ZELDA_REPORT', 'Zelda Report'),
        ('CAP_TABLE', 'Cap Table'),
        ('FINANCIALS', 'Financials'),
        ('CUSTOMER_METRICS', 'Customer Metrics'),
        ('REVENUE_BREAKDOWN', 'Revenue Breakdown'),
        ('CONTRACTS', 'Contracts'),
        ('LEGAL_IP', 'Legal / IP'),
        ('PRODUCT_ROADMAP', 'Product Roadmap'),
        ('TEAM_INFO', 'Team Information'),
        ('OTHER', 'Other'),
    ]
    # Per-document trust tier a founder can opt into, independent of
    # category. Defaults to today's exact behavior (INVESTOR_APPROVED) so
    # every pre-existing document and every founder who never touches this
    # field is completely unaffected. There's no separate "Public" tier —
    # can_view_data_room already gates the whole room to accepted-connection
    # investors (or owner/staff), so a document visible to anyone who can
    # see the room at all *is* MATCH_ONLY; a true public tier would mean
    # loosening that room-level gate, a separate decision.
    VISIBILITY_CHOICES = [
        ('MATCH_ONLY', 'Any Connected Investor — no approval needed'),
        ('INVESTOR_APPROVED', 'Requires Founder Approval'),
        ('NDA_REQUIRED', 'Requires Approval + NDA Acknowledgment'),
    ]
    founder = models.ForeignKey('matchmaking.Application', on_delete=models.CASCADE, related_name='data_room_documents')
    file = models.FileField(
        upload_to='data_room/',
        validators=[FileExtensionValidator(['pdf', 'docx', 'xlsx', 'csv', 'pptx']), MaxFileSizeValidator(max_mb=25)],
    )
    category = models.CharField(max_length=20, choices=CATEGORY_CHOICES, default='OTHER')
    visibility = models.CharField(max_length=20, choices=VISIBILITY_CHOICES, default='INVESTOR_APPROVED')
    label = models.CharField(max_length=255)
    size_bytes = models.PositiveBigIntegerField(null=True, blank=True, help_text='Stored file size for Data Room quota accounting.')
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['category', '-uploaded_at']

    def __str__(self):
        return f"{self.label} ({self.get_category_display()}) — {self.founder.company_name}"


class DataRoomReportLink(models.Model):
    """Private owner archive reference to an existing Zelda report.

    This grants no investor access. Destination views still check permission.
    """
    founder = models.ForeignKey('matchmaking.Application', on_delete=models.CASCADE, related_name='data_room_report_links')
    source_kind = models.CharField(max_length=12, choices=[('document', 'Document'), ('order', 'Order')])
    source_id = models.CharField(max_length=40)
    report_key = models.CharField(max_length=32)
    size_bytes = models.PositiveBigIntegerField(default=0)
    saved_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['founder', 'source_kind', 'source_id', 'report_key'],
                                               name='unique_data_room_report_link')]
        ordering = ['-saved_at']


class DataRoomAccessRequest(models.Model):
    """
    Per-(document, investor) approval gate — applies to INVESTOR_APPROVED
    and NDA_REQUIRED documents (MATCH_ONLY skips this entirely; see
    can_download_data_room_document). An investor sees document titles for
    any founder they're connected to, but downloading a specific file needs
    the founder's explicit approval for that one document — titles are not
    an automatic-access grant. Re-requesting after a DENIED resets the same
    row to PENDING rather than creating a duplicate (see unique_together).
    nda_accepted is only meaningful (and only enforced) for NDA_REQUIRED
    documents — see data_room_request_access, which requires it be set at
    request time for that tier.
    """
    STATUS_CHOICES = [('PENDING', 'Pending'), ('APPROVED', 'Approved'), ('DENIED', 'Denied')]

    document = models.ForeignKey(DataRoomDocument, on_delete=models.CASCADE, related_name='access_requests')
    investor = models.ForeignKey('matchmaking.InvestorApplication', on_delete=models.CASCADE, related_name='data_room_requests')
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default='PENDING')
    nda_accepted = models.BooleanField(default=False)
    requested_at = models.DateTimeField(auto_now_add=True)
    decided_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        unique_together = ('document', 'investor')

    def __str__(self):
        return f"{self.investor.company_name} → {self.document.label} [{self.status}]"


class DataRoomInformationRequest(models.Model):
    """
    Structured "please provide X" request — the mirror image of
    DataRoomAccessRequest, which asks for access to a document that
    already exists. An investor instead picks a category the founder
    hasn't uploaded anything for yet; the founder gets notified and
    either uploads a matching document (data_room_upload auto-fulfills
    any PENDING request in that category) or explicitly declines.
    Fulfilling a request only means the category now has *something* in
    the room — the investor still goes through the normal
    DataRoomAccessRequest flow to actually download that specific file.
    Re-requesting after FULFILLED/DECLINED resets the same row to PENDING
    rather than creating a duplicate (see unique_together) — covers the
    "we need updated financials six months later" case without a second
    row per ask.
    """
    STATUS_CHOICES = [('PENDING', 'Pending'), ('FULFILLED', 'Fulfilled'), ('DECLINED', 'Declined')]

    founder = models.ForeignKey('matchmaking.Application', on_delete=models.CASCADE, related_name='data_room_information_requests')
    investor = models.ForeignKey('matchmaking.InvestorApplication', on_delete=models.CASCADE, related_name='data_room_information_requests')
    category = models.CharField(max_length=20, choices=DataRoomDocument.CATEGORY_CHOICES)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default='PENDING')
    fulfilled_document = models.ForeignKey(
        DataRoomDocument, on_delete=models.SET_NULL, null=True, blank=True, related_name='fulfilled_information_requests'
    )
    requested_at = models.DateTimeField(auto_now_add=True)
    decided_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        unique_together = ('founder', 'investor', 'category')

    def __str__(self):
        return f"{self.investor.company_name} → {self.get_category_display()} [{self.status}]"


class DataRoomDocumentView(models.Model):
    """Append-only access log — every actual file download is a real
    due-diligence event worth recording distinctly, unlike
    PitchDeckViewSession's per-session dedup."""
    document = models.ForeignKey(DataRoomDocument, on_delete=models.CASCADE, related_name='view_log')
    viewer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name='data_room_views_made')
    created_at = models.DateTimeField(auto_now_add=True)


class ExternalDealRoom(models.Model):
    """
    The address of a data room the founder controls somewhere else — and
    nothing else.

    This is an interoperability option, not a replacement for Interlink-hosted
    storage. Interlink does provide secure document storage (see
    DataRoomDocument, the canonical stored-document record); this exists for
    users who already keep their materials with DocSend, Box, Dropbox or a
    Workspace drive and would rather share from there than upload a second copy.

    No file field, deliberately — but the reason is scoping, not a claim that
    Interlink should not hold documents. A model whose job is to hold a *link*
    must not also hold bytes, because then "who may access this" has two
    different answers depending on which half a caller happens to read.

    Interlink stores the link and decides who may read it. The provider stores
    the documents and decides who may open them. Those are two different
    authorizations and the UI must never let them be confused — revoking here
    hides the address, it does not reach into DocSend and cancel anything.

    One room per founder: this is "where my diligence materials live", not a
    per-counterparty folder. Who may see it is the grant table's job.
    """
    founder = models.OneToOneField(
        'matchmaking.Application', on_delete=models.CASCADE, related_name='external_deal_room'
    )
    title = models.CharField(max_length=255)
    provider = models.CharField(
        max_length=100, blank=True,
        help_text="Who hosts it — DocSend, Box, Dropbox, Google Drive. Free text: "
                  "naming providers in code would read as an endorsement of them.",
    )
    external_url = models.URLField(max_length=1000)
    description = models.TextField(blank=True)
    access_instructions = models.TextField(
        blank=True,
        help_text="How a granted investor gets in — e.g. 'request access with the "
                  "email on your Interlink profile'. Never put a password here.",
    )
    is_active = models.BooleanField(
        default=True,
        help_text="Unset to take the room down for everyone but the owner, without "
                  "deleting the grant history.",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    last_verified_at = models.DateTimeField(
        null=True, blank=True,
        help_text="When the OWNER last confirmed the link still works. Interlink never "
                  "fetches the URL to check — that would be a request to the provider on "
                  "the founder's behalf, and it would show up in their access logs as us.",
    )

    def __str__(self):
        return f"{self.title} — {self.founder.company_name}"


class ExternalDealRoomGrant(models.Model):
    """
    One investor's permission to see the address. Revoking sets revoked_at
    rather than deleting the row, because "who has ever held this link" is
    exactly the question a founder will need answered later, and a delete
    destroys the only record of it.

    Being connected is not a grant. An ACCEPTED connection lets an investor
    into the room to see what categories exist; the address is a credential and
    is handed over one investor at a time.
    """
    room = models.ForeignKey(ExternalDealRoom, on_delete=models.CASCADE, related_name='grants')
    investor = models.ForeignKey(
        'matchmaking.InvestorApplication', on_delete=models.CASCADE, related_name='external_deal_room_grants'
    )
    granted_at = models.DateTimeField(auto_now_add=True)
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        unique_together = ('room', 'investor')

    @property
    def is_active(self):
        return self.revoked_at is None

    def __str__(self):
        state = 'active' if self.is_active else 'revoked'
        return f"{self.investor.company_name} → {self.room.title} [{state}]"


class ExternalDealRoomEvent(models.Model):
    """
    Append-only trail of everything that changed who could read the address,
    plus every time someone did.

    It deliberately stores no URL. An audit log that keeps old links is a
    second copy of the credential, sitting in a table nobody thinks of as
    sensitive — so rotating a leaked link would leave the leaked value behind
    in the record of the rotation. The event says the link changed; what it
    changed from is gone.
    """
    ACTION_CHOICES = [
        ('CREATED', 'Room created'),
        ('URL_CHANGED', 'Link changed'),
        ('DETAILS_CHANGED', 'Details changed'),
        ('GRANTED', 'Access granted'),
        ('REVOKED', 'Access revoked'),
        ('DEACTIVATED', 'Room deactivated'),
        ('REACTIVATED', 'Room reactivated'),
        ('VIEWED', 'Link viewed'),
    ]

    room = models.ForeignKey(ExternalDealRoom, on_delete=models.CASCADE, related_name='events')
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True,
        related_name='external_deal_room_actions',
        help_text="Who did it.",
    )
    subject = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='external_deal_room_events_about',
        help_text="Who it was done to, for grant and revoke.",
    )
    action = models.CharField(max_length=20, choices=ACTION_CHOICES)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.get_action_display()} — {self.room_id} @ {self.created_at:%Y-%m-%d}"


def can_view_external_deal_room_url(request_user, room):
    """
    Whether this person may see the external room's address.

    Strictly narrower than can_view_data_room, which it defers to rather than
    re-deriving: the room gate decides who may be present at all, and this adds
    the founder's explicit, per-investor decision on top. A connected investor
    who has not been granted sees the room with the link withheld, which is the
    entire point of the feature.

    The owner and staff keep seeing it when the room is deactivated — an owner
    who cannot see a broken room cannot fix it.
    """
    if not room or not request_user or not request_user.is_authenticated:
        return False
    founder = room.founder
    if request_user == founder.user or request_user.is_staff:
        return True
    if not room.is_active:
        return False
    if not can_view_data_room(request_user, founder):
        return False
    investor_profile = getattr(request_user, 'match_investor_profile', None)
    if not investor_profile:
        return False
    return room.grants.filter(investor=investor_profile, revoked_at__isnull=True).exists()


# ---------------------------------------------------------------------------
# Profile field visibility
# ---------------------------------------------------------------------------
"""
What a founder discloses, to whom, field by field.

Three concepts that must not be conflated, because conflating the first and
third is what created the defect this replaces:

    internal data       values authorized Interlink systems may compute on
                        (matching, ranking, Zelda). Never restricted here.
    disclosure          whether a person may SEE a value.
    requester querying  whether a person may use a value as a FILTER dimension.

Hiding a value from display while leaving it filterable does not hide it: an
unconnected viewer could binary-search `?capital=` against
_filtered_public_applications and recover a hidden raise amount to the dollar.
So disclosure and querying are enforced together, by this one authority.

Three levels, deliberately not a role test. "Any investor account" is not
authorization -- the founder authorizes a *person*, by accepting a connection.

    PUBLIC      anyone, including anonymous, if the profile is discoverable
    CONNECTED   a party with an ACCEPTED connection to this founder
    PRIVATE     the owner and staff only

Named for profiles rather than founders: SellerApplication and the other role
models are expected to adopt this unchanged.
"""

# The founder Connection states in which the investor relationship is
# established. The lifecycle runs ACCEPTED -> FUNDED_PENDING -> FUNDED, and
# funding a company does not end the relationship: the investor who funded it
# is the last person who should lose sight of its figures.
#
# Named for what it means, not for what it currently contains. Everything that
# asks "is this investor connected to this founder?" -- field visibility on
# every path, and the deal workspace -- reads this one constant, so the answer
# cannot differ between pages. It did: the visibility authority copied
# can_view_data_room's ACCEPTED-only rule rather than the workspace's, and an
# investor lost sight of a founder's figures the moment they marked the deal
# funded, while the workspace itself stayed open.
#
# A new post-acceptance state belongs here, not in a new tuple somewhere else.
ESTABLISHED_FOUNDER_CONNECTION_STATES = ('ACCEPTED', 'FUNDED_PENDING', 'FUNDED')

FIELD_PUBLIC = 'PUBLIC'
FIELD_CONNECTED = 'CONNECTED'
FIELD_PRIVATE = 'PRIVATE'
PROFILE_FIELD_VISIBILITY_LEVELS = (FIELD_PUBLIC, FIELD_CONNECTED, FIELD_PRIVATE)

PROFILE_FIELD_VISIBILITY_CHOICES = [
    (FIELD_PUBLIC, 'Anyone — shown on your public profile'),
    (FIELD_CONNECTED, 'Only investors you have accepted'),
    (FIELD_PRIVATE, 'Only you'),
]

# What a profile created from now on starts with.
NEW_PROFILE_FIELD_VISIBILITY = {
    # Descriptive. Public today; unchanged.
    'description': FIELD_PUBLIC,
    'geography': FIELD_PUBLIC,
    'sector': FIELD_PUBLIC,
    'stage': FIELD_PUBLIC,
    'team_size': FIELD_PUBLIC,
    'years_in_business': FIELD_PUBLIC,
    'company_website': FIELD_PUBLIC,
    'linkedin_url': FIELD_PUBLIC,
    'extra_info': FIELD_PUBLIC,
    # Financial. Visible to any signed-in account today, which is the defect.
    'raising_amount': FIELD_CONNECTED,
    'prior_amount_raised': FIELD_CONNECTED,
    'current_revenue': FIELD_CONNECTED,
    'monthly_burn_rate': FIELD_CONNECTED,
    'reason_for_capital': FIELD_CONNECTED,
    # Who the founder is. Already partly withheld today -- the profile renders
    # it inside the show_contact_info block -- so CONNECTED matches where it
    # already sits rather than moving it.
    'founder_name': FIELD_CONNECTED,
    # Controllable, but defaulting to PUBLIC so nothing changes for anyone who
    # does not touch it. Founders generally want their deck read and nobody
    # reported a problem with today's access; this PR fixes founder-controlled
    # disclosure rather than tightening unrelated access as a side effect.
    'pitch_deck': FIELD_PUBLIC,
}

# company_name is deliberately absent: it is the anchor, and a profile with no
# name is not a profile.

# pitch_deck already has its own gate, _can_view_pitch_deck, which is looser
# than CONNECTED. Two authorities over one field is exactly the drift this
# module exists to prevent, so the rule is one-directional: the deck view must
# satisfy BOTH. The founder's level can only ever tighten what the existing
# gate allows, never loosen it, and PUBLIC here means "no restriction beyond
# the gate that was already there".

# The levels applied to profiles that predated this feature are NOT defined
# here. They are frozen inside migration 0079 as APPLIED_FIELD_VISIBILITY --
# the historical record of what that migration wrote, which must never change.
# There is deliberately no application constant for them: one existed, the
# migration imported it, and editing it would have silently changed what a
# fresh database receives. NEW_PROFILE_FIELD_VISIBILITY above governs current
# defaults and may change freely without touching existing profiles.

# ---------------------------------------------------------------------------
# Visibility policy, per profile model
# ---------------------------------------------------------------------------
# One authority serves both sides of the marketplace. What differs between a
# founder and a seller is data, not logic -- which fields are controlled and
# their defaults, which profile a viewer must hold to count as the other party,
# which relation records the connection, and which of its states mean the
# relationship is established. So that difference lives here, as a table,
# rather than as `if isinstance(profile, SellerApplication)` scattered through
# every function. A new role model adopts the mechanism by adding a row.

# The seller's listing has a different centre of gravity from a founder's
# pitch. Asking price is the listing itself -- buyers browse by it, and a
# listing without one is barely a listing -- so it defaults PUBLIC. The seller
# can still tighten it, and every surface honours that. Revenue, EBITDA and the
# reason for the sale are diligence material and default to buyers the seller
# has accepted.
SELLER_FIELD_VISIBILITY = {
    'asking_price': FIELD_PUBLIC,
    'annual_revenue': FIELD_CONNECTED,
    'ebitda': FIELD_CONNECTED,
    'reason_for_sale': FIELD_CONNECTED,
}

# The same three levels in a seller's words: CONNECTED means buyers the seller
# accepted, and the founder wording ("investors") would be false on a listing.
SELLER_FIELD_VISIBILITY_CHOICES = [
    (FIELD_PUBLIC, 'Anyone — shown on your public listing'),
    (FIELD_CONNECTED, 'Only buyers you have accepted'),
    (FIELD_PRIVATE, 'Only you'),
]

# The acquisition mirror of ESTABLISHED_FOUNDER_CONNECTION_STATES: a deal that
# has moved to closing does not end the relationship. Shared with the
# acquisition deal workspace and the CIM, so "connected" means one thing.
ESTABLISHED_ACQUISITION_CONNECTION_STATES = ('ACCEPTED', 'CLOSED_PENDING', 'CLOSED')


class _VisibilityPolicy:
    """What one profile model contributes to the shared authority."""

    def __init__(self, defaults, viewer_profile_attr, relation, viewer_fk, profile_fk, states):
        self.defaults = defaults                       # {field: default level}
        self.viewer_profile_attr = viewer_profile_attr # the viewer's counterpart profile
        self.relation = relation                       # name of the connection model
        self.viewer_fk = viewer_fk                     # relation FK to that profile
        self.profile_fk = profile_fk                   # relation FK to the viewed profile
        self.states = states                           # states meaning "established"

    def relation_model(self):
        # Resolved at call time: the relation models are defined further down
        # this module than the policy table.
        return globals()[self.relation]


_VISIBILITY_POLICIES = {
    'Application': _VisibilityPolicy(
        NEW_PROFILE_FIELD_VISIBILITY, 'match_investor_profile',
        'Connection', 'investor', 'founder', ESTABLISHED_FOUNDER_CONNECTION_STATES,
    ),
    'SellerApplication': _VisibilityPolicy(
        SELLER_FIELD_VISIBILITY, 'match_buyer_profile',
        'AcquisitionConnection', 'buyer', 'seller', ESTABLISHED_ACQUISITION_CONNECTION_STATES,
    ),
}


def _policy_for_model(model):
    return _VISIBILITY_POLICIES[model.__name__]


def _policy_for(profile):
    return _policy_for_model(type(profile))


def _established_profile_ids(viewer_user, policy):
    """Primary keys of every profile this viewer has an established relation with."""
    counterpart = getattr(viewer_user, policy.viewer_profile_attr, None)
    if not counterpart:
        return set()
    return set(
        policy.relation_model().objects.filter(
            **{policy.viewer_fk: counterpart, 'status__in': policy.states}
        ).values_list(f'{policy.profile_fk}_id', flat=True)
    )


# Attributes the public SEO directory encodes in its own URL and heading
# (/startups/<sector>/<stage>/<location>/). Listing a founder there while any
# of these is below PUBLIC would disclose it regardless of the template.
DIRECTORY_DISCLOSING_FIELDS = ('sector', 'stage', 'geography')


def _level_from_stored(stored, field_name, defaults=None):
    """
    Resolve one field's level from a raw stored dict.

    An absent, malformed or unrecognised value falls back to the field's
    default -- never to PUBLIC. That is the whole protection against a future
    contributor reading "no entry" as "no restriction": for every financial
    field the default is CONNECTED, so an empty {} is already closed.

    Takes the raw dict rather than a profile so the object path and the
    values_list path in restrict_queryset_for_field_filter resolve levels
    through identical code and cannot drift apart.
    """
    defaults = NEW_PROFILE_FIELD_VISIBILITY if defaults is None else defaults
    if field_name not in defaults:
        return FIELD_PUBLIC
    value = stored.get(field_name) if isinstance(stored, dict) else None
    if value in PROFILE_FIELD_VISIBILITY_LEVELS:
        return value
    return defaults[field_name]


def profile_field_level(profile, field_name):
    """The stored level for one field on a loaded profile, or its default."""
    return _level_from_stored(
        getattr(profile, 'field_visibility', None) or {}, field_name, _policy_for(profile).defaults
    )


def _viewer_is_connected_to(viewer_user, profile):
    """An established relation of the kind this profile's policy names."""
    policy = _policy_for(profile)
    counterpart = getattr(viewer_user, policy.viewer_profile_attr, None)
    if not counterpart:
        return False
    return policy.relation_model().objects.filter(
        **{policy.viewer_fk: counterpart, policy.profile_fk: profile, 'status__in': policy.states}
    ).exists()


def can_view_profile_field(viewer_user, profile, field_name):
    """
    Single authority for whether this viewer may see this field.

    Every surface asks this -- profile page, public directory, Explore, search,
    CSV export, similar-startups, digest, the staff-forward email, the IC memo
    and the Enterprise API. Same reasoning as can_view_pitch_video: one
    authority means a founder's change takes effect everywhere at once, rather
    than everywhere someone remembered.

    A field with no whitelist entry is uncontrolled and always visible;
    company_name is the anchor and is deliberately not listed.
    """
    if field_name not in _policy_for(profile).defaults:
        return True
    signed_in = viewer_user is not None and getattr(viewer_user, 'is_authenticated', False)
    privileged = signed_in and (viewer_user == profile.user or viewer_user.is_staff)
    level = profile_field_level(profile, field_name)
    # The connection query is only paid when the answer depends on it.
    connected = (
        level == FIELD_CONNECTED and signed_in and not privileged
        and _viewer_is_connected_to(viewer_user, profile)
    )
    return _level_permits(level, privileged, connected)


def _level_permits(level, privileged, connected):
    """
    The decision itself, shared by the per-object and bulk paths.

    can_view_profile_field answers one field on one profile; attach_visible_fields
    answers every field on a whole list with one query. Both must reach
    identical answers, so neither contains the rule -- they gather the facts
    (who is viewing, what level is stored, whether a connection exists) and ask
    this.
    """
    if privileged or level == FIELD_PUBLIC:
        return True
    if level == FIELD_PRIVATE:
        return False
    return connected


def attach_visible_fields(viewer_user, profiles):
    """
    Set `.visible_fields` on each profile: the controlled fields this viewer
    may see. Templates gate with `{% if 'raising_amount' in p.visible_fields %}`.

    For lists -- the bulletin board, search results, the investor shortlist --
    where asking can_view_profile_field per field per row would cost a
    connection query each: fifty founders by six fields is three hundred
    queries on one page. This does one, for the viewer's accepted connections,
    and resolves the rest from stored levels through _level_permits, the same
    rule the per-object authority uses.
    """
    profiles = list(profiles)
    signed_in = viewer_user is not None and getattr(viewer_user, 'is_authenticated', False)
    # One relation query per policy present in the list, not per profile.
    established = {}
    for profile in profiles:
        policy = _policy_for(profile)
        if policy not in established:
            established[policy] = _established_profile_ids(viewer_user, policy) if signed_in else set()
        privileged = signed_in and (viewer_user.is_staff or viewer_user.pk == profile.user_id)
        connected = profile.pk in established[policy]
        stored = getattr(profile, 'field_visibility', None) or {}
        profile.visible_fields = {
            name for name in policy.defaults
            if _level_permits(_level_from_stored(stored, name, policy.defaults), privileged, connected)
        }
    return profiles


def visible_profile_fields(viewer_user, profile, field_names):
    """
    {field: value} for those this viewer may see, omitting the rest.

    Serialisers use this rather than reading attributes directly, so a hidden
    field is *absent* from JSON and CSV rather than present as null -- null
    still discloses that the field exists and was withheld, and invites a
    caller to treat it as "no value".
    """
    return {
        name: getattr(profile, name)
        for name in field_names
        if can_view_profile_field(viewer_user, profile, name)
    }


def exclude_profiles_hiding_directory_attributes(queryset):
    """
    Drop founders who have not made every attribute the public directory
    encodes PUBLIC.

    /startups/<sector>/<stage>/<location>/ states those three in its own URL and
    heading. Listing a founder there while they keep sector, stage or geography
    below PUBLIC would disclose it no matter what the template prints -- the
    page's existence is the disclosure.

    Applied for every viewer, not only anonymous ones. The page is indexed and
    shareable, so what a signed-in visitor sees must match the canonical
    version a crawler stored; a listing that varies by viewer is a listing
    whose URL still tells the truth about somebody.

    Costs one extra query, on ids and stored levels only.
    """
    allowed = [
        pk for pk, stored in queryset.values_list('pk', 'field_visibility')
        if all(_level_from_stored(stored, field) == FIELD_PUBLIC
               for field in DIRECTORY_DISCLOSING_FIELDS)
    ]
    return queryset.filter(pk__in=allowed)


def restrict_queryset_for_field_filter(queryset, viewer_user, field_name):
    """
    Narrow a queryset before it is filtered on a controlled field.

    SECURITY BOUNDARY. A filter whose result tells the requester whether a
    record matched is disclosure, whatever the template later renders. Without
    this, `?capital=` over _filtered_public_applications recovers a hidden
    raise amount by bisection in a handful of requests.

    So a founder is excluded from a filter on a field the requester may not
    see. They still appear in unfiltered results, and the exclusion is silent:
    no count, no "some results hidden" notice, because that would disclose who
    has chosen privacy.

    Any new filter on a field in NEW_PROFILE_FIELD_VISIBILITY must pass through
    here first.

    Two queries regardless of result size: one for the candidates' stored
    levels, one for the viewer's accepted connections. Deliberately not
    can_view_profile_field per row -- that is a connection query per founder,
    which turns a search page into an N+1.
    """
    policy = _policy_for_model(queryset.model)
    if field_name not in policy.defaults:
        return queryset

    signed_in = viewer_user is not None and getattr(viewer_user, 'is_authenticated', False)
    if signed_in and viewer_user.is_staff:
        return queryset

    established = _established_profile_ids(viewer_user, policy) if signed_in else set()
    viewer_id = getattr(viewer_user, 'id', None) if signed_in else None
    allowed = [
        pk for pk, stored, owner_id in queryset.values_list('pk', 'field_visibility', 'user_id')
        # The same decision the per-object authority makes, not a restatement
        # of it: an inline copy of the rule is how two paths start to disagree.
        if _level_permits(
            _level_from_stored(stored, field_name, policy.defaults),
            privileged=(viewer_id is not None and owner_id == viewer_id),
            connected=pk in established,
        )
    ]
    return queryset.filter(pk__in=allowed)


def validate_profile_field_visibility(value, defaults=None):
    """
    Reject unknown keys and unrecognised levels, loudly.

    The authority already falls back safely, so this is not what keeps a
    profile private -- it is what stops a typo silently becoming a setting that
    appears to work. `raising_amont: PRIVATE` would otherwise be accepted,
    stored, and ignored, and the founder would believe they had hidden it.
    """
    if value in (None, ''):
        return
    if not isinstance(value, dict):
        raise ValidationError('Field visibility must be a mapping of field name to level.')
    defaults = NEW_PROFILE_FIELD_VISIBILITY if defaults is None else defaults
    for name, level in value.items():
        if name not in defaults:
            raise ValidationError(
                f'"{name}" is not a field whose visibility can be set. '
                f'Known fields: {", ".join(sorted(defaults))}.'
            )
        if level not in PROFILE_FIELD_VISIBILITY_LEVELS:
            raise ValidationError(
                f'"{level}" is not a visibility level for "{name}". '
                f'Use one of: {", ".join(PROFILE_FIELD_VISIBILITY_LEVELS)}.'
            )


# The four role profiles a user can hold. All four are OneToOne, so one
# account can hold every one of them at once. Named here, once, because
# direct-message consent is stored on the role models but is a single
# account-level preference: a list that drifts would let one surface consult
# roles another ignores, which is how seller and buyer came to be silently
# unsupported in the first place.
DM_ROLE_PROFILE_ATTRS = (
    'match_founder_profile',
    'match_investor_profile',
    'match_seller_profile',
    'match_buyer_profile',
)


def role_profiles(user):
    """Every role profile this user actually holds, in a stable order."""
    held = []
    for attr in DM_ROLE_PROFILE_ATTRS:
        profile = getattr(user, attr, None)
        if profile is not None:
            held.append(profile)
    return held


def direct_messages_open(user):
    """
    Whether this user has opted into being messaged directly, bypassing the
    role-paired introduction flow.

    One authority, because dm_enabled was previously recomputed in
    accounts/views.py and usersettings/views.py independently -- and both
    consulted only the founder and investor profiles, so the profile page and
    the settings toggle would each have had to be fixed separately to agree.
    """
    return any(profile.allow_direct_messages for profile in role_profiles(user))


def direct_message_permitted(sender, target):
    """
    Server-side authority for opening/resolving a direct chat.

    A target's allow_direct_messages toggle must not be a UI-only control.
    Direct messaging is allowed when the target opted in, or when the two
    accounts already have an accepted/confirmed marketplace relationship.
    Staff/superuser accounts are never cold-message targets through this route.
    """
    if not sender or not target or sender == target:
        return False
    if not getattr(sender, 'is_authenticated', False) or not getattr(target, 'is_active', False):
        return False
    if getattr(target, 'is_staff', False) or getattr(target, 'is_superuser', False):
        return False
    if direct_messages_open(target):
        return True

    venture_statuses = ('ACCEPTED', 'FUNDED_PENDING', 'FUNDED')
    if Connection.objects.filter(
        Q(founder__user=sender, investor__user=target) |
        Q(founder__user=target, investor__user=sender),
        status__in=venture_statuses,
    ).exists():
        return True

    acquisition_statuses = ('ACCEPTED', 'CLOSED_PENDING', 'CLOSED')
    return AcquisitionConnection.objects.filter(
        Q(seller__user=sender, buyer__user=target) |
        Q(seller__user=target, buyer__user=sender),
        status__in=acquisition_statuses,
    ).exists()


def founder_is_visible_to(request_user, founder_application):
    """
    Whether a page reached by company name or username may show this founder.
    The owner and staff always; anyone else only while it is discoverable (not
    private, not archived) and not DENIED -- the rule every discovery surface
    already filters through. Callers answer exactly as they would for a founder
    that doesn't exist, so the response never confirms a hidden one is there.
    """
    if request_user.is_authenticated and (request_user == founder_application.user or request_user.is_staff):
        return True
    return (
        Application.objects.discoverable().exclude(review_status='DENIED')
        .filter(pk=founder_application.pk).exists()
    )


def can_view_data_room(request_user, founder_application):
    """Gate for reaching the data room page at all (document titles list) —
    identical logic/order to zelda_api/ic_memo.py::can_view_ic_memo, the
    strict gate, not the looser _can_view_pitch_deck rule (any non-private
    viewer), since cap tables/financials are far more sensitive than a
    pitch deck."""
    if not request_user or not request_user.is_authenticated:
        return False
    if request_user == founder_application.user or request_user.is_staff:
        return True
    investor_profile = getattr(request_user, 'match_investor_profile', None)
    if not investor_profile:
        return False
    return Connection.objects.filter(
        investor=investor_profile, founder=founder_application, status='ACCEPTED'
    ).exists()


def can_download_data_room_document(request_user, document):
    """Separate, stricter gate for the actual file bytes — owner/staff
    always. For an investor it depends on document.visibility:
    MATCH_ONLY skips DataRoomAccessRequest entirely (being allowed into the
    room — can_view_data_room — is itself the only gate); INVESTOR_APPROVED
    needs an APPROVED request same as before this tiering existed;
    NDA_REQUIRED needs an APPROVED request that also has nda_accepted set."""
    if request_user == document.founder.user or request_user.is_staff:
        return True
    investor_profile = getattr(request_user, 'match_investor_profile', None)
    if not investor_profile:
        return False
    if document.visibility == 'MATCH_ONLY':
        return can_view_data_room(request_user, document.founder)
    access_request = DataRoomAccessRequest.objects.filter(
        document=document, investor=investor_profile, status='APPROVED'
    ).first()
    if not access_request:
        return False
    if document.visibility == 'NDA_REQUIRED' and not access_request.nda_accepted:
        return False
    return True


def can_view_deal_workspace(request_user, connection):
    """
    Deal Workspace gate: the two parties to this specific Connection, or
    staff — nobody else, regardless of their role elsewhere on the
    platform. Only meaningful once the relationship is at least ACCEPTED;
    a bare 'pending' request or a DECLINED one has no workspace (there's
    nothing to compose — no chat, no data room access, no point).
    """
    if not request_user or not request_user.is_authenticated:
        return False
    if request_user.is_staff:
        return True
    if request_user not in (connection.founder.user, connection.investor.user):
        return False
    return connection.status in ESTABLISHED_FOUNDER_CONNECTION_STATES


def can_view_acquisition_deal_workspace(request_user, acquisition_connection):
    """M&A mirror of can_view_deal_workspace — the two parties to this
    specific AcquisitionConnection (seller/buyer), or staff; CLOSED
    replaces FUNDED as the terminal state, same as everywhere else this
    marketplace's status vocabulary is mirrored."""
    if not request_user or not request_user.is_authenticated:
        return False
    if request_user.is_staff:
        return True
    if request_user not in (acquisition_connection.seller.user, acquisition_connection.buyer.user):
        return False
    return acquisition_connection.status in ESTABLISHED_ACQUISITION_CONNECTION_STATES


def can_download_cim(request_user, seller_application):
    """
    Who may download a seller's confidential information memorandum.

    The seller, staff, or a buyer whose AcquisitionConnection with this seller
    has been accepted -- the acquisition-side mirror of the founder data room,
    where a document is reachable only by an investor with an ACCEPTED
    connection (can_view_data_room). The status set matches
    can_view_acquisition_deal_workspace, so the CIM opens at the same moment the
    deal workspace does.

    Before this existed the profile page linked cim_document.url directly, which
    any signed-in viewer could see and, with local storage, anyone at all could
    fetch without logging in.
    """
    if not request_user or not request_user.is_authenticated:
        return False
    if request_user == seller_application.user or request_user.is_staff:
        return True
    buyer_profile = getattr(request_user, 'match_buyer_profile', None)
    if not buyer_profile:
        return False
    return AcquisitionConnection.objects.filter(
        seller=seller_application,
        buyer=buyer_profile,
        status__in=ESTABLISHED_ACQUISITION_CONNECTION_STATES,
    ).exists()


def can_view_pitch_video(viewer_user, owner_profile):
    """
    Single authority for pitch-video visibility — used by BOTH the
    internal-share resolver and the external-share resolver (sharing/
    views.py), so a permission change (owner flips visibility, or a
    profile goes private) takes effect identically everywhere a video
    might be viewed, not just on the profile page itself. Deliberately
    evaluates the VIEWER's current standing, never the sharer's — sharing
    something you can see must never grant someone else access they
    wouldn't otherwise have (see sharing/views.py's resolve_share).

    Works for either owner type (Application/founder or SellerApplication/
    seller) — both share the same is_private/is_hidden_by_staff/
    pitch_video_visibility shape. ROLE_ONLY means "investors only" for a
    founder's video, "buyers only" for a seller's video.
    """
    if not viewer_user or not viewer_user.is_authenticated:
        return False
    if viewer_user == owner_profile.user or viewer_user.is_staff:
        return True
    if owner_profile.is_hidden_by_staff or owner_profile.is_private:
        return False
    if owner_profile.pitch_video_visibility != 'ROLE_ONLY':
        return True
    if isinstance(owner_profile, Application):
        return getattr(viewer_user, 'match_investor_profile', None) is not None
    return getattr(viewer_user, 'match_buyer_profile', None) is not None


class InvestorPredictionSnapshot(models.Model):
    """
    Invisible shadow-prediction system: guesses which founder an investor
    will fund next using the same Match Score contract that drives live
    matching, then grades itself once that investor actually funds
    someone. Never shown to users — staff-only via admin.

    Because these rows are graded later, what they mean has to be
    recoverable later. match_contract_version records which contract
    produced the row; rows with a blank version predate the contract and
    were written on the old blended scale, where an absent embedding
    contributed a fabricated 50. They are left explicitly attributable to
    those prior semantics rather than silently reinterpreted as v1.
    """
    GRADE_CHOICES = [
        ('A', 'A — Predicted Correctly'),
        ('B', 'B — Sector/Stage/Geo Sound, Investor Deviated'),
        ('C', 'C — Partial Signal Match'),
        ('D', 'D — Weak Signal Match'),
        ('F', 'F — Missed Entirely'),
    ]

    investor = models.ForeignKey(InvestorApplication, on_delete=models.CASCADE, related_name='prediction_snapshots')
    predicted_founder = models.ForeignKey(Application, on_delete=models.CASCADE, related_name='predicted_by_snapshots')
    predicted_score = models.FloatField()
    predicted_band = models.CharField(
        max_length=16, blank=True,
        help_text="Match band at snapshot time. Blank on rows written before the contract existed.",
    )
    predicted_basis = models.PositiveSmallIntegerField(
        null=True, blank=True,
        help_text="How many components contributed. Blank on pre-contract rows.",
    )
    match_contract_version = models.CharField(
        max_length=8, blank=True,
        help_text=(
            "Which Match Score contract produced predicted_score/band. BLANK MEANS "
            "PRE-CONTRACT: those rows were written under the old blended scale and "
            "must not be read as v1 predictions or graded against v1 semantics."
        ),
    )
    runner_up_founders = models.JSONField(default=list, blank=True, help_text="Top 5 [{founder_id, score}] at snapshot time")
    snapshot_telemetry = models.JSONField(default=dict, blank=True, help_text="InvestorInterestEvent counts + portfolio/vector presence at snapshot time")
    created_at = models.DateTimeField(auto_now_add=True)

    is_resolved = models.BooleanField(default=False)
    resolved_at = models.DateTimeField(null=True, blank=True)
    actual_funded_founder = models.ForeignKey(
        Application, on_delete=models.CASCADE, null=True, blank=True, related_name='resolved_prediction_snapshots'
    )
    grade = models.CharField(max_length=1, choices=GRADE_CHOICES, null=True, blank=True)
    grade_score = models.FloatField(null=True, blank=True, help_text="0-100 raw score before A-F bucketing")
    grade_explanation = models.TextField(blank=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['investor', '-created_at']),
            models.Index(fields=['is_resolved']),
        ]

    def __str__(self):
        status = f"resolved: {self.grade}" if self.is_resolved else "pending"
        return f"{self.investor.company_name} → predicted {self.predicted_founder.company_name} ({status})"


DEAL_STRUCTURE_CHOICES = [
    ('ASSET_SALE', 'Asset Sale'),
    ('STOCK_SALE', 'Stock Sale'),
    ('MERGER', 'Merger'),
    ('OPEN', 'Open to Either'),
]


class SellerApplicationQuerySet(models.QuerySet):
    def discoverable(self):
        """See ApplicationQuerySet.discoverable — same is_private/archived_at pattern."""
        return self.filter(is_private=False, archived_at__isnull=True, is_internal_profile=False)


class SellerApplication(models.Model):
    """
    Business-for-Sale Profile — the M&A marketplace's mirror of Application
    (Founder). Same shape (vector-embedded matching fields with a 30-day
    edit lock, always-editable deal economics, metadata) but for businesses
    being sold rather than startups raising capital.
    """
    VECTOR_FIELDS = ['description', 'industry', 'geography', 'reason_for_sale', 'extra_info']

    objects = SellerApplicationQuerySet.as_manager()
    reporting_currency = models.CharField(max_length=3, blank=True, default='', choices=CURRENCY_CHOICES,
        help_text='The reporting currency for every money amount on this profile. Choose only after confirming all amounts use it.')

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='match_seller_profile'
    )

    company_name = models.CharField(max_length=255)
    company_website = models.URLField(max_length=500, blank=True, null=True)
    seller_name = models.CharField(max_length=255)
    email = models.EmailField(max_length=254)
    phone_number = models.CharField(max_length=50, blank=True, null=True)
    linkedin_url = models.URLField(max_length=500, blank=True, null=True)

    description = models.TextField(verbose_name="Business Overview")
    description_vector = models.JSONField(blank=True, null=True)

    industry = models.CharField(max_length=100, default='Other')
    geography = models.CharField(max_length=255, blank=True, null=True)

    annual_revenue = models.DecimalField(max_digits=15, decimal_places=2, null=True, blank=True)
    ebitda = models.DecimalField(max_digits=15, decimal_places=2, null=True, blank=True)
    asking_price = models.DecimalField(max_digits=15, decimal_places=2, default=0)
    deal_structure = models.CharField(max_length=20, choices=DEAL_STRUCTURE_CHOICES, default='OPEN')
    team_size = models.PositiveIntegerField(null=True, blank=True)
    years_in_business = models.PositiveIntegerField(default=0)

    reason_for_sale = models.TextField(blank=True, null=True)
    extra_info = models.TextField(blank=True, null=True)
    cim_document = models.FileField(
        upload_to='cim_documents/',
        validators=[FileExtensionValidator(['pdf', 'pptx']), MaxFileSizeValidator(max_mb=25)],
        blank=True, null=True,
        help_text="Confidential Information Memorandum — the standard M&A teaser/info packet. Max 25MB."
    )
    pitch_video = models.FileField(
        upload_to='pitch_videos/%Y/%m/',
        blank=True, null=True,
        validators=[
            FileExtensionValidator(allowed_extensions=['mp4', 'mov', 'webm']),
            MaxFileSizeValidator(max_mb=200),
        ],
        help_text="Upload a short 1-3 minute video walking through why you're selling, growth opportunities, and the ideal buyer (MP4, MOV, WEBM). Max 200MB."
    )

    is_private = models.BooleanField(default=False)
    is_internal_profile = models.BooleanField(
        default=False,
        db_index=True,
        help_text=(
            "Staff-only test/demo/audit profile. Internal profiles remain usable by "
            "their owner and by explicit Zelda workflows, but are excluded from "
            "marketplace discovery, matching, public feeds, and Explore."
        ),
    )
    allow_direct_messages = models.BooleanField(
        default=False,
        help_text="If True, verified users can bypass the matchmaking radar to initiate a Deal Room chat."
    )
    # Per-field disclosure under SELLER_FIELD_VISIBILITY -- the same authority
    # founders use, with the seller's own policy. Absent keys fall back to that
    # policy's defaults, never to PUBLIC.
    field_visibility = models.JSONField(default=dict, blank=True)
    field_visibility_defaults_applied_at = models.DateTimeField(
        null=True, blank=True,
        help_text="When the one-time backfill wrote this listing's starting visibility.",
    )
    archived_at = models.DateTimeField(
        null=True, blank=True,
        help_text="Set when the seller archives this listing — hidden from discovery like is_private, "
                   "but distinct so the owner can tell 'paused' apart from 'incognito' and reactivate it.",
    )
    is_verified = models.BooleanField(default=False)
    is_premium = models.BooleanField(default=False, help_text="Seller Premium: Featured Listing in the business marketplace.")
    is_staff_featured = models.BooleanField(default=False, help_text="Staff-curated Featured Listing — independent of paid premium status.")
    is_hidden_by_staff = models.BooleanField(default=False, help_text="Hides this listing's CIM document from everyone except the owner and staff.")
    last_highlight_at = models.DateTimeField(
        null=True, blank=True,
        help_text="Seller Premium: last time the monthly 24-hour highlight boost was activated.",
    )
    review_status = models.CharField(max_length=20, choices=REVIEW_STATUS_CHOICES, default='APPROVED')
    denial_reason = models.TextField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    vector_fields_updated_at = models.DateTimeField(null=True, blank=True)

    # Pitch Videos section — seller-side mirror of Application's fields above.
    pitch_video_likes = models.ManyToManyField(
        settings.AUTH_USER_MODEL, related_name='liked_seller_pitch_videos', blank=True
    )
    pitch_video_saves = models.ManyToManyField(
        settings.AUTH_USER_MODEL, related_name='saved_seller_pitch_videos', blank=True
    )
    pitch_video_comments_enabled = models.BooleanField(default=True)
    pitch_video_shares_enabled = models.BooleanField(default=True)
    pitch_video_show_like_count = models.BooleanField(default=True)
    pitch_video_notify_on_comments = models.BooleanField(default=True)
    PITCH_VIDEO_VISIBILITY_CHOICES = [
        ('SITE_WIDE', 'Everyone (Pitch Videos section)'),
        ('ROLE_ONLY', 'Buyers only'),
        ('PROFILE_ONLY', 'Off — profile page only'),
    ]
    pitch_video_visibility = models.CharField(
        max_length=20, choices=PITCH_VIDEO_VISIBILITY_CHOICES, default='SITE_WIDE'
    )

    @property
    def vector_fields_complete(self):
        """See Application.vector_fields_complete — same rationale, seller's own VECTOR_FIELDS list."""
        return all(getattr(self, field) for field in self.VECTOR_FIELDS)

    @property
    def vector_fields_locked(self):
        if not self.vector_fields_complete:
            return False
        if not self.vector_fields_updated_at:
            return False
        grace_ends_at = self.vector_fields_updated_at + VECTOR_FIELD_EDIT_GRACE_PERIOD
        now = timezone.now()
        if now < grace_ends_at:
            return False
        return now < grace_ends_at + VECTOR_FIELD_LOCK_DURATION

    @property
    def vector_fields_unlock_at(self):
        if not self.vector_fields_complete:
            return None
        if not self.vector_fields_updated_at:
            return None
        return self.vector_fields_updated_at + VECTOR_FIELD_EDIT_GRACE_PERIOD + VECTOR_FIELD_LOCK_DURATION

    @property
    def is_highlighted(self):
        return bool(self.last_highlight_at) and timezone.now() - self.last_highlight_at < HIGHLIGHT_DURATION

    @property
    def can_activate_highlight(self):
        if not self.is_premium:
            return False
        if not self.last_highlight_at:
            return True
        return timezone.now() - self.last_highlight_at >= HIGHLIGHT_COOLDOWN

    def activate_highlight(self):
        self.last_highlight_at = timezone.now()
        self.save(update_fields=['last_highlight_at'])

    @property
    def is_archived(self):
        return self.archived_at is not None

    def archive(self):
        self.archived_at = timezone.now()
        self.save(update_fields=['archived_at'])

    def unarchive(self):
        self.archived_at = None
        self.save(update_fields=['archived_at'])

    # Canonical Verified Sold helpers — mirrors Application.has_verified_funding
    # (see that model's docstring for the invariant). Only a counterparty-
    # confirmed AcquisitionConnection.status == 'CLOSED' may produce these.
    @property
    def verified_sale_count(self):
        return self.acquisition_connections.filter(status='CLOSED').count()

    @property
    def has_verified_sale(self):
        return self.acquisition_connections.filter(status='CLOSED').exists()

    def save(self, *args, **kwargs):
        # Validated on save rather than in clean(), which save() does not call:
        # an unknown key or a bogus level must fail loudly instead of being
        # stored and silently ignored while the seller believes it took effect.
        validate_profile_field_visibility(self.field_visibility, SELLER_FIELD_VISIBILITY)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.company_name} (For Sale)"

    class Meta:
        indexes = [
            models.Index(fields=['is_private', 'review_status']),
        ]


class BuyerApplicationQuerySet(models.QuerySet):
    def discoverable(self):
        """See ApplicationQuerySet.discoverable — same is_private/archived_at pattern."""
        return self.filter(is_private=False, archived_at__isnull=True, is_internal_profile=False)


class BuyerApplication(models.Model):
    """
    Acquirer Profile — the M&A marketplace's mirror of InvestorApplication.
    Uses real numeric deal-size ranges (rather than InvestorApplication's
    free-text investment_amount) because deal-economics matching needs
    actual numbers to compare against a seller's asking_price.
    """
    objects = BuyerApplicationQuerySet.as_manager()
    reporting_currency = models.CharField(max_length=3, blank=True, default='', choices=CURRENCY_CHOICES,
        help_text='The reporting currency for every money amount on this profile. Choose only after confirming all amounts use it.')

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='match_buyer_profile'
    )
    full_name = models.CharField(max_length=255)
    email = models.EmailField(max_length=254)
    phone = models.CharField(max_length=50, blank=True, null=True)
    company_name = models.CharField(max_length=255)
    website = models.URLField(max_length=500, blank=True, null=True)
    linkedin_url = models.URLField(max_length=500, blank=True, null=True)
    location = models.CharField(max_length=255, blank=True, null=True)

    acquisition_thesis = models.TextField(help_text="What kind of businesses are you looking to acquire?")
    focus_vector = models.JSONField(blank=True, null=True)

    target_revenue_min = models.DecimalField(max_digits=15, decimal_places=2, null=True, blank=True)
    target_revenue_max = models.DecimalField(max_digits=15, decimal_places=2, null=True, blank=True)
    target_ebitda_min = models.DecimalField(max_digits=15, decimal_places=2, null=True, blank=True)
    target_ebitda_max = models.DecimalField(max_digits=15, decimal_places=2, null=True, blank=True)
    budget_min = models.DecimalField(max_digits=15, decimal_places=2, null=True, blank=True)
    budget_max = models.DecimalField(max_digits=15, decimal_places=2, null=True, blank=True)
    preferred_deal_structure = models.CharField(
        max_length=20,
        choices=DEAL_STRUCTURE_CHOICES + [('NO_PREFERENCE', 'No Preference')],
        default='NO_PREFERENCE'
    )

    is_private = models.BooleanField(default=False)
    is_internal_profile = models.BooleanField(
        default=False,
        db_index=True,
        help_text=(
            "Staff-only test/demo/audit profile. Internal profiles remain usable by "
            "their owner and by explicit Zelda workflows, but are excluded from "
            "marketplace discovery, matching, public feeds, and Explore."
        ),
    )
    allow_direct_messages = models.BooleanField(
        default=False,
        help_text="If True, verified users can bypass the matchmaking radar to initiate a Deal Room chat."
    )
    archived_at = models.DateTimeField(
        null=True, blank=True,
        help_text="Set when the buyer archives this mandate — hidden from discovery like is_private, "
                   "but distinct so the owner can tell 'paused' apart from 'incognito' and reactivate it.",
    )
    is_verified = models.BooleanField(default=False)
    is_premium = models.BooleanField(default=False, help_text="Premium tier: bypasses the daily outreach cap.")
    review_status = models.CharField(max_length=20, choices=REVIEW_STATUS_CHOICES, default='APPROVED')
    denial_reason = models.TextField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Buyer (Acquirer) Profile"
        verbose_name_plural = "Buyer (Acquirer) Profiles"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=['is_private', 'review_status']),
        ]

    @property
    def completion_percentage(self):
        tracked_fields = [
            self.full_name, self.email, self.phone, self.company_name,
            self.website, self.acquisition_thesis, self.budget_min, self.budget_max,
        ]
        filled_fields = sum(1 for field in tracked_fields if field)
        return int((filled_fields / len(tracked_fields)) * 100)

    @property
    def is_archived(self):
        return self.archived_at is not None

    def archive(self):
        self.archived_at = timezone.now()
        self.save(update_fields=['archived_at'])

    def unarchive(self):
        self.archived_at = None
        self.save(update_fields=['archived_at'])

    # Canonical Verified Sold helpers — mirrors SellerApplication's (see
    # that model's docstring for the invariant).
    @property
    def verified_sale_count(self):
        return self.acquisition_connections.filter(status='CLOSED').count()

    @property
    def has_verified_sale(self):
        return self.acquisition_connections.filter(status='CLOSED').exists()

    def __str__(self):
        return f"{self.company_name} Acquisition Mandate ({self.full_name})"


class AcquisitionConnection(models.Model):
    """
    Handshake Request Mapping for the M&A marketplace — mirrors Connection
    (Investor/Founder), but 'CLOSED' replaces 'FUNDED' as the terminal state
    (a completed acquisition rather than a completed funding round).
    """
    buyer = models.ForeignKey(BuyerApplication, on_delete=models.CASCADE, related_name="acquisition_connections")
    seller = models.ForeignKey(SellerApplication, on_delete=models.CASCADE, related_name="acquisition_connections")
    status = models.CharField(max_length=50, default="pending")
    initiated_by = models.CharField(
        max_length=20,
        choices=[('BUYER', 'Buyer'), ('SELLER', 'Seller'), ('STAFF', 'Staff (Manual Intro)')],
        default='BUYER',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    # Symmetric with Connection.accepted_at/funded_at — same reasoning:
    # updated_at is touched by notes/attention edits that can happen long
    # after either transition, so it can't be trusted for "when did this
    # actually get accepted/closed." Only acquisition_connection_action_view
    # sets these, exactly once each, at the real transition.
    accepted_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)

    needs_attention = models.BooleanField(default=False)
    notes = models.TextField(blank=True)

    class Meta:
        unique_together = ("buyer", "seller")
        verbose_name = "Acquisition Connection"
        verbose_name_plural = "Acquisition Connections"


class DealFeedback(models.Model):
    """
    Buyer thumbs up/down on a seller listing — mirrors MatchFeedback, feeds
    the acquisition bulletin board's match-score tuning exactly like the
    founder bulletin board's MatchFeedback does today.
    """
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    seller = models.ForeignKey(SellerApplication, on_delete=models.CASCADE, related_name="deal_feedback")
    buyer = models.ForeignKey(BuyerApplication, on_delete=models.CASCADE, related_name="deal_feedback")
    vote = models.IntegerField(choices=[(1, "Upvote"), (-1, "Downvote")])
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Deal Feedback"
        verbose_name_plural = "Deal Feedbacks"


class AcquisitionInterestEvent(models.Model):
    """
    Silent background tracking of buyer-seller interactions — mirrors
    InvestorInterestEvent exactly, same event-type vocabulary swapped to
    the M&A vocabulary ('closed' replaces 'funded').
    """
    EVENT_TYPES = [
        ('video_play',        'Pitch Video Played'),
        ('view',              'Listing View'),
        ('thumbs_up',         'Thumbs Up'),
        ('thumbs_down',       'Thumbs Down'),
        ('analyze',           'Analyzed with Zelda'),
        ('memo_view',         'Viewed Intelligence Memo'),
        ('truth_delta_view',  'Viewed Truth Delta'),
        ('intro_request',     'Requested Introduction'),
        ('message_sent',      'Sent Direct Message'),
        ('closed',            'Deal Closed'),
    ]

    buyer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='buyer_events'
    )
    seller = models.ForeignKey(
        'matchmaking.SellerApplication',
        on_delete=models.CASCADE,
        related_name='interest_events'
    )
    event_type = models.CharField(max_length=20, choices=EVENT_TYPES)
    created_at = models.DateTimeField(auto_now_add=True)
    metadata = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['seller', '-created_at']),
            models.Index(fields=['buyer', '-created_at']),
            models.Index(fields=['event_type']),
        ]

    def __str__(self):
        return f"{self.buyer.username} → {self.seller.company_name} [{self.get_event_type_display()}]"


def log_buyer_event(buyer_user, seller_application, event_type, metadata=None):
    """
    Fire-and-forget event logger for the M&A marketplace — mirrors
    log_investor_event exactly.
    """
    from ops.impersonation import is_impersonating
    if is_impersonating():  # staff viewing as this user aren't the user
        return
    if not buyer_user or not getattr(buyer_user, 'is_authenticated', False):
        return
    if not seller_application:
        return
    try:
        AcquisitionInterestEvent.objects.create(
            buyer=buyer_user,
            seller=seller_application,
            event_type=event_type,
            metadata=metadata or {}
        )
    except Exception as e:
        import logging
        logging.getLogger(__name__).warning(f"Failed to log buyer event: {str(e)}")


class BuyerPredictionSnapshot(models.Model):
    """
    Business Marketplace equivalent of InvestorPredictionSnapshot: invisible
    shadow-prediction system that guesses which seller listing a buyer will
    close on next, using the same deal-economics + AI scoring already
    driving buyer_dashboard, then grades itself once that buyer actually
    closes a deal. Never shown to users — staff-only via admin.
    """
    GRADE_CHOICES = [
        ('A', 'A — Predicted Correctly'),
        ('B', 'B — Industry/Size/Structure Sound, Buyer Deviated'),
        ('C', 'C — Partial Signal Match'),
        ('D', 'D — Weak Signal Match'),
        ('F', 'F — Missed Entirely'),
    ]

    buyer = models.ForeignKey(BuyerApplication, on_delete=models.CASCADE, related_name='prediction_snapshots')
    predicted_seller = models.ForeignKey(SellerApplication, on_delete=models.CASCADE, related_name='predicted_by_snapshots')
    predicted_score = models.FloatField()
    predicted_band = models.CharField(
        max_length=16, blank=True,
        help_text="Match band at snapshot time. Blank on rows written before the contract existed.",
    )
    predicted_basis = models.PositiveSmallIntegerField(
        null=True, blank=True,
        help_text="How many components contributed. Blank on pre-contract rows.",
    )
    match_contract_version = models.CharField(
        max_length=8, blank=True,
        help_text=(
            "Which Match Score contract produced predicted_score/band. BLANK MEANS "
            "PRE-CONTRACT: those rows were written under the old blended scale and "
            "must not be read as v1 predictions or graded against v1 semantics."
        ),
    )
    runner_up_sellers = models.JSONField(default=list, blank=True, help_text="Top 5 [{seller_id, score}] at snapshot time")
    snapshot_telemetry = models.JSONField(default=dict, blank=True, help_text="AcquisitionInterestEvent counts + vector presence at snapshot time")
    created_at = models.DateTimeField(auto_now_add=True)

    is_resolved = models.BooleanField(default=False)
    resolved_at = models.DateTimeField(null=True, blank=True)
    actual_closed_seller = models.ForeignKey(
        SellerApplication, on_delete=models.CASCADE, null=True, blank=True, related_name='resolved_prediction_snapshots'
    )
    grade = models.CharField(max_length=1, choices=GRADE_CHOICES, null=True, blank=True)
    grade_score = models.FloatField(null=True, blank=True, help_text="0-100 raw score before A-F bucketing")
    grade_explanation = models.TextField(blank=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['buyer', '-created_at']),
            models.Index(fields=['is_resolved']),
        ]

    def __str__(self):
        status = f"resolved: {self.grade}" if self.is_resolved else "pending"
        return f"{self.buyer.company_name} → predicted {self.predicted_seller.company_name} ({status})"


class PageEvent(models.Model):
    """
    Anonymous-friendly funnel event for the pre-signup stages (landing page,
    signup started) that InvestorInterestEvent/AcquisitionInterestEvent can't
    cover since there's no authenticated user yet. Session-keyed until a user
    exists, then optionally linked once known.
    """
    EVENT_TYPES = [
        ('landing_view', 'Landing Page View'),
        ('signup_started', 'Signup Page Viewed'),
        ('signup_completed', 'Signup Completed'),
        ('dashboard_view', 'Dashboard/Match List Viewed'),
    ]

    session_key = models.CharField(max_length=40, db_index=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='page_events'
    )
    event_type = models.CharField(max_length=20, choices=EVENT_TYPES)
    role = models.CharField(max_length=20, blank=True)
    utm_source = models.CharField(max_length=100, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=['event_type', '-created_at']),
            models.Index(fields=['session_key']),
        ]

    def __str__(self):
        return f"{self.get_event_type_display()} ({self.session_key[:8]})"


# First-touch campaign source, kept in the session so it outlives the session-key
# change at login (Django's login() cycles the key but keeps the data) and the
# round trip to a social provider. Only the first VALID source is kept: a later
# untagged visit, a callback or a second tagged link never replaces it.
CAMPAIGN_SOURCE_SESSION_KEY = 'first_touch_source'
_CAMPAIGN_SOURCE_RE = re.compile(r'[a-z0-9][a-z0-9_.\-]{0,99}')


def campaign_source_from(request):
    """The request's ?utm_source= (or legacy ?ref=), normalised, or '' if absent/invalid."""
    raw = request.GET.get('utm_source') or request.GET.get('ref') or ''
    source = raw.strip().lower()
    return source if _CAMPAIGN_SOURCE_RE.fullmatch(source) else ''


def remember_campaign_source(request):
    """Store the first valid source on the session; return the stored source ('' if none)."""
    session = getattr(request, 'session', None)
    if session is None:
        return ''
    stored = session.get(CAMPAIGN_SOURCE_SESSION_KEY, '')
    if stored:
        return stored
    source = campaign_source_from(request)
    if source:
        session[CAMPAIGN_SOURCE_SESSION_KEY] = source
    return source


def log_page_event(request, event_type, role='', user=None):
    """
    Fire-and-forget funnel logger for pre-signup traffic — mirrors
    log_investor_event/log_buyer_event's "never break the calling view"
    contract. Dedupes per session+event_type+day so a page refresh doesn't
    spam rows.

    Attribution is first-touch: the first valid ?utm_source= (or ?ref=) is
    remembered on the session (remember_campaign_source) and written on the
    first row of this session that can carry it, so a later visit — with or
    without the param — never overwrites how the visitor actually arrived.

    signup_completed is different: it is keyed to the new account, not the
    day, and always goes through record_signup_completed (one row per user,
    carrying the remembered source).
    """
    if event_type == 'signup_completed':
        record_signup_completed(request, user, role=role)
        return
    from ops.impersonation import is_impersonating
    if is_impersonating():  # staff viewing as this user aren't the user
        return
    try:
        source = remember_campaign_source(request)
        if not request.session.session_key:
            request.session.create()
        session_key = request.session.session_key

        today_start = timezone.now().replace(hour=0, minute=0, second=0, microsecond=0)
        already_logged = PageEvent.objects.filter(
            session_key=session_key, event_type=event_type, created_at__gte=today_start
        ).exists()
        if not already_logged:
            utm_source = ''
            if source and not PageEvent.objects.filter(session_key=session_key).exclude(utm_source='').exists():
                utm_source = source
            PageEvent.objects.create(
                session_key=session_key, event_type=event_type, role=role, user=user, utm_source=utm_source,
            )
    except Exception as e:
        import logging
        logging.getLogger(__name__).warning(f"Failed to log page event: {str(e)}")


def record_signup_completed(request, user, role=''):
    """The one writer of signup_completed: at most one row per account, carrying the first-touch source.

    Used by the password signup view and by allauth's user_signed_up signal (social signups);
    log_page_event delegates here too. PageEvent is range-partitioned on created_at in
    PostgreSQL (migration 0050), which rules out a unique index on user alone, so the rule is
    kept by serialising on the account: a short transaction locks the user's auth row
    (SELECT ... FOR UPDATE, which needs only the app role's existing UPDATE privilege on
    auth_user), then checks for and creates the event. A concurrent attempt for the same
    account waits on that lock and then finds the row. Fire-and-forget: returns True if it
    wrote the row, False otherwise, and never raises into the calling view.
    """
    from ops.impersonation import is_impersonating
    if user is None or getattr(user, 'pk', None) is None or is_impersonating():
        return False
    try:
        source = remember_campaign_source(request)
        if not request.session.session_key:
            request.session.create()
        session_key = request.session.session_key
        from django.contrib.auth import get_user_model
        from django.db import transaction
        with transaction.atomic():
            # Lock the account row only (no joins), so FOR UPDATE never touches a nullable relation.
            locked = get_user_model().objects.select_for_update().filter(pk=user.pk).values_list('pk', flat=True)
            if not list(locked):
                return False
            if PageEvent.objects.filter(user_id=user.pk, event_type='signup_completed').exists():
                return False
            PageEvent.objects.create(
                session_key=session_key, event_type='signup_completed', role=role, user_id=user.pk,
                utm_source=source,
            )
        return True
    except Exception as e:
        import logging
        logging.getLogger(__name__).warning(f"Failed to record signup_completed: {str(e)}")
        return False


class SearchEvent(models.Model):
    """
    One row per non-empty search — the filter-based global_search page and
    the Zelda AI sidebar search are two different entry points to "look for
    a company," so `source` distinguishes them for the Engagement tab's
    'searches per user' metric.
    """
    SOURCE_CHOICES = [
        ('filter_search', 'Filter Search'),
        ('zelda_ai_search', 'Zelda AI Search'),
        ('zelda_ask', 'Ask Zelda (NL Query)'),
    ]

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='search_events'
    )
    session_key = models.CharField(max_length=40, blank=True)
    source = models.CharField(max_length=20, choices=SOURCE_CHOICES)
    query_summary = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=['user', '-created_at']),
            models.Index(fields=['-created_at']),
        ]

    def __str__(self):
        return f"{self.get_source_display()}: {self.query_summary[:40]}"


class DigestEngagementEvent(models.Model):
    """
    Funnel instrumentation for the weekly digest email — before this,
    there was zero visibility past "we called send_mail": the email was
    plain text with no link at all, so nothing could tell whether anyone
    opened or clicked it, let alone whether that led anywhere.

    token ties the sent/opened/clicked rows for one digest instance
    together without a self-referencing FK: _send_weekly_digests_body
    generates a fresh token and records 'sent'; the pixel/redirect views
    (matchmaking/views.py::digest_open_pixel/digest_click_redirect) look
    up the 'sent' row by token to know who to attribute the opened/clicked
    event to, then record it with that same token.
    """
    EVENT_TYPES = [
        ('sent', 'Digest Sent'),
        ('opened', 'Digest Opened'),
        ('clicked', 'Hero Match Clicked'),
    ]

    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='digest_engagement_events'
    )
    event_type = models.CharField(max_length=10, choices=EVENT_TYPES)
    token = models.UUIDField(default=uuid.uuid4, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=['token', 'event_type']),
            models.Index(fields=['event_type', '-created_at']),
        ]

    def __str__(self):
        return f"{self.recipient.username}: {self.get_event_type_display()}"


def log_search_event(request, source, query_summary):
    """
    Fire-and-forget search logger — never breaks the calling view, same
    contract as log_page_event/log_investor_event. Skips silently when
    there's nothing to search on (empty filters/query).
    """
    from ops.impersonation import is_impersonating
    if not query_summary or is_impersonating():
        return
    try:
        session_key = request.session.session_key or ''
        SearchEvent.objects.create(
            user=request.user if request.user.is_authenticated else None,
            session_key=session_key,
            source=source,
            query_summary=query_summary[:255],
        )
    except Exception as e:
        import logging
        logging.getLogger(__name__).warning(f"Failed to log search event: {str(e)}")


class MatchTrainingExample(models.Model):
    """
    Data-collection half of the match-feedback loop — logs every organic
    vote/accept/decline and every staff override/manual-intro as a labeled
    (anchor, candidate, label) triple. This is deliberately just the
    pipeline: no training code, no model artifact, no inference path lives
    here. Once there's enough volume, the ops Training Data page's JSONL
    export is what an offline training script would consume.
    """
    ANCHOR_TYPES = [
        ('INVESTOR', 'Investor'),
        ('BUYER', 'Buyer'),
    ]
    CANDIDATE_TYPES = [
        ('FOUNDER', 'Founder'),
        ('SELLER', 'Seller'),
    ]
    LABEL_CHOICES = [
        ('POSITIVE', 'Positive'),
        ('NEGATIVE', 'Negative'),
    ]
    SOURCE_CHOICES = [
        ('thumbs_up', 'Thumbs Up'),
        ('thumbs_down', 'Thumbs Down'),
        ('funded', 'Deal Funded'),
        ('closed', 'Deal Closed'),
        ('declined', 'Declined'),
        ('ops_override', 'Staff Override'),
        ('ops_manual_intro', 'Staff Manual Intro'),
    ]

    anchor_type = models.CharField(max_length=20, choices=ANCHOR_TYPES)
    anchor_id = models.PositiveIntegerField()
    candidate_type = models.CharField(max_length=20, choices=CANDIDATE_TYPES)
    candidate_id = models.PositiveIntegerField()
    label = models.CharField(max_length=20, choices=LABEL_CHOICES)
    source = models.CharField(max_length=20, choices=SOURCE_CHOICES)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['anchor_type', 'anchor_id']),
            models.Index(fields=['label', 'source']),
        ]

    def __str__(self):
        return f"{self.anchor_type}:{self.anchor_id} → {self.candidate_type}:{self.candidate_id} ({self.label}/{self.source})"


def log_training_example(anchor_type, anchor_id, candidate_type, candidate_id, label, source):
    """
    Fire-and-forget — mirrors log_investor_event's "never break the calling
    view" contract exactly.
    """
    from ops.impersonation import is_impersonating
    if is_impersonating():  # staff viewing as this user aren't the user
        return
    try:
        MatchTrainingExample.objects.create(
            anchor_type=anchor_type, anchor_id=anchor_id,
            candidate_type=candidate_type, candidate_id=candidate_id,
            label=label, source=source,
        )
    except Exception as e:
        import logging
        logging.getLogger(__name__).warning(f"Failed to log training example: {str(e)}")


class PitchVideoComment(models.Model):
    """
    A comment on a founder's or seller's pitch video — exactly one of
    founder/seller is set (enforced in the posting view, not a DB
    constraint, since cross-backend boolean-XOR CheckConstraints are
    unreliable on SQLite). Kept as one model rather than two parallel
    FounderPitchVideoComment/SellerPitchVideoComment classes since a
    comment's shape (author, body, timestamp) has nothing role-specific
    about it — unlike Connection/AcquisitionConnection, which really do
    have different lifecycle fields per side.
    """
    founder = models.ForeignKey(
        'matchmaking.Application', on_delete=models.CASCADE, null=True, blank=True,
        related_name='pitch_video_comments',
    )
    seller = models.ForeignKey(
        'matchmaking.SellerApplication', on_delete=models.CASCADE, null=True, blank=True,
        related_name='pitch_video_comments',
    )
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='pitch_video_comments_made')
    body = models.TextField(max_length=1000)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['founder', '-created_at']),
            models.Index(fields=['seller', '-created_at']),
        ]

    def __str__(self):
        target = self.founder.company_name if self.founder_id else self.seller.company_name
        return f"{self.author.username} on {target}'s pitch video"


class ProfileVideoQuerySet(models.QuerySet):
    def visible_elevator_pitches(self):
        """
        The Explore / Elevator Pitches feed source — PUBLISHED elevator
        pitches whose owning founder/seller profile is itself discoverable
        (not private, not archived, not staff-hidden, not review-denied).
        QUARANTINED and REMOVED videos never appear here: a single valid
        report is enough to pull a video out of this queryset (see
        ProfileVideo.quarantine). Anonymous visitors get the exact same
        list — Explore has no role gate.
        """
        founder_ok = (
            models.Q(founder__isnull=False)
            & models.Q(founder__is_private=False)
            & models.Q(founder__archived_at__isnull=True)
            & models.Q(founder__is_internal_profile=False)
            & models.Q(founder__is_hidden_by_staff=False)
            & ~models.Q(founder__review_status='DENIED')
        )
        seller_ok = (
            models.Q(seller__isnull=False)
            & models.Q(seller__is_private=False)
            & models.Q(seller__archived_at__isnull=True)
            & models.Q(seller__is_internal_profile=False)
            & models.Q(seller__is_hidden_by_staff=False)
            & ~models.Q(seller__review_status='DENIED')
        )
        return self.filter(
            kind=ProfileVideo.KIND_ELEVATOR_PITCH,
            status=ProfileVideo.STATUS_PUBLISHED,
        ).filter(founder_ok | seller_ok).select_related(
            'founder__user', 'seller__user',
        )


class ProfileVideo(models.Model):
    """
    A single typed short-form video attached to a founder (Application) or
    seller (SellerApplication) profile — exactly one of founder/seller is
    set (same one-model-two-owners pattern as PitchVideoComment; enforced
    in the managing view, plus the partial-unique constraints below).

    Phase 1 exposes only ELEVATOR_PITCH: the =<30-second clip that powers
    the anonymous Explore feed. The `kind` enum exists now so PRODUCT_DEMO
    / FOUNDER_STORY / CUSTOMER_PROOF can be added later without reworking
    storage or moderation. This is deliberately SEPARATE from
    Application.pitch_video / SellerApplication.pitch_video (the existing
    1-3 min authenticated "Pitch Videos" section), which is left intact.

    Moderation is publish-first: a video is PUBLISHED and publicly
    discoverable the moment it is uploaded. The first valid report
    QUARANTINEs it (pulled from Explore, queued for staff) — a report is a
    temporary takedown, never an automatic guilty verdict. Staff then
    either restore it (-> PUBLISHED) or remove it (-> REMOVED).
    """
    KIND_ELEVATOR_PITCH = 'ELEVATOR_PITCH'
    KIND_CHOICES = [
        (KIND_ELEVATOR_PITCH, 'Elevator Pitch (=<30s)'),
        # Phase 2+: ('PRODUCT_DEMO', ...), ('FOUNDER_STORY', ...), ('CUSTOMER_PROOF', ...)
    ]

    STATUS_PUBLISHED = 'PUBLISHED'
    STATUS_QUARANTINED = 'QUARANTINED'
    STATUS_REMOVED = 'REMOVED'
    STATUS_CHOICES = [
        (STATUS_PUBLISHED, 'Published'),
        (STATUS_QUARANTINED, 'Quarantined - under review'),
        (STATUS_REMOVED, 'Removed by staff'),
    ]

    ELEVATOR_MAX_MB = 30
    ELEVATOR_MAX_SECONDS = 30

    objects = ProfileVideoQuerySet.as_manager()

    founder = models.ForeignKey(
        'matchmaking.Application', on_delete=models.CASCADE, null=True, blank=True,
        related_name='profile_videos',
    )
    seller = models.ForeignKey(
        'matchmaking.SellerApplication', on_delete=models.CASCADE, null=True, blank=True,
        related_name='profile_videos',
    )
    kind = models.CharField(max_length=32, choices=KIND_CHOICES, default=KIND_ELEVATOR_PITCH)
    video = models.FileField(
        upload_to='elevator_pitches/%Y/%m/',
        validators=[
            FileExtensionValidator(allowed_extensions=['mp4', 'mov', 'webm']),
            MaxFileSizeValidator(max_mb=ELEVATOR_MAX_MB),
        ],
        help_text="=<30 seconds. MP4, MOV, or WEBM. Max 30MB.",
    )
    caption = models.CharField(
        max_length=140, blank=True,
        help_text="One line shown under your video in Explore - the one-sentence version of what you're building.",
    )
    duration_seconds = models.FloatField(
        null=True, blank=True, help_text="Reported by the browser at upload time.",
    )

    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_PUBLISHED)

    interested_users = models.ManyToManyField(
        settings.AUTH_USER_MODEL, related_name='interested_profile_videos', blank=True,
    )
    view_count = models.PositiveIntegerField(default=0)
    completed_view_count = models.PositiveIntegerField(
        default=0, help_text="Views that reached >=90% of the clip.",
    )

    # Denormalised moderation audit trail; per-report detail is on ProfileVideoReport.
    report_count = models.PositiveIntegerField(default=0)
    first_reported_at = models.DateTimeField(null=True, blank=True)
    quarantined_at = models.DateTimeField(null=True, blank=True)
    last_reviewed_at = models.DateTimeField(null=True, blank=True)
    last_reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='profile_videos_reviewed',
    )
    last_review_decision = models.CharField(max_length=16, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['kind', 'status', '-created_at']),
            models.Index(fields=['status', 'first_reported_at']),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=['founder', 'kind'], condition=models.Q(founder__isnull=False),
                name='uniq_founder_video_kind',
            ),
            models.UniqueConstraint(
                fields=['seller', 'kind'], condition=models.Q(seller__isnull=False),
                name='uniq_seller_video_kind',
            ),
        ]

    def __str__(self):
        return f"{self.get_kind_display()} - {self.owner_display} ({self.status})"

    @property
    def owner_profile(self):
        return self.founder or self.seller

    @property
    def role(self):
        return 'founder' if self.founder_id else 'seller'

    @property
    def owner_display(self):
        p = self.owner_profile
        return getattr(p, 'company_name', '') if p else ''

    @property
    def completion_rate(self):
        return (self.completed_view_count / self.view_count) if self.view_count else 0.0

    def quarantine(self, *, first_report_at=None):
        """First valid report pulls the video from Explore into the staff queue."""
        now = timezone.now()
        updates = ['status', 'updated_at']
        self.status = self.STATUS_QUARANTINED
        if self.quarantined_at is None:
            self.quarantined_at = now
            updates.append('quarantined_at')
        if self.first_reported_at is None:
            self.first_reported_at = first_report_at or now
            updates.append('first_reported_at')
        self.save(update_fields=updates)

    def _record_review(self, staff_user, status, decision):
        self.status = status
        self.last_reviewed_at = timezone.now()
        self.last_reviewed_by = staff_user
        self.last_review_decision = decision
        self.save(update_fields=[
            'status', 'last_reviewed_at', 'last_reviewed_by',
            'last_review_decision', 'updated_at',
        ])

    def restore(self, staff_user):
        """Staff decided the report was not upheld - back onto Explore."""
        self._record_review(staff_user, self.STATUS_PUBLISHED, 'RESTORED')
        self.reports.filter(decision=ProfileVideoReport.DECISION_PENDING).update(
            decision=ProfileVideoReport.DECISION_RESTORED,
            reviewed_at=timezone.now(), reviewed_by=staff_user,
        )

    def remove_by_staff(self, staff_user):
        """Staff upheld the report - permanently off Explore."""
        self._record_review(staff_user, self.STATUS_REMOVED, 'REMOVED')
        self.reports.filter(decision=ProfileVideoReport.DECISION_PENDING).update(
            decision=ProfileVideoReport.DECISION_UPHELD,
            reviewed_at=timezone.now(), reviewed_by=staff_user,
        )


class ProfileVideoReport(models.Model):
    """
    One viewer report against a ProfileVideo. Reporting requires a logged-in
    account (a deliberate abuse safeguard, since a single report is enough
    to hide a video). The report immediately quarantines the video but is
    explicitly a temporary takedown pending staff review, not a verdict -
    staff resolve each report as RESTORED or UPHELD.
    """
    REASON_CHOICES = [
        ('SCAM', 'Scam / fraudulent claim'),
        ('IMPERSONATION', 'Impersonation'),
        ('MISLEADING', 'Misleading information'),
        ('INAPPROPRIATE', 'Inappropriate content'),
        ('IP', 'Copyright / IP concern'),
        ('SPAM', 'Spam'),
        ('OTHER', 'Other'),
    ]
    DECISION_PENDING = 'PENDING'
    DECISION_RESTORED = 'RESTORED'
    DECISION_UPHELD = 'UPHELD'
    DECISION_CHOICES = [
        (DECISION_PENDING, 'Pending review'),
        (DECISION_RESTORED, 'Restored - report not upheld'),
        (DECISION_UPHELD, 'Upheld - video removed'),
    ]

    video = models.ForeignKey(ProfileVideo, on_delete=models.CASCADE, related_name='reports')
    reporter = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='profile_video_reports',
    )
    reason = models.CharField(max_length=16, choices=REASON_CHOICES)
    detail = models.TextField(max_length=1000, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    decision = models.CharField(max_length=16, choices=DECISION_CHOICES, default=DECISION_PENDING)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='profile_video_reports_reviewed',
    )

    class Meta:
        ordering = ['-created_at']
        constraints = [
            models.UniqueConstraint(
                fields=['video', 'reporter'], condition=models.Q(reporter__isnull=False),
                name='uniq_report_per_user_per_video',
            ),
        ]

    def __str__(self):
        return f"{self.get_reason_display()} report on video #{self.video_id}"



class PeerMarketBenchmark(models.Model):
    """
    Monthly Founder/Seller peer-market snapshot.

    The numeric comparisons are deterministic and stored as data. Model prose
    may explain the snapshot, but it never decides percentile/rank values.
    External peers are researched with cited public sources and frozen into the
    snapshot so a shared report never silently changes underneath its URL.
    """
    ROLE_CHOICES = [('founder', 'Founder'), ('seller', 'Seller')]

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='peer_market_benchmarks',
    )
    role = models.CharField(max_length=12, choices=ROLE_CHOICES)
    founder = models.ForeignKey(
        'Application', on_delete=models.CASCADE, null=True, blank=True,
        related_name='peer_market_benchmarks',
    )
    seller = models.ForeignKey(
        'SellerApplication', on_delete=models.CASCADE, null=True, blank=True,
        related_name='peer_market_benchmarks',
    )
    subject_name = models.CharField(max_length=255)
    cohort_label = models.CharField(max_length=255, blank=True)
    subject_snapshot = models.JSONField(default=dict, blank=True)
    interlink_benchmark = models.JSONField(default=dict, blank=True)
    external_peers = models.JSONField(default=list, blank=True)
    external_benchmark = models.JSONField(default=dict, blank=True)
    sources = models.JSONField(default=list, blank=True)
    narrative = models.TextField(blank=True)
    status = models.CharField(
        max_length=20,
        choices=[
            ('pending', 'Pending'),
            ('running', 'Running'),
            ('ready', 'Ready'),
            ('failed', 'Failed'),
        ],
        default='pending',
    )
    error_message = models.TextField(blank=True)
    generated_at = models.DateTimeField(null=True, blank=True)
    refresh_eligible_at = models.DateTimeField(null=True, blank=True)
    share_token = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    sharing_enabled = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def clean(self):
        super().clean()
        if self.role == 'founder' and (not self.founder_id or self.seller_id):
            raise ValidationError('Founder benchmarks require exactly one founder profile.')
        if self.role == 'seller' and (not self.seller_id or self.founder_id):
            raise ValidationError('Seller benchmarks require exactly one seller profile.')

    @property
    def can_refresh(self):
        return not self.refresh_eligible_at or timezone.now() >= self.refresh_eligible_at

    def __str__(self):
        return f"{self.subject_name} — {self.get_role_display()} Peer Market Benchmark"
