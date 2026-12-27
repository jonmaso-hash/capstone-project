import json
import logging
from urllib.parse import quote
from datetime import timedelta
from django.apps import apps
from django.conf import settings
from zelda_api.document_access import company_document_filter
from django.contrib import messages
from django.contrib.auth import get_user_model, login as auth_login
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import AuthenticationForm
from django.contrib.auth.views import PasswordResetView
from django.core.cache import cache
from django.core.mail import send_mail
from django.db.models import Avg, Count, Q
from django.db import transaction
from django.http import HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from . import last_signin, rate_limits
from .forms import SignupForm
from .redirects import remember_destination, requested_destination, safe_destination

# Core Matchmaking Engine Models
from matchmaking.services.ai_engine import calculate_zelda_advantage
from matchmaking.utils import clean_financial_input
from matchmaking.models import (
    Application, InvestorApplication, SellerApplication, BuyerApplication, Connection, Follow,
    log_page_event, record_signup_completed, BusinessEmailVerification, CompanyRepresentationAttestation,
    business_email_verified, company_matches_email_domain, current_company_representation,
    _resolve_company_name, ProfileVideo,
)
from notifications.models import Notification

# Shown to every user as their first notification — no money is exchanged
# on Interlink Foundry itself, so this needs to be stated plainly before
# anyone assumes the platform functions like a broker, escrow, or trust.
PLATFORM_DISCLAIMER_MESSAGE = (
    "Welcome to Interlink Foundry. We do not process payments or hold funds — "
    "Interlink Foundry is not a broker-dealer, escrow agent, or trustee. All "
    "deals are negotiated and financed directly between parties, off-platform."
)

# External/Third-Party Apps
from stream_chat import StreamChat

logger = logging.getLogger(__name__)

# Dynamic lookups prevent NameError failures if optional external apps aren't active
JobListing = None
if apps.is_installed('jobs'):
    try:
        from jobs.models import JobListing
    except ImportError:
        pass

Article = None
if apps.is_installed('blog'):
    try:
        from blog.models import Article
    except ImportError:
        pass


# =====================================================================
# AUTHENTICATION ENGINE VIEWS
# =====================================================================

# Shared by signup_view (password signup) and choose_role (social-login
# completion step) — the one place that maps a role choice to its onboarding URL.
ROLE_PROFILE_URLS = {
    'founder': 'usersettings:edit_founder_profile',
    'investor': 'usersettings:edit_investor_profile',
    'seller': 'usersettings:edit_seller_profile',
    'buyer': 'usersettings:edit_buyer_profile',
}


def signup_view(request):
    if request.user.is_authenticated:
        # Someone already signed in who followed a signup link — an Explore
        # card opened in a second tab, a shared link. Send them where the link
        # was pointing rather than to their own profile.
        return redirect(requested_destination(request)
                        or reverse("accounts:profile",
                                   kwargs={"username": request.user.username}))

    # Referral loop (growth app) — a link like /accounts/signup/?ref=CODE
    # stashes the code in session here at GET-time, so it survives through
    # to whichever role-profile form actually creates the new profile
    # (usersettings' edit_*_profile views consume it there).
    ref_code = request.GET.get('ref')
    if ref_code:
        request.session['pending_referral_code'] = ref_code

    # Same lifecycle for the destination the visitor was heading to before
    # they were asked to authenticate. Signup hands off to a role form which
    # redirects again, so a hidden field alone cannot carry it — it has to
    # survive to whichever edit_*_profile view finally creates the profile,
    # exactly like the referral code above. Validated here, at the door.
    remember_destination(request, requested_destination(request))

    selected_role = request.POST.get('role') if request.method == 'POST' else request.GET.get('role')
    selected_role = selected_role if selected_role in ROLE_PROFILE_URLS else ''

    if request.method == "POST":
        role = request.POST.get('role', '')
        if role not in ROLE_PROFILE_URLS:
            messages.error(request, "Please pick Founder, Investor, Seller, or Buyer before creating your account.")
            return redirect('accounts:signup')

        # 5 new accounts an hour per address (accounts/rate_limits.py). It counts
        # accounts, not submissions: a signup that fails validation un-counts
        # itself, so someone fumbling the password rules isn't slowed down.
        client_ip = rate_limits.client_ip(request)
        token = rate_limits.reserve('signup_ip', client_ip)
        if token is None:
            messages.error(request, f"Too many new accounts from this network. Try again {rate_limits.retry_phrase('signup_ip', client_ip)}.")
            return render(request, "accounts/signup.html", {
                "form": SignupForm(),
                "next_destination": requested_destination(request),
                "selected_role": selected_role,
            }, status=429)

        form = SignupForm(request.POST)
        if not form.is_valid():
            rate_limits.release(token)
        else:
            user = form.save()
            auth_login(request, user, backend='django.contrib.auth.backends.ModelBackend')
            last_signin.remember(request, last_signin.PASSWORD)
            Notification.objects.create(
                recipient=user, notification_type='SYSTEM', message=PLATFORM_DISCLAIMER_MESSAGE,
            )
            record_signup_completed(request, user, role=role)
            from matchmaking.product_analytics import track
            track('signup_completed', user.pk, f'user:{user.pk}', occurred_at=user.date_joined,
                  role=role, method='password')
            request.session['pending_profile_role'] = role
            messages.success(request, f"Welcome to Interlink Foundry, {user.username}!")
            return redirect(ROLE_PROFILE_URLS[role])
    else:
        form = SignupForm()
        log_page_event(request, 'signup_started')
    # Already validated — never reflect a raw ?next= back into the page.
    return render(request, "accounts/signup.html", {
        "form": form,
        "next_destination": requested_destination(request),
        "selected_role": selected_role,
    })


@login_required
def post_login_router(request):
    """
    LOGIN_REDIRECT_URL target for every login — password or social. An
    existing user with a role already picked goes straight to their
    dashboard; a brand-new social-login user (who never went through
    signup_view's role cards) lands on choose_role instead.
    """
    if getattr(request.user, 'match_founder_profile', None):
        return redirect('matchmaking:founder_dashboard')
    if getattr(request.user, 'match_investor_profile', None):
        return redirect('matchmaking:investor_dashboard')
    if getattr(request.user, 'match_seller_profile', None):
        return redirect('matchmaking:seller_dashboard')
    if getattr(request.user, 'match_buyer_profile', None):
        return redirect('matchmaking:buyer_dashboard')
    return redirect('accounts:choose_role')


@login_required
def choose_role(request):
    """
    Role-picker for users who are already authenticated but have no
    Founder/Investor/Seller/Buyer profile yet — the social-login equivalent
    of signup_view's role cards, minus the username/password fields since
    the account already exists.
    """
    if request.method == "POST":
        role = request.POST.get('role', '')
        if role not in ROLE_PROFILE_URLS:
            messages.error(request, "Please pick Founder, Investor, Seller, or Buyer to continue.")
            return redirect('accounts:choose_role')
        # Social-login signups skip signup_view entirely (no username/
        # password form to submit), so without this they'd never see the
        # platform disclaimer password-signup users get there. get_or_create
        # because, unlike signup_view (fires once, at account creation),
        # choose_role has no "first time only" guard of its own and is
        # reachable by URL more than once for the same user.
        Notification.objects.get_or_create(
            recipient=request.user, notification_type='SYSTEM', message=PLATFORM_DISCLAIMER_MESSAGE,
        )
        request.session['pending_profile_role'] = role
        return redirect(ROLE_PROFILE_URLS[role])
    return render(request, "accounts/choose_role.html")


@login_required
def create_profile(request):
    """Resume the selected role's existing form without creating a blank profile."""
    role = request.session.get('pending_profile_role')
    return redirect(ROLE_PROFILE_URLS.get(role, 'accounts:choose_role'))


@login_required
def dashboard(request):
    for role in ROLE_PROFILE_URLS:
        if getattr(request.user, f'match_{role}_profile', None):
            return redirect(f'matchmaking:{role}_dashboard')
    role = request.session.get('pending_profile_role')
    if role not in ROLE_PROFILE_URLS:
        role = 'founder'
    return redirect(f'matchmaking:{role}_dashboard')


def admin_login_redirect(request):
    """
    Django admin's own login form, replaced by the rate-limited one.

    The 5-per-username / 30-per-IP lockout lives in login_view, and the admin
    shipped a second sign-in form that it never covered -- so the superuser
    could be guessed at without limit by anyone who found the admin path.
    This route is registered ahead of admin.site.urls, so the admin's form is
    never served; `next` carries through, and staff still land in the admin.
    """
    if request.user.is_authenticated and not request.user.is_staff:
        # Already signed in, just not staff: sending them to the login page
        # would bounce them straight back here (login_view returns an
        # authenticated visitor to their destination), so say no and stop.
        # Same answer the ops dashboard gives a non-staff visitor.
        messages.error(request, "That area is restricted to staff.")
        return redirect('pages:home')

    destination = safe_destination(request.GET.get('next'), request) or '/' + settings.ADMIN_URL_PATH
    return redirect(f"{reverse('accounts:login')}?next={quote(destination)}")


def login_view(request):
    if request.user.is_authenticated:
        return redirect(requested_destination(request)
                        or reverse("accounts:profile",
                                   kwargs={"username": request.user.username}))

    if request.method == "POST":
        form = AuthenticationForm(data=request.POST)
        # 5 failed attempts per username and 30 per address, per 15 minutes
        # (accounts/rate_limits.py). Counted before the password is checked, so
        # the right password is refused too while a slowdown lasts; a successful
        # sign-in un-counts itself and clears its username's failures. The
        # message is the same whether or not the username exists.
        username = request.POST.get('username', '')
        tokens, refused = rate_limits.reserve_all([
            ('login_username', username),
            ('login_ip', rate_limits.client_ip(request)),
        ])
        if refused:
            messages.error(request, f"Too many sign-in attempts. Try again {rate_limits.retry_phrase(*refused)}.")
            return render(request, "accounts/login.html", {
                "form": AuthenticationForm(initial={'username': username}),
                "next_destination": requested_destination(request),
                "last_used": last_signin.last_used(request),
            }, status=429)
        if form.is_valid():
            for token in tokens:
                rate_limits.release(token)
            rate_limits.clear('login_username', username)
            user = form.get_user()
            auth_login(request, user)
            last_signin.remember(request, last_signin.PASSWORD)
            # A validated destination wins; otherwise defer to the shared
            # router rather than this view's old hardcoded "your own profile",
            # so password and social login converge on one routing contract.
            return redirect(requested_destination(request)
                            or 'accounts:post_login_router')
    else:
        form = AuthenticationForm()
    return render(request, "accounts/login.html", {
        "form": form,
        "next_destination": requested_destination(request),
        "last_used": last_signin.last_used(request),
    })


class RateLimitedPasswordResetView(PasswordResetView):
    """
    Django's password reset, limited to 3 requests an hour per address and 3
    per email (accounts/rate_limits.py). A refused request gets exactly the
    response an accepted one does -- the "check your email" page -- and simply
    sends nothing, so it reveals neither the limit nor whether the account
    exists. Served at django.contrib.auth's own URL and name; see config/urls.py.
    """

    def form_valid(self, form):
        _tokens, refused = rate_limits.reserve_all([
            ('password_reset_ip', rate_limits.client_ip(self.request)),
            ('password_reset_email', form.cleaned_data['email']),
        ])
        if refused:
            return HttpResponseRedirect(self.get_success_url())
        return super().form_valid(form)


# =====================================================================
# USER PROFILE DISPATCH LAYER
# =====================================================================

def _get_investor_readiness(application, principal):
    """
    `principal` is the viewer (Principal.from_request). Saved insights' source
    text is read only as far as the viewer's text access allows; a figure whose
    source the viewer may not read is not counted toward Financial Disclosure
    and is listed in financial_disclosure_unavailable instead (never a 403).

    Founder-side "Investor Readiness Center" (backlog #4's remaining
    concrete piece — the rest was already satisfied by existing
    infrastructure: the floating widget's Search/Notifications tabs, the
    Data Room's structured "Request Information" flow, and the Deal Room).

    Every number here is read from data Zelda (or the founder) has
    already produced — nothing is computed fresh or invented for this
    view. A dimension with no underlying data yet returns None ("not yet
    analyzed"), never a fabricated 0%, which would misreport "assessed
    and found lacking" for something that was simply never assessed:
      - Market Evidence: the real 'Market' row from compute_confidence_
        breakdown, off the founder's most recently analyzed document.
      - Financial Disclosure: compute_financial_completeness's real
        disclosed/total ratio, same document.
      - Company Verification: the founder's most recent real Truth Delta
        score.
      - Founder Verification: the real BusinessEmailVerification-backed
        is_verified flag (binary, so 0%/100% is the correct display, not
        a "not yet analyzed" case).
    The materials checklist is built the same way: an item only appears
    if the corresponding real artifact exists (pitch deck file, a
    generated IntelligenceMemo, a TruthDeltaReport, or an uploaded
    DataRoomDocument in that category) — no placeholder/locked rows for
    things that were never actually produced.
    """
    from zelda_api.vector_models import DocumentSource, IntelligenceMemo
    from zelda_api.truth_delta_models import TruthDeltaReport
    from zelda_api.confidence_breakdown import compute_confidence_breakdown, compute_financial_completeness
    from zelda_api.intelligence_pipeline import ZeldaIntelligencePipelineV2
    from matchmaking.models import DataRoomDocument

    founder_user = application.user

    latest_doc = DocumentSource.objects.filter(
        **company_document_filter(founder_user), status='analyzed'
    ).order_by('-created_at').first()

    market_evidence_pct = None
    financial_disclosure_pct = None
    financial_disclosure_unavailable = []
    has_intelligence_report = False
    if latest_doc:
        insights = list(latest_doc.insights.all())
        if insights:
            breakdown = compute_confidence_breakdown(insights)
            market_row = next((row for row in breakdown if row['category'] == 'Market'), None)
            if market_row:
                market_evidence_pct = round(market_row['confidence'] * 10)
            facts = ZeldaIntelligencePipelineV2()._build_structured_context(latest_doc, insights, principal)
            financial_disclosure_pct = round(compute_financial_completeness(facts)['ratio'] * 100)
            financial_disclosure_unavailable = [e['label'] for e in facts.get('_unavailable_evidence', [])]
        has_intelligence_report = IntelligenceMemo.objects.filter(document=latest_doc).exists()

    latest_truth_delta = TruthDeltaReport.objects.filter(
        **company_document_filter(founder_user, 'document__')
    ).order_by('-created_at').first()
    # The Truth Delta credibility score, named as what it is (R-003b). It is
    # verified / (verified + contradicted), NOT a share of claims verified, so
    # it is never shown as a percentage. Three states, because a blank card
    # reads as "not analyzed yet" (see the popover) and an analyzed deck with
    # nothing scoreable -- Nike: 0 verified, 0 contradicted -- was analyzed.
    company_credibility_score = None
    if not latest_truth_delta:
        company_credibility_status = 'not_analyzed'
    elif latest_truth_delta.overall_truth_score is None:
        company_credibility_status = 'insufficient_evidence'
    else:
        company_credibility_status = 'scored'
        company_credibility_score = round(latest_truth_delta.overall_truth_score)

    materials = []
    if application.pitch_deck:
        materials.append('Pitch Deck')
    if has_intelligence_report:
        materials.append('Zelda Intelligence Report')
    if latest_truth_delta:
        materials.append('Truth Delta Verification')
    for category, label in DataRoomDocument.CATEGORY_CHOICES:
        if category == 'OTHER':
            continue
        if DataRoomDocument.objects.filter(founder=application, category=category).exists():
            materials.append(label)

    return {
        'market_evidence_pct': market_evidence_pct,
        'financial_disclosure_pct': financial_disclosure_pct,
        'financial_disclosure_unavailable': financial_disclosure_unavailable,
        'company_credibility_score': company_credibility_score,
        'company_credibility_status': company_credibility_status,
        'founder_verification_pct': 100 if application.is_verified else 0,
        'materials': materials,
    }


def _zelda_advantage_payload(application):
    """
    The figures the Zelda Advantage widget computes from, as JSON.

    Separate from profile() so the source guard can exempt exactly these reads
    rather than the whole profile view -- which renders more of a founder's data
    than any other page, and is the last place a blanket exemption belongs.
    Only called once profile() has established that all three financial figures
    are visible to the viewer; it performs no check of its own.
    """
    return json.dumps({
        "revenue": float(clean_financial_input(application.current_revenue) or 0),
        "ask": float(clean_financial_input(application.raising_amount) or 0),
        "burn": float(clean_financial_input(application.monthly_burn_rate) or 1),
        "team_size": int(clean_financial_input(application.team_size) or 1),
        "years": int(clean_financial_input(application.years_in_business) or 0),
    })


@login_required
def profile(request, username=None, pk=None):
    """
    Renders user profile, calculates follow status, and fetches connections.
    """
    User = get_user_model()
    
    # 1. Resolve User
    if pk:
        viewed_user = get_object_or_404(User, pk=pk)
        return redirect("accounts:profile", username=viewed_user.username)
    viewed_user = get_object_or_404(User, username=username)

    # 2. Data Retrieval
    application = getattr(viewed_user, "match_founder_profile", None)
    investor_application = getattr(viewed_user, "match_investor_profile", None)
    seller_application = getattr(viewed_user, "match_seller_profile", None)
    buyer_application = getattr(viewed_user, "match_buyer_profile", None)

    # Verified Track Record — status='FUNDED'/'CLOSED' only reaches this
    # terminal state via the counterpart's confirmation (see
    # matchmaking.views.connection_action_view/acquisition_connection_action_view),
    # never a unilateral self-report, so it's safe to surface as a trust
    # signal. Always read off the canonical has_verified_funding/
    # verified_funding_count (Application, InvestorApplication) and
    # has_verified_sale/verified_sale_count (SellerApplication,
    # BuyerApplication) properties in matchmaking/models.py — the single
    # source of truth every surface (profile, bulletin board, Foundry
    # Pulse) reads from. This can NEVER be derived from a profile field,
    # user-entered text, an uploaded document, or AI inference — Zelda may
    # analyze a transaction, but only the counterparty-confirmed status
    # may verify one.
    has_verified_funded = bool(
        (application and application.has_verified_funding) or
        (investor_application and investor_application.has_verified_funding)
    )
    has_verified_sold = bool(
        (seller_application and seller_application.has_verified_sale) or
        (buyer_application and buyer_application.has_verified_sale)
    )

    # Drill-down list backing the "Verified Track Record" section — lets a
    # visitor inspect the actual transactions behind the badge/count rather
    # than just trusting the number, per the intended profile claims →
    # Zelda analysis → verified marketplace outcomes progression.
    verified_track_record = []
    if application and application.has_verified_funding:
        transactions = application.connections.filter(status='FUNDED').select_related('investor').order_by('-updated_at')
        count = application.verified_funding_count
        verified_track_record.append({
            'label': f"Funding outcome confirmed with {count} investor{'s' if count != 1 else ''}",
            'transactions': [{'counterparty': c.investor.company_name, 'date': c.updated_at} for c in transactions],
        })
    if investor_application and investor_application.has_verified_funding:
        transactions = investor_application.connections.filter(status='FUNDED').select_related('founder').order_by('-updated_at')
        count = investor_application.verified_funding_count
        verified_track_record.append({
            'label': f"Funding outcomes confirmed for {count} compan{'y' if count == 1 else 'ies'}",
            'transactions': [{'counterparty': c.founder.company_name, 'date': c.updated_at} for c in transactions],
        })
    if seller_application and seller_application.has_verified_sale:
        transactions = seller_application.acquisition_connections.filter(status='CLOSED').select_related('buyer').order_by('-updated_at')
        count = seller_application.verified_sale_count
        verified_track_record.append({
            'label': f"Sale outcome confirmed with {count} buyer{'s' if count != 1 else ''}",
            'transactions': [{'counterparty': c.buyer.company_name, 'date': c.updated_at} for c in transactions],
        })
    if buyer_application and buyer_application.has_verified_sale:
        transactions = buyer_application.acquisition_connections.filter(status='CLOSED').select_related('seller').order_by('-updated_at')
        count = buyer_application.verified_sale_count
        verified_track_record.append({
            'label': f"Sale outcomes confirmed for {count} compan{'y' if count == 1 else 'ies'}",
            'transactions': [{'counterparty': c.seller.company_name, 'date': c.updated_at} for c in transactions],
        })

    # Show the CIM download only to someone who may actually use it. Everyone
    # else gets a note instead of a button that would 404.
    from matchmaking.models import can_download_cim
    cim_downloadable = bool(
        seller_application and seller_application.cim_document
        and can_download_cim(request.user, seller_application)
    )

    # Every role the viewed user holds, via the one authority -- this used to
    # consult only founder and investor, so a seller or buyer who opted in was
    # still rendered as unreachable. See matchmaking.models.direct_messages_open.
    from matchmaking.models import direct_messages_open
    dm_enabled = direct_messages_open(viewed_user)

    # Fetch optional modules safely
    user_jobs = []
    if JobListing:
        user_jobs = JobListing.objects.filter(poster=viewed_user).order_by('-created_at')

    user_articles = []
    if Article:
        user_articles = Article.objects.filter(author=viewed_user).order_by('-created_on')

    # 3. Follow System
    is_following = False
    mutual_connections = User.objects.none()
    if request.user.is_authenticated:
        is_following = Follow.objects.filter(follower=request.user, following=viewed_user).exists()
        if viewed_user != request.user:
            viewer_following_ids = Follow.objects.filter(follower=request.user).values_list('following_id', flat=True)
            owner_following_ids = Follow.objects.filter(follower=viewed_user).values_list('following_id', flat=True)
            mutual_ids = set(viewer_following_ids) & set(owner_following_ids)
            mutual_connections = User.objects.filter(id__in=mutual_ids)

    following_list = Follow.objects.filter(follower=viewed_user).select_related("following")

    founder_milestones = application.milestones.all()[:10] if application else []

    # 3b. Profile Visibility — owner's own choices on which sections show to others
    from usersettings.models import UserSettings
    viewed_user_settings = UserSettings.for_user(viewed_user)

    # Per-field disclosure the founder controls (matchmaking/models.py). The
    # owner and staff get everything; anyone else sees only what the founder
    # has opened to them.
    from matchmaking.models import NEW_PROFILE_FIELD_VISIBILITY, can_view_profile_field
    visible_founder_fields = [
        name for name in NEW_PROFILE_FIELD_VISIBILITY
        if application is not None and can_view_profile_field(request.user, application, name)
    ]
    # The seller half of the page, under the seller's own policy. Same
    # authority; SELLER_FIELD_VISIBILITY supplies the fields and defaults.
    from matchmaking.models import SELLER_FIELD_VISIBILITY
    visible_seller_fields = [
        name for name in SELLER_FIELD_VISIBILITY
        if seller_application is not None and can_view_profile_field(request.user, seller_application, name)
    ]

    show_contact_info = True
    if viewed_user != request.user:
        if not viewed_user_settings.show_job_postings:
            user_jobs = []
        if not viewed_user_settings.show_articles:
            user_articles = []
        if not viewed_user_settings.show_business_connections:
            following_list = Follow.objects.none()
        if not viewed_user_settings.show_milestones:
            founder_milestones = []
        show_contact_info = viewed_user_settings.show_contact_info

    # 4. Privacy Gatekeeper — matchmaking.Application has no allowed_viewers
    # whitelist (that field only exists on the legacy accounts models and is
    # never populated anywhere), so a private profile is owner-only for now.
    # Mirrors the founder-only gate exactly: seller listings get the same
    # owner-only treatment as founder profiles; buyer/investor mandates do
    # not (their privacy only affects matching/discovery, not the page itself).
    if viewed_user != request.user and application and getattr(application, "is_private", False):
        return render(request, "accounts/profile_private.html", {"profile_user": viewed_user})
    if viewed_user != request.user and seller_application and getattr(seller_application, "is_private", False):
        return render(request, "accounts/profile_private.html", {"profile_user": viewed_user})

    # 5. Zelda Advantage Engine
    zelda_score, founder_data_json = None, None
    if application:
        has_advantage_access = (viewed_user == request.user)
        if not has_advantage_access:
            viewer_investor = getattr(request.user, "match_investor_profile", None)
            if viewer_investor and Connection.objects.filter(investor=viewer_investor, founder=application, status="ACCEPTED").exists():
                has_advantage_access = True
        
        # The advantage model needs all three figures, and its JSON falls back
        # to 0 or 1 for a missing one -- so a withheld revenue would render as
        # "$0 revenue", a false statement rather than a withheld one. If the
        # founder has kept any of them from this viewer, the widget takes the
        # same no-data path as a viewer without access. Gated on CONNECTED
        # above; this adds PRIVATE, which the connection check alone ignored.
        advantage_figures = ('current_revenue', 'raising_amount', 'monthly_burn_rate')
        if has_advantage_access and not all(f in visible_founder_fields for f in advantage_figures):
            has_advantage_access = False

        if has_advantage_access:
            zelda_score = calculate_zelda_advantage(application)
            founder_data_json = _zelda_advantage_payload(application)
    viewer_is_investor = (
    getattr(request.user, 'accounts_investor_profile', None) is not None or
    getattr(request.user, 'match_investor_profile', None) is not None
    ) if request.user.is_authenticated else False

    viewer_is_buyer = (
        getattr(request.user, 'match_buyer_profile', None) is not None
    ) if request.user.is_authenticated else False

    # Silent outcome tracking — investor viewing a founder's profile
    if viewer_is_investor and application and viewed_user != request.user:
        from matchmaking.models import log_investor_event
        log_investor_event(request.user, application, 'view')

    # Same pattern for the Business Marketplace — a buyer viewing a seller listing
    if viewer_is_buyer and seller_application and viewed_user != request.user:
        from matchmaking.models import log_buyer_event
        log_buyer_event(request.user, seller_application, 'view')

    # Unified view log — founder/seller view counts still come from the event
    # tables above (they predate this model and already have history), but
    # investor/buyer had no view tracking at all until now, and nothing
    # anywhere tracked time-on-page, so ProfileView is logged for every role.
    from ops.impersonation import is_impersonating
    if request.user.is_authenticated and viewed_user != request.user and not is_impersonating():
        from matchmaking.models import ProfileView
        if not request.session.session_key:
            request.session.create()
        ProfileView.objects.create(
            viewed_user=viewed_user, viewer=request.user, session_key=request.session.session_key,
        )

    profile_view_count = None
    if application:
        from matchmaking.models import InvestorInterestEvent
        profile_view_count = InvestorInterestEvent.objects.filter(founder=application, event_type='view').count()
    elif seller_application:
        from matchmaking.models import AcquisitionInterestEvent
        profile_view_count = AcquisitionInterestEvent.objects.filter(seller=seller_application, event_type='view').count()
    elif investor_application or buyer_application:
        from matchmaking.models import ProfileView
        profile_view_count = ProfileView.objects.filter(viewed_user=viewed_user).count()

    # Owner always sees their own count; other visitors only see it if the
    # profile owner has left "Show Profile View Count" enabled in Settings.
    if profile_view_count is not None and viewed_user != request.user:
        from usersettings.models import UserSettings
        if not UserSettings.for_user(viewed_user).show_profile_view_count:
            profile_view_count = None

    # IC Memo entry point — founder-only, gated the same way the memo view
    # itself is gated (owner, staff, or an accepted-connection investor).
    ic_memo_document_id = None
    if application:
        from zelda_api.ic_memo import can_view_ic_memo
        if can_view_ic_memo(request.user, application):
            from zelda_api.vector_models import DocumentSource
            pitch_deck_doc = DocumentSource.objects.filter(
                **company_document_filter(viewed_user), document_type='pitch_deck', status='analyzed'
            ).order_by('-created_at').first()
            if pitch_deck_doc:
                ic_memo_document_id = pitch_deck_doc.id

    # Privacy-preserving trust badges — thresholded booleans only, never the
    # underlying view/analyze counts. See matchmaking/growth_metrics.py::get_profile_trust_badges.
    from matchmaking.growth_metrics import get_profile_trust_badges
    profile_trust_badges = get_profile_trust_badges(application)

    # Data Room entry point — same gate as the data room page itself
    # (owner, staff, or an accepted-connection investor); titles are visible
    # from there, actual downloads need a separate founder-approved request.
    from matchmaking.models import can_view_data_room
    can_view_founder_data_room = can_view_data_room(request.user, application) if application else False

    # Verification History — the trust trend across every Truth Delta run
    # for this founder/seller's documents over time (e.g. "accurate across
    # three fundraising rounds"), not just the latest single-document
    # score. Same viewer gate as the underlying single-document Truth
    # Delta page itself (any investor/buyer, or the owner) — deliberately
    # NOT connection-gated like IC Memo, since aggregating something
    # already viewable one document at a time isn't a bigger disclosure
    # than an investor just opening each document's page individually.
    verification_history = []
    verification_reports_count = 0
    verification_unlocked = False
    if application or seller_application:
        can_view_verification_history = (
            viewed_user == request.user or viewer_is_investor or viewer_is_buyer or request.user.is_staff
        )
        if can_view_verification_history:
            from zelda_api.truth_delta_models import TruthDeltaReport, diff_verification_reports
            from zelda_api.truth_delta_models import ClaimedDatapoint

            base_reports_qs = TruthDeltaReport.objects.filter(**company_document_filter(viewed_user, 'document__'))
            verification_reports_count = base_reports_qs.count()
            # Truth Delta content is Premium — same founder/seller-controlled
            # asset model as the IC Memo: gated on the document owner's own
            # Premium, not the viewer's, so it's free for any investor/buyer
            # who can already see this page once the owner unlocks it.
            verification_unlocked = bool(
                request.user.is_staff
                or (application and application.is_premium)
                or (seller_application and seller_application.is_premium)
            )

            if verification_unlocked:
                category_labels = dict(ClaimedDatapoint.CATEGORY_CHOICES)

                def _display_category(code):
                    return category_labels.get(code, code.replace('_', ' ').title())

                verification_history = list(
                    base_reports_qs.select_related('document').order_by('-created_at')[:20]
                )
                # Attach non-persisted .trend/.stats to each report — in-memory
                # only, computed fresh from `details` every request rather than
                # stored, so there's no risk of it drifting stale. Category
                # codes are mapped to their display labels here (view/template
                # concern) — diff_verification_reports itself stays in terms
                # of raw category codes, which is what its own tests assert on.
                from zelda_api.ic_memo import coverage_counts, coverage_line, display_summary
                for i, report in enumerate(verification_history):
                    report.stats = report.verifiability_stats()
                    # Counts from the shared helper, never a percentage: "0/3
                    # claims verified (0%)" graded a private company's lack of
                    # public evidence as a failure. The line counts claims,
                    # one per claim row (RA-104).
                    counts = coverage_counts(report.claim_stats())
                    report.coverage_line = coverage_line(counts) if counts['total'] else ''
                    report.display_summary = display_summary(report)
                    trend = (
                        diff_verification_reports(report, verification_history[i + 1])
                        if i + 1 < len(verification_history) else None
                    )
                    report.trend = trend and {
                        'newly_verified': [_display_category(c) for c in trend['newly_verified']],
                        'lost_verification': [_display_category(c) for c in trend['lost_verification']],
                    }

    # The <=30s Explore elevator pitch, shown on the profile as the "trailer"
    # above the full pitch video. Non-owners only see it once it's PUBLISHED;
    # the owner always sees it (with its review status) so a quarantined clip
    # isn't silently missing.
    elevator_pitch = None
    _ep_owner = application or seller_application
    if _ep_owner:
        _ep_role = 'founder' if application else 'seller'
        _ep = ProfileVideo.objects.filter(
            kind=ProfileVideo.KIND_ELEVATOR_PITCH, **{_ep_role: _ep_owner},
        ).first()
        if _ep and (_ep.status == ProfileVideo.STATUS_PUBLISHED or viewed_user == request.user):
            elevator_pitch = _ep

    founder_zelda_products = []
    if application and viewed_user == request.user:
        from billing.zelda_catalog import catalog_with_purchase_state
        founder_zelda_products = catalog_with_purchase_state(request.user)

    context = {
        "profile_user": viewed_user,
        "application": application,
        "founder_pitch_core_complete": bool(application and (application.description or "").strip() and (application.reason_for_capital or "").strip()),
        "elevator_pitch": elevator_pitch,
        "ic_memo_document_id": ic_memo_document_id,
        "profile_trust_badges": profile_trust_badges,
        "has_verified_funded": has_verified_funded,
        "has_verified_sold": has_verified_sold,
        "verified_track_record": verified_track_record,
        "can_view_founder_data_room": can_view_founder_data_room,
        "verification_history": verification_history,
        "verification_reports_count": verification_reports_count,
        "verification_unlocked": verification_unlocked,
        "investor_application": investor_application,
        "seller_application": seller_application,
        "buyer_application": buyer_application,
        "zelda_score": zelda_score,
        "founder_data_json": founder_data_json,
        "is_following": is_following,
        "following_list": following_list,
        "user_articles": user_articles,
        "user_jobs": user_jobs,
        "dm_enabled": dm_enabled,
        "cim_downloadable": cim_downloadable,
        "viewer_is_investor": viewer_is_investor,
        "viewer_is_buyer": viewer_is_buyer,
        "profile_view_count": profile_view_count,
        "show_contact_info": show_contact_info,
        # Which founder-controlled fields this viewer may see. Computed once
        # here rather than asked per field in the template, so every field on
        # the page resolves against one consistent answer.
        "visible_founder_fields": visible_founder_fields,
        "visible_seller_fields": visible_seller_fields,
        "mutual_connections": mutual_connections,
        "founder_milestones": founder_milestones,
        "profile_picture": viewed_user_settings.profile_picture,
        "founder_zelda_products": founder_zelda_products,

    }

    return render(request, "accounts/profile.html", context)

@login_required
def redirect_to_own_profile(request):
    return redirect("accounts:profile", username=request.user.username)


def _build_insights_engine_context(events, role, role_profile):
    """
    Assembles every Premium-gated matchmaking.insights_engine computation
    for the profile_analysis view — kept out of the view body so the free
    branch never pays for these extra queries. `role` picks the
    founder/seller-specific breakdown (get_investor_focus_breakdown vs.
    get_buyer_deal_structure_breakdown); everything else is symmetric
    between the two interest-event models.
    """
    from matchmaking.insights_engine import (
        get_funnel_stats, get_conversion_rates, get_trending_stats, get_multi_metric_trends,
        get_engagement_score, get_strengths_and_improvements, get_interest_timeline,
        get_ai_insights, get_opportunity_alerts, get_recommendations,
        get_investor_focus_breakdown, get_buyer_deal_structure_breakdown,
    )

    funnel_stats = get_funnel_stats(events)
    trending_stats = get_trending_stats(events)
    engagement_score = get_engagement_score(funnel_stats, role_profile)
    context = {
        'funnel_stats': funnel_stats,
        'conversion_rates': get_conversion_rates(funnel_stats),
        'trending_stats': trending_stats,
        'multi_metric_trends': get_multi_metric_trends(events),
        'engagement_score': engagement_score,
        'strengths_and_improvements': get_strengths_and_improvements(engagement_score, role_profile),
        'interest_timeline': get_interest_timeline(events),
        'ai_insights': get_ai_insights(funnel_stats, trending_stats),
        'opportunity_alerts': get_opportunity_alerts(funnel_stats, trending_stats, events, role_profile),
        'recommendations': get_recommendations(funnel_stats, role_profile),
    }
    if role == 'founder':
        context['focus_breakdown'] = get_investor_focus_breakdown(events)
    elif role == 'seller':
        context['focus_breakdown'] = get_buyer_deal_structure_breakdown(events)
    return context


@login_required
def profile_analysis(request, username):
    """
    The private analytics home for all four account types — merges what
    used to be founder-only "Deck Analytics" with profile-view tracking,
    pitch video retention, blog/job/messaging metrics, and role-specific
    deal outcomes. Strictly owner-only, unlike the old deck_analytics view
    which also let staff peek.
    """
    viewed_user = get_object_or_404(get_user_model(), username=username)
    if request.user != viewed_user:
        messages.error(request, "You can only view your own Profile Analysis.")
        return redirect('accounts:profile', username=viewed_user.username)

    application = getattr(viewed_user, "match_founder_profile", None)
    investor_application = getattr(viewed_user, "match_investor_profile", None)
    seller_application = getattr(viewed_user, "match_seller_profile", None)
    buyer_application = getattr(viewed_user, "match_buyer_profile", None)

    # Profile Analysis is a Premium-member feature for every marketplace role.
    # Gate only this owner-only analytics view, before any analytics/match
    # queries run, so free accounts receive the upgrade surface but no data.
    role_profile = application or investor_application or seller_application or buyer_application
    is_premium_member = bool(role_profile and getattr(role_profile, 'is_premium', False))
    if not is_premium_member:
        return render(request, 'accounts/profile_analysis.html', {
            'profile_user': viewed_user,
            'application': application,
            'investor_application': investor_application,
            'seller_application': seller_application,
            'buyer_application': buyer_application,
            'profile_analysis_locked': True,
            'has_analytics_paywall': True,
            'is_premium_insights': False,
        })

    # Peer Market Benchmark: Founder/Seller Premium gets one external
    # research refresh every 30 days. Page loads only enqueue when a new
    # monthly snapshot is actually due, so refreshes do not consume extra
    # model/web-search spend.
    peer_market_benchmark = None
    peer_market_benchmark_seller = None
    if application and application.is_premium:
        from zelda_api.peer_benchmark import create_monthly_benchmark
        from zelda_api.tasks import generate_peer_market_benchmark
        peer_market_benchmark, created = create_monthly_benchmark(viewed_user, 'founder')
        if created:
            generate_peer_market_benchmark.delay(peer_market_benchmark.id)
    if seller_application and seller_application.is_premium:
        from zelda_api.peer_benchmark import create_monthly_benchmark
        from zelda_api.tasks import generate_peer_market_benchmark
        peer_market_benchmark_seller, created = create_monthly_benchmark(viewed_user, 'seller')
        if created:
            generate_peer_market_benchmark.delay(peer_market_benchmark_seller.id)

    # Founder-only private diagnostics now live inside Premium Founder
    # Insights rather than on the public/profile surface.
    investor_readiness = None
    if application:
        from zelda_api.principal import Principal
        investor_readiness = _get_investor_readiness(
            application, Principal.from_request(request, label='accounts:profile_analysis investor readiness'))
    founder_activity = None
    if application:
        from matchmaking.models import FounderMilestone
        founder_activity = {
            'last_login': viewed_user.last_login,
            'profile_updated_at': application.updated_at,
            'deck_uploaded_at': application.pitch_deck_uploaded_at,
            'last_milestone': FounderMilestone.objects.filter(founder=application).order_by('-created_at').first(),
        }

    from matchmaking.models import (
        ProfileView, PitchVideoView,
        InvestorInterestEvent, AcquisitionInterestEvent, MessageThread,
        Connection, AcquisitionConnection,
    )

    now = timezone.now()
    time_buckets_def = [
        ('last_hour', now - timedelta(hours=1)),
        ('last_day', now - timedelta(days=1)),
        ('last_month', now - timedelta(days=30)),
        ('last_year', now - timedelta(days=365)),
    ]

    # --- Profile Views: founder/seller keep their existing, longer-lived
    # event tables; investor/buyer only ever had ProfileView to draw from. ---
    if application:
        view_qs = InvestorInterestEvent.objects.filter(founder=application, event_type='view')
    elif seller_application:
        view_qs = AcquisitionInterestEvent.objects.filter(seller=seller_application, event_type='view')
    else:
        view_qs = ProfileView.objects.filter(viewed_user=viewed_user)

    total_views = view_qs.count()
    view_buckets = {label: view_qs.filter(created_at__gte=cutoff).count() for label, cutoff in time_buckets_def}
    view_buckets['all_time'] = total_views

    avg_duration_seconds = ProfileView.objects.filter(
        viewed_user=viewed_user, duration_seconds__isnull=False
    ).aggregate(avg=Avg('duration_seconds'))['avg']

    # --- Pitch Deck Analytics (founder, has deck) — shared with the IC memo
    # generator via matchmaking.growth_metrics.get_deck_engagement_stats so
    # the two surfaces can never disagree on the numbers. ---
    from matchmaking.growth_metrics import get_deck_engagement_stats
    deck_stats = get_deck_engagement_stats(application)

    # --- Pitch Video Analytics (founder, has video) ---
    video_stats = None
    if application and application.pitch_video:
        video_sessions = PitchVideoView.objects.filter(founder=application)
        video_total_sessions = video_sessions.count()
        retention_pct = None
        if video_total_sessions:
            ratios = [
                row.max_watched_seconds / row.video_duration_seconds
                for row in video_sessions if row.video_duration_seconds > 0
            ]
            if ratios:
                retention_pct = round(100 * sum(ratios) / len(ratios), 1)
        video_stats = {'total_sessions': video_total_sessions, 'retention_pct': retention_pct}

    # --- Video -> Profile Conversion Funnel (Pitch Videos section) ---
    pitch_video_funnel = None
    from matchmaking.growth_metrics import get_pitch_video_funnel
    if application and application.pitch_video:
        pitch_video_funnel = get_pitch_video_funnel(application, 'founder')
    elif seller_application and seller_application.pitch_video:
        pitch_video_funnel = get_pitch_video_funnel(seller_application, 'seller')

    # --- Blog Performance ---
    blog_stats = None
    if Article:
        from blog.models import Comment
        user_articles_qs = Article.objects.filter(author=viewed_user)
        if user_articles_qs.exists():
            top_comment = (
                Comment.objects.filter(article__author=viewed_user)
                .annotate(like_count=Count('likes'))
                .order_by('-like_count', '-created_on')
                .first()
            )
            blog_stats = {
                'total_likes': sum(a.total_likes() for a in user_articles_qs),
                'total_article_views': sum(a.views for a in user_articles_qs),
                'top_article': user_articles_qs.order_by('-views').first(),
                'top_comment': top_comment if top_comment and top_comment.like_count > 0 else None,
            }

    # --- Job Postings ---
    job_stats = None
    if JobListing:
        user_jobs_qs = JobListing.objects.filter(poster=viewed_user)
        if user_jobs_qs.exists():
            job_stats = {
                'listings': user_jobs_qs.order_by('-click_count'),
                'total_clicks': sum(j.click_count for j in user_jobs_qs),
            }

    # --- Messaging ---
    messaged_count = MessageThread.objects.filter(Q(user_a=viewed_user) | Q(user_b=viewed_user)).count()

    # --- Deal Outcomes ---
    founders_funded = Connection.objects.filter(investor=investor_application, status='FUNDED').count() if investor_application else None
    deals_closed = AcquisitionConnection.objects.filter(buyer=buyer_application, status='CLOSED').count() if buyer_application else None

    # --- Engagement Summary — already-logged event types nobody surfaces
    # today. Founder/seller see engagement targeting them; investor/buyer
    # see their own outbound activity (they're the actor, not the target). ---
    engagement = None
    is_premium_insights = False
    insights_engine_context = {}
    free_intro_requests = None
    free_thumbs_up = None
    if application:
        events = InvestorInterestEvent.objects.filter(founder=application)
        engagement = {
            'Intro Requests Received': events.filter(event_type='intro_request').count(),
            # A founder's thumbs-up signals come from investors (InvestorInterestEvent).
            'Marked relevant by investors': events.filter(event_type='thumbs_up').count(),
            'Memo Views': events.filter(event_type='memo_view').count(),
            'Truth Delta Views': events.filter(event_type='truth_delta_view').count(),
            'Times Analyzed': events.filter(event_type='analyze').count(),
        }
        is_premium_insights = application.is_premium
        free_intro_requests = engagement['Intro Requests Received']
        free_thumbs_up = engagement['Marked relevant by investors']
        if is_premium_insights:
            insights_engine_context = _build_insights_engine_context(events, role='founder', role_profile=application)
    elif seller_application:
        events = AcquisitionInterestEvent.objects.filter(seller=seller_application)
        engagement = {
            'Intro Requests Received': events.filter(event_type='intro_request').count(),
            'Marked Relevant by Buyers': events.filter(event_type='thumbs_up').count(),
            'Memo Views': events.filter(event_type='memo_view').count(),
            'Truth Delta Views': events.filter(event_type='truth_delta_view').count(),
            'Times Analyzed': events.filter(event_type='analyze').count(),
        }
        is_premium_insights = seller_application.is_premium
        free_intro_requests = engagement['Intro Requests Received']
        free_thumbs_up = engagement['Marked Relevant by Buyers']
        if is_premium_insights:
            insights_engine_context = _build_insights_engine_context(events, role='seller', role_profile=seller_application)
    elif investor_application:
        events = InvestorInterestEvent.objects.filter(investor=viewed_user)
        engagement = {
            'Intro Requests Sent': events.filter(event_type='intro_request').count(),
            'Companies Marked Relevant': events.filter(event_type='thumbs_up').count(),
            'Analyses Run': events.filter(event_type='analyze').count(),
        }
    elif buyer_application:
        events = AcquisitionInterestEvent.objects.filter(buyer=viewed_user)
        engagement = {
            'Intro Requests Sent': events.filter(event_type='intro_request').count(),
            'Businesses Marked Relevant': events.filter(event_type='thumbs_up').count(),
            'Analyses Run': events.filter(event_type='analyze').count(),
        }

    # Founder network snapshot moved from the dashboard summary strip into
    # Premium Profile Analysis. The workspaces themselves stay on Dashboard.
    network_summary = None
    if application:
        pending_count = Connection.objects.filter(
            founder=application,
            status__iexact='pending',
        ).exclude(initiated_by='FOUNDER').count()
        accepted_count = Connection.objects.filter(
            founder=application,
            status__in=['ACCEPTED', 'FUNDED_PENDING'],
        ).count()

        from matchmaking.match_components import evaluate_venture_match
        from matchmaking.match_score import Band
        recommendation_count = 0
        investors = InvestorApplication.objects.discoverable().exclude(review_status='DENIED')
        for investor in investors:
            if evaluate_venture_match(application, investor).band > Band.UNRANKED:
                recommendation_count += 1

        network_summary = {
            'pending_requests': pending_count,
            'accepted_connections': accepted_count,
            'recommendations': recommendation_count,
        }

    from usersettings.models import UserSettings
    context = {
        'profile_user': viewed_user,
        'application': application,
        'investor_application': investor_application,
        'seller_application': seller_application,
        'buyer_application': buyer_application,
        'profile_analysis_locked': False,
        # What visitors see of the view count, so the private breakdown below can say so.
        'public_view_count_shown': UserSettings.for_user(viewed_user).show_profile_view_count,
        'investor_readiness': investor_readiness,
        'founder_activity': founder_activity,
        'network_summary': network_summary,
        'has_analytics_paywall': True,
        'is_premium_insights': is_premium_insights,
        'show_full_engagement_summary': is_premium_insights or not (application or seller_application),
        'free_intro_requests': free_intro_requests,
        'free_thumbs_up': free_thumbs_up,
        **insights_engine_context,
        'total_views': total_views,
        'view_buckets': view_buckets,
        'avg_duration_seconds': round(avg_duration_seconds, 1) if avg_duration_seconds else None,
        'deck_stats': deck_stats,
        'video_stats': video_stats,
        'pitch_video_funnel': pitch_video_funnel,
        'blog_stats': blog_stats,
        'job_stats': job_stats,
        'messaged_count': messaged_count,
        'founders_funded': founders_funded,
        'deals_closed': deals_closed,
        'engagement': engagement,
        'peer_market_benchmark': peer_market_benchmark,
        'peer_market_benchmark_seller': peer_market_benchmark_seller,
    }
    return render(request, 'accounts/profile_analysis.html', context)


# =====================================================================
# EXTERNAL INTEGRATIONS & REALTIME CHAT COMMUNICATIONS (APIs)
# =====================================================================

@login_required
def get_stream_token(request):
    try:
        api_key = getattr(settings, 'STREAM_API_KEY', None)
        api_secret = getattr(settings, 'STREAM_API_SECRET', None)
        
        if not api_key or not api_secret:
            return JsonResponse({
                'error': 'Configuration Error',
                'details': 'STREAM_API_KEY or STREAM_API_SECRET missing from settings.py or environment configuration.'
            }, status=500)
            
        client = StreamChat(api_key=api_key, api_secret=api_secret)
        
        from matchmaking.stream_identity import stream_user_id
        user_id = stream_user_id(request.user.id)
        username = request.user.username
        
        # 1. Create the token
        token = client.create_token(user_id)
        
        # 2. CRITICAL FIX: Upsert the user into Stream's database immediately
        client.upsert_user({"id": user_id, "name": username})
        
        return JsonResponse({
            'api_key': api_key,
            'token': token,
            'user_id': user_id,
            'username': username
        })
        
    except Exception:
        logger.exception("Stream Token Generation & Upsert Failed")
        return JsonResponse({'error': 'Internal Server Error'}, status=500)


# =====================================================================
# AI ASSISTANCE CANVAS VIEW
# =====================================================================

@login_required
def ai_search_page(request):
    return render(request, "accounts/ai_search.html", {
        "investor_search": request.GET.get("scope") == "investors",
    })


@require_POST
@login_required
def account_search_api(request):
    try:
        data = json.loads(request.body)
        query_param = data.get('q', '').strip()
    except json.JSONDecodeError:
        return JsonResponse({"error": "Invalid JSON"}, status=400)

    if not query_param:
        return JsonResponse({"results": []})

    search_query = (
        Q(company_name__icontains=query_param) | 
        Q(sector__icontains=query_param) |
        Q(description__icontains=query_param)
    )

    # 🔒 FILTER BOUNDARIES: Enforces public alignment unless the request belongs to the owner
    results_queryset = Application.objects.filter(search_query).filter(
        Q(is_private=False, archived_at__isnull=True) | Q(user=request.user)
    )[:10]

    serialized_results = [
        {
            "title": app.company_name or "Untitled Application",
            "snippet": f"Sector: {app.sector} | Stage: {getattr(app, 'stage', '')}",
            "url": reverse("accounts:profile", kwargs={"username": app.user.username})
        }
        for app in results_queryset
    ]

    return JsonResponse({"status": "success", "results": serialized_results})


# =====================================================================
# PRIVACY MANAGEMENT LAYER (AJAX ENDPOINT)
# =====================================================================

@login_required
@require_POST
def toggle_privacy_view(request):
    try:
        data = json.loads(request.body)
        is_private_state = bool(data.get('is_private', False))
        
        founder_profile = Application.objects.filter(user=request.user).first()
        if founder_profile:
            founder_profile.is_private = is_private_state
            founder_profile.save(update_fields=['is_private'])

        investor_profile = InvestorApplication.objects.filter(user=request.user).first()
        if investor_profile:
            investor_profile.is_private = is_private_state
            investor_profile.save(update_fields=['is_private'])

        return JsonResponse({"status": "success", "is_private": is_private_state})
    except Exception:
        logger.exception("AJAX privacy toggle update failed.")
        return JsonResponse({"status": "error", "message": "Couldn't update your privacy setting."}, status=400)
    
@login_required
def zelda_dashboard_view(request):
    # 1. Use the exact same lookup method as your profile view
    application = getattr(request.user, "match_founder_profile", None)
    
    # 2. If it is STILL None, the database record genuinely doesn't exist for this user.
    if not application:
        messages.warning(request, "Please initialize your founder profile to access the Zelda Dashboard.")
        return redirect('usersettings:edit_founder_profile')
    
    # 3. Safely pass the data to the template
    context = {
        'application': application,
        'founder_data_json': json.dumps({
            'revenue': float(application.current_revenue or 0),
            'ask': float(application.raising_amount or 0),
            'burn': float(application.monthly_burn_rate or 1),
            'team': int(application.team_size or 1)
        })
    }
    return render(request, "accounts/zelda_dashboard.html", context)

@login_required
def update_criteria(request):
    if request.method == "POST":
        app = Application.objects.get(user=request.user)
        
        # Update inputs
        # No period is asked for here, so a changed amount clears the stored one.
        app.set_current_revenue(request.POST.get('revenue'))
        app.monthly_burn_rate = request.POST.get('burn')
        app.team_size = request.POST.get('team')
        app.save()
        
        # Run the engine
        calculate_zelda_advantage(app)
        
        # Return JSON instead of redirecting
        return JsonResponse({
            'status': 'success',
            'zelda_score': app.zelda_score,
            'runway_months': float(app.runway_months) if app.runway_months is not None else None
        })
        
@login_required
@require_POST
def toggle_dm_view(request):
    try:
        data = json.loads(request.body)
        is_enabled = bool(data.get('dm_enabled', False))
        
        # Every role the user holds, not the first match. All four role
        # profiles are OneToOne, so one account can hold all four, and direct
        # messaging is ONE account-level preference stored on role-specific
        # models. A partial write leaves the account's own roles disagreeing --
        # and because the read paths report "enabled if any role says so", a
        # partial DISABLE would keep advertising consent the user withdrew.
        from matchmaking.models import role_profiles
        written = []
        for profile in role_profiles(request.user):
            profile.allow_direct_messages = is_enabled
            profile.save(update_fields=['allow_direct_messages'])
            written.append(profile)

        if not written:
            # Persistence is what success means. This endpoint used to answer
            # "success" here, so a seller or buyer saw "Direct messaging is now
            # open", nothing was stored, and the switch silently reverted on
            # reload. A consent control that confirms an action it did not take
            # is worse than one that is missing.
            return JsonResponse({
                "status": "error",
                "message": "Add a founder, investor, seller or buyer profile before "
                           "changing your messaging setting.",
            }, status=400)

        return JsonResponse({"status": "success", "dm_enabled": is_enabled})
    except Exception:
        logger.exception("AJAX DM toggle update failed.")
        return JsonResponse({"status": "error", "message": "Couldn't update your messaging setting."}, status=400)


ROLE_PROFILE_ATTRS = (
    ('match_founder_profile', 'Founder'),
    ('match_investor_profile', 'Investor'),
    ('match_seller_profile', 'Seller'),
    ('match_buyer_profile', 'Buyer'),
)

BUSINESS_VERIFICATION_RESEND_COOLDOWN = 60  # seconds


@login_required
def business_verification(request):
    """
    Self-serve company-email verification.

    This flow proves control of a mailbox whose domain matches the company
    name on the user's profile. It deliberately does not grant the broader
    per-role is_verified state: mailbox control is not proof of ownership,
    title, or authority to represent a company.
    """
    resolved_company_name = _resolve_company_name(request.user)
    current_verification = BusinessEmailVerification.objects.filter(user=request.user).first()
    email_verified = business_email_verified(request.user)
    representation = current_company_representation(request.user, resolved_company_name)

    return render(request, "accounts/business_verification.html", {
        "email_verified": email_verified,
        "resolved_company_name": resolved_company_name,
        "current_verification": current_verification,
        "representation": representation,
        "representation_relationship_choices": CompanyRepresentationAttestation.RELATIONSHIP_CHOICES,
    })


@login_required
@require_POST
@transaction.atomic
def business_verification_request(request):
    business_email = (request.POST.get("business_email") or "").strip()

    if not business_email or "@" not in business_email:
        messages.error(request, "Enter a valid business email address.")
        return redirect("accounts:business_verification")

    resolved_company_name = _resolve_company_name(request.user)
    if not resolved_company_name:
        messages.error(request, "We couldn't find a company name on your account to verify against.")
        return redirect("accounts:business_verification")

    if not company_matches_email_domain(resolved_company_name, business_email):
        messages.error(request, "That email domain doesn't match your company name.")
        return redirect("accounts:business_verification")

    # Serialize issuance and confirmation even when there is no pending row.
    get_user_model().objects.select_for_update().get(pk=request.user.pk)
    latest = BusinessEmailVerification.objects.filter(user=request.user).order_by('-created_at', '-pk').first()
    if latest and (timezone.now() - latest.created_at).total_seconds() < BUSINESS_VERIFICATION_RESEND_COOLDOWN:
        messages.error(request, "Please wait a bit before requesting another code.")
        return redirect("accounts:business_verification")

    BusinessEmailVerification.objects.filter(user=request.user, status='PENDING').update(
        status='EXPIRED', code_hash='',
    )
    verification = BusinessEmailVerification.objects.create(
        user=request.user, business_email=business_email,
    )
    raw_code = verification.take_issued_code()

    try:
        send_mail(
            subject="Your Interlink Foundry company-email verification code",
            message=(
                f"Your Interlink Foundry company-email verification code is: {raw_code}\n\n"
                f"This code expires in 30 minutes. If you didn't request this, you can safely ignore this email."
            ),
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[business_email],
            fail_silently=True,
        )
        messages.success(request, f"A verification code was sent to {business_email}.")
    except Exception:
        messages.warning(request, "Code created, but the email failed to send.")

    return redirect("accounts:business_verification")


@login_required
@require_POST
@transaction.atomic
def business_verification_confirm(request):
    submitted_code = (request.POST.get("code") or "").strip()
    get_user_model().objects.select_for_update().get(pk=request.user.pk)
    verification = BusinessEmailVerification.objects.filter(user=request.user).order_by('-created_at', '-pk').first()

    if not verification or verification.status != 'PENDING':
        messages.error(request, "Request a verification code first.")
        return redirect("accounts:business_verification")

    if timezone.now() >= verification.expires_at:
        verification.status = "EXPIRED"
        verification.code_hash = ''
        verification.save(update_fields=["status", "code_hash"])
        messages.error(request, "That code has expired. Request a new one.")
        return redirect("accounts:business_verification")

    if verification.attempts >= BusinessEmailVerification.MAX_ATTEMPTS or not verification.matches_code(submitted_code):
        verification.attempts += 1
        if verification.attempts >= BusinessEmailVerification.MAX_ATTEMPTS:
            verification.status = "LOCKED"
            verification.code_hash = ''
            verification.save(update_fields=["attempts", "status", "code_hash"])
            messages.error(request, "Too many incorrect attempts. Request a new code.")
        else:
            verification.save(update_fields=["attempts"])
            messages.error(request, "That code is incorrect.")
        return redirect("accounts:business_verification")

    verification.status = "VERIFIED"
    verification.verified_at = timezone.now()
    verification.code_hash = ''
    verification.save(update_fields=["status", "verified_at", "code_hash"])

    messages.success(
        request,
        "Your company email is verified. This confirms control of the email address; "
        "it does not verify ownership, job title, or authority to represent the company.",
    )
    return redirect("accounts:business_verification")


@login_required
@require_POST
def company_representation_attest(request):
    resolved_company_name = _resolve_company_name(request.user)
    if not resolved_company_name:
        messages.error(request, "Add a company name to your profile before attesting representation.")
        return redirect("accounts:business_verification")

    if not business_email_verified(request.user):
        messages.error(
            request,
            "Verify a company email first. Email control and representation are recorded as separate trust signals.",
        )
        return redirect("accounts:business_verification")

    authorized = request.POST.get("authorized_to_represent") == "on"
    relationship = (request.POST.get("relationship") or "").strip()
    role_title = (request.POST.get("role_title") or "").strip()[:255]
    valid_relationships = {value for value, _ in CompanyRepresentationAttestation.RELATIONSHIP_CHOICES}

    if not authorized:
        messages.error(request, "You must explicitly attest that you are authorized to represent this company.")
        return redirect("accounts:business_verification")
    if relationship not in valid_relationships:
        messages.error(request, "Select your relationship to the company.")
        return redirect("accounts:business_verification")

    CompanyRepresentationAttestation.objects.filter(
        user=request.user,
        withdrawn_at__isnull=True,
    ).update(withdrawn_at=timezone.now())

    CompanyRepresentationAttestation.objects.create(
        user=request.user,
        company_name=resolved_company_name,
        relationship=relationship,
        role_title=role_title,
        authorized_to_represent=True,
    )
    messages.success(
        request,
        "Representation recorded as a self-attestation. Interlink has not independently verified your legal authority.",
    )
    return redirect("accounts:business_verification")


@login_required
@require_POST
def company_representation_withdraw(request):
    updated = CompanyRepresentationAttestation.objects.filter(
        user=request.user,
        withdrawn_at__isnull=True,
    ).update(withdrawn_at=timezone.now())
    if updated:
        messages.success(request, "Your representation self-attestation was withdrawn.")
    else:
        messages.info(request, "No active representation self-attestation was found.")
    return redirect("accounts:business_verification")


def _peer_benchmark_for_owner(user, benchmark_id):
    from matchmaking.models import PeerMarketBenchmark
    return get_object_or_404(PeerMarketBenchmark, pk=benchmark_id, user=user)


@login_required
def peer_market_benchmark_detail(request, benchmark_id):
    from zelda_api.peer_benchmark import (
        interlink_recalculated_at, prepare_external_report, safe_interlink_snapshot,
    )
    benchmark = _peer_benchmark_for_owner(request.user, benchmark_id)
    benchmark.interlink_recalculated_at = interlink_recalculated_at(benchmark.interlink_benchmark)
    benchmark.interlink_benchmark = safe_interlink_snapshot(benchmark.interlink_benchmark, benchmark.role)
    prepare_external_report(benchmark)
    return render(request, 'accounts/peer_market_benchmark.html', {
        'benchmark': benchmark,
        'is_public_share': False,
    })


@require_POST
@login_required
def peer_market_benchmark_share_toggle(request, benchmark_id):
    benchmark = _peer_benchmark_for_owner(request.user, benchmark_id)
    benchmark.sharing_enabled = not benchmark.sharing_enabled
    benchmark.save(update_fields=['sharing_enabled'])
    if benchmark.sharing_enabled:
        messages.success(request, 'Share link enabled.')
    else:
        messages.success(request, 'Share link disabled.')
    return redirect('accounts:peer_market_benchmark_detail', benchmark_id=benchmark.id)


def peer_market_benchmark_share(request, share_token):
    from matchmaking.models import PeerMarketBenchmark
    from zelda_api.peer_benchmark import (
        interlink_recalculated_at, prepare_external_report, protect_public_subject, safe_interlink_snapshot,
    )
    benchmark = get_object_or_404(
        PeerMarketBenchmark,
        share_token=share_token,
        sharing_enabled=True,
        status='ready',
    )
    benchmark.interlink_recalculated_at = interlink_recalculated_at(benchmark.interlink_benchmark)
    benchmark.interlink_benchmark = safe_interlink_snapshot(benchmark.interlink_benchmark, benchmark.role)
    prepare_external_report(benchmark)
    protect_public_subject(benchmark)
    return render(request, 'accounts/peer_market_benchmark.html', {
        'benchmark': benchmark,
        'is_public_share': True,
    })
