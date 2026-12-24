"""Fifty named launch questions. Missing evidence is never represented by zero."""
from collections import Counter, defaultdict
from datetime import timedelta
from statistics import mean

from django.utils import timezone

from billing.models import StripeCheckoutRecord, Subscription, TruthDeltaCreditPurchase, ZeldaOrder
from billing.payment_ledger import checkout_outcomes, first_live_payments, pending_live_payments, tracking_started_at
from matchmaking.models import (
    Application, BuyerApplication, InvestorApplication, SellerApplication, PageEvent,
    InvestorInterestEvent, AcquisitionInterestEvent, PitchVideoView,
)
from .models import LaunchEvent, ReferralInvite


# Title, precise measurement contract / missing integration. Ordinals are stable.
GROUPS = [
    ('Zelda purchases & discovery', [
        ('Zelda buyer percentage', 'Distinct live cash buyers / enrolled users. Credit packs and legacy valuation unlocks count; credit redemptions are not new sales.'),
        ('Number of Zelda buyers', 'Distinct users with a live Stripe Zelda, credit-pack or legacy valuation purchase and a paid_at timestamp.'),
        ('Most purchased product', 'Rank live cash purchases by SKU; include ties. Bundles are one SKU, not sales of each included tool.'),
        ('Least purchased product', 'Lowest sales among currently available SKUs, including zero sales and ties. Exposure time is not normalized; Coming Soon SKUs are excluded.'),
        ('Floating icon clicks', 'Unique users and total browser-reported clicks, starting when cohort tracking is deployed.'),
        ('Icon click → purchase', 'Unique clickers with a later live cash purchase within 7 days / clickers whose first-click window has matured.'),
        ('Icon click → close', 'Icon-open sessions with a reported close / icon-open sessions. Includes close after using a tool; not a bounce rate.'),
        ('Time in Zelda suite', 'Visible-open seconds / observed panel sessions, capped at 60 seconds per heartbeat; best-effort browser telemetry.'),
    ]),
    ('Signup & activation', [
        ('Role breakdown', 'Count and percentage by current profile role; multi-role and no-role users have explicit categories.'),
        ('Onboarding completion', 'Current profile matching-vector presence, consistent with existing platform funnel; not proof of every onboarding field.'),
        ('Time to complete onboarding', 'Mean signup-to-first observed matching-vector completion in minutes, from new server completion events. Existing unobserved completions are not backdated.'),
        ('Pitch / deal upload rate', 'Founder/Seller users with a deck or CIM, a profile or Explore pitch video (not removed by staff) or a data-room document / users with a Founder/Seller profile.'),
        ('Time to first Aha action', 'Needs ordered first Zelda run, actual match impression/view and Deal Room opened events for every role.'),
        ('Empty profile count', 'No role profile, or all role profiles lack both a company name and thesis/description.'),
        ('Entity verification completion', 'Founder users with a completed Entity check attached to their own business / Founder users. Completion does not mean a registry record matched or a trust badge was earned.'),
        ('Acquisition source', 'First signup_completed PageEvent source. Missing attribution is Unknown, not assumed Direct.'),
    ]),
    ('Revenue, promo & renewal', [
        ('Free → paid conversion by role', 'Needs a live subscription payment ledger; is_premium can reflect gifts/referrals and is not cash payment.'),
        ('First-month promo uptake', 'Needs paid invoice discount and promotion-code snapshots; checkout requests alone do not prove redemption.'),
        ('Month 1 → Month 2 renewal', 'Needs paid second invoice at the actual undiscounted price / promo users whose renewal invoice is due.'),
        ('Stripe checkout abandonment', 'Live Checkout sessions (memberships, Zelda products, credit packs) that Stripe expired / sessions that expired or were completed. Completed includes delayed payments still pending or later failed: the customer did not abandon. Open sessions are shown separately and excluded. Sandbox is excluded; counted from when payment tracking began.'),
        ('Signup → first payment', 'Time from signup to the earliest positive live payment Stripe confirmed: a paid Checkout session, a delayed payment that succeeded, or a membership invoice whose Stripe-collected amount Stripe verified (invoices marked paid outside Stripe never count). $0 trials and fully discounted first months count from the later paid invoice. Sandbox is excluded; counted from when payment tracking began.'),
        ('Net MRR & one-time revenue', 'Needs recurring price/interval, discounts and refunds from live invoices. One-time product revenue is shown separately below.'),
        ('Failed payments / involuntary churn', 'Needs invoice.payment_failed and payment-intent failure reasons, deduplicated by invoice/payment ID.'),
        ('Refunds & chargebacks', 'Needs live refund/dispute webhooks and a separate structured user-reported reason; do not infer a cause.'),
    ]),
    ('Zelda usage & depth', [
        ('Feature-level run count', 'Needs actual queued/start events for every tool; report-ready events count finished purchases, not tool invocations.'),
        ('Repeat Zelda usage within 7 days', 'Needs per-tool run IDs; denominator includes only first-run users observed for a full 7 days.'),
        ('Report completion vs abandonment', 'Needs queue/start/terminal lifecycle plus actual report views/downloads; ready is not the same as read.'),
        ('Report share / export rate', 'Needs authorized download/share success events; clicking Print does not prove a PDF export.'),
        ('Icon clicks by page', 'Browser-reported clicks grouped by a fixed page category; never store raw URLs or query strings.'),
        ('Real vs test / junk uploads', 'Needs a reviewed quality label. Do not classify a private company as junk using an unvalidated heuristic.'),
        ('AI / API cost per active user', 'Needs provider usage IDs, input/output/cache tokens, price version, registry and compute cost; unknown costs stay unknown.'),
        ('Zelda errors / timeouts', 'Needs all pipeline job terminal states and a documented stalled-job threshold, including free tools.'),
    ]),
    ('Matching & Deal Rooms', [
        ('Match click-through rate', 'Needs deduplicated match impressions and clicks, rather than dividing profile views by users.'),
        ('Cross-role interaction', 'Unique cohort users sending an introduction/message in existing Investor/Buyer interest events; sender-side coverage only.'),
        ('Deal Room creation & activity', 'Needs room-created/opened and message/file events from both marketplace chat paths and external rooms.'),
        ('Pitch video engagement', 'Existing founder video view sessions by cohort viewers: plays and mean furthest-position / duration. Not continuous watch time.'),
        ('Data room view → request', 'Needs listing impressions joined to access requests on the same listing and attribution window.'),
        ('72-hour ghosting', 'Needs request/message IDs linked to replies; use only requests at least 72 hours old.'),
        ('Marketplace balance', 'Current role profiles among users with a login event in the last 7 days; multi-role users can appear on both sides.'),
    ]),
    ('Retention & support', [
        ('Day 1 / 7 / 30 retention', 'Login in [signup + N days, signup + N + 1 days), divided by users whose full return window has elapsed.'),
        ('Session frequency & duration', 'Needs server session-start and visible active-duration events by role and entitlement; logins alone are not sessions.'),
        ('Power users', 'Top 10 users by observed launch events, excluding heartbeats and signups. Counts reflect instrumented actions only.'),
        ('At-risk paid users', 'Active subscription users older than 7 days with no recorded login in 7 days. Subscription status is an entitlement proxy.'),
        ('Cancellation reasons', 'Needs structured, optional exit reason recorded on cancellation; never infer it from account activity.'),
        ('Support / bug reports', 'Needs a support intake source with page/feature labels and deduplicated issue IDs.'),
        ('Email opens, clicks & reactivation', 'Needs verified Resend delivery/open/click events linked to campaign and subsequent login; opens are a privacy-affected proxy.'),
    ]),
    ('Referrals & unit economics', [
        ('Referral / invite rate', 'Unique cohort inviters / cohort users; sent and accepted invite counts from ReferralInvite.'),
        ('CAC vs Month 1 / 2 revenue', 'Needs dated channel spend and live net cash ledger. Zero spend and unknown spend must remain distinct.'),
        ('Free-tier AI cost', 'Needs a per-request usage ledger and entitlement at request time, not the current subscription status.'),
        ('Early Zelda use vs conversion / retention', 'Needs first-session boundaries, actual tool runs, paid invoice events, and equal observation windows; association is not causation.'),
    ]),
]


def percentage(numerator, denominator):
    return f'{numerator}/{denominator} ({100 * numerator / denominator:.1f}%)' if denominator else 'N/A (no eligible users)'


def duration(td):
    hours = td.total_seconds() / 3600
    return f'{hours:.1f} hours' if hours < 48 else f'{hours / 24:.1f} days'


def tracking_note(cohort):
    """When payment tracking began, and whether the cohort started before it."""
    started = tracking_started_at()
    if started is None:
        return 'Payment tracking has not started (ledger migration not applied).'
    note = f'Tracked from {started:%Y-%m-%d %H:%M} UTC.'
    if cohort.starts_at < started:
        note += ' Incomplete: the cohort started before payment tracking, so earlier sessions and payments are missing.'
    return note


def abandonment(user_ids, cohort, now):
    counts, overdue = checkout_outcomes(user_ids, now)
    expired = counts[StripeCheckoutRecord.EXPIRED]
    completed = sum(counts[s] for s in (StripeCheckoutRecord.PAID, StripeCheckoutRecord.PENDING,
                                        StripeCheckoutRecord.NO_PAYMENT, StripeCheckoutRecord.FAILED))
    rate = (f'{expired}/{expired + completed} ({100 * expired / (expired + completed):.1f}%) expired'
            if expired + completed else 'No finished live Checkout sessions yet')
    open_note = f'{counts[StripeCheckoutRecord.OPEN]} still open'
    if overdue:
        open_note += f' ({overdue} past their expiry with no Stripe event yet)'
    parts = [rate, open_note]
    if counts[StripeCheckoutRecord.PENDING]:
        parts.append(f'{counts[StripeCheckoutRecord.PENDING]} completed, awaiting delayed payment')
    if counts[StripeCheckoutRecord.FAILED]:
        parts.append(f'{counts[StripeCheckoutRecord.FAILED]} completed, delayed payment failed')
    return '; '.join(parts) + '. ' + tracking_note(cohort)


def first_payment(members, cohort):
    joined = {m.user_id: m.joined_at for m in members if m.user_id}
    first = first_live_payments(joined)
    waits = sorted(first[uid] - joined[uid] for uid in first if first[uid] >= joined[uid])
    pending = pending_live_payments(joined)
    awaiting = (f' {pending} invoice{"s" if pending != 1 else ""} awaiting Stripe verification, not counted yet.'
                if pending else '')
    if not waits:
        return (f'No confirmed live payments yet ({percentage(0, len(members))} paid).{awaiting} '
                + tracking_note(cohort))
    middle = len(waits) // 2
    median = waits[middle] if len(waits) % 2 else (waits[middle - 1] + waits[middle]) / 2
    average = sum(waits, timedelta(0)) / len(waits)
    return (f'{percentage(len(waits), len(members))} paid; median {duration(median)}, '
            f'mean {duration(average)}.{awaiting} ' + tracking_note(cohort))


def build_dashboard(cohort, now=None):
    now = now or timezone.now()
    members = list(cohort.members.select_related('user').all())
    ids = [m.user_id for m in members if m.user_id]
    size = len(members)  # Deleted/inactive members never silently disappear.
    member_by_user = {m.user_id: m for m in members if m.user_id}
    profiles = defaultdict(list)
    for model, role, vector in (
        (Application, 'Founder', 'description_vector'), (InvestorApplication, 'Investor', 'focus_vector'),
        (SellerApplication, 'Seller', 'description_vector'), (BuyerApplication, 'Buyer', 'focus_vector'),
    ):
        for profile in model.objects.filter(user_id__in=ids):
            profiles[profile.user_id].append((role, profile, getattr(profile, vector) is not None))
    roles = {uid: '/'.join(p[0] for p in rows) for uid, rows in profiles.items()}
    counts = Counter(roles.get(m.user_id, 'Deleted account' if m.user_id is None else 'No role yet') for m in members)
    events = list(LaunchEvent.objects.filter(member__cohort=cohort).order_by('occurred_at', 'pk'))
    clicks = [e for e in events if e.kind == 'zelda_icon_click']
    opens = {(e.member_id, e.properties.get('session')) for e in events if e.kind == 'zelda_panel_open'}
    closes = {(e.member_id, e.properties.get('session')) for e in events if e.kind == 'zelda_panel_close'}
    click_sessions = {(e.member_id, e.properties.get('session')) for e in clicks}
    first_click = {}
    for event in clicks:
        first_click.setdefault(event.member_id, event.occurred_at)
    # A live-mode Stripe Checkout session is the available on-disk proof that
    # these are real cash purchases. Sandbox and credit-redemption orders stay out.
    orders = list(ZeldaOrder.objects.filter(user_id__in=ids, paid_at__isnull=False,
        stripe_session_id__startswith='cs_live_').values('user_id', 'product', 'paid_at', 'amount', 'currency'))
    credit_purchases = list(TruthDeltaCreditPurchase.objects.filter(user_id__in=ids, paid_at__isnull=False,
        stripe_session_id__startswith='cs_live_').values('user_id', 'paid_at', 'amount', 'currency'))
    purchases = orders + [{**p, 'product': 'truth_delta_credit_pack'} for p in credit_purchases]
    from zelda_api.models import ValuationPurchase
    legacy = list(ValuationPurchase.objects.filter(user_id__in=ids, stripe_checkout_session_id__startswith='cs_live_')
        .values('user_id', 'paid_at', 'stripe_checkout_session_id'))
    # Legacy unlocks do not store the charged amount/currency. Count buyers
    # and purchases, but never reconstruct cash using today's price list.
    known_sessions = set(ZeldaOrder.objects.filter(user_id__in=ids).values_list('stripe_session_id', flat=True))
    purchases += [{**p, 'product': 'valuation'} for p in legacy if p['stripe_checkout_session_id'] not in known_sessions]
    buyers = {o['user_id'] for o in purchases}
    ranked = Counter(o['product'] for o in purchases)
    from billing.zelda_catalog import ALL_STRIPE_PRODUCTS, is_coming_soon
    available = {sku: ranked[sku] for sku in ALL_STRIPE_PRODUCTS if not is_coming_soon(sku)}
    gross = Counter()
    for order in purchases:
        if 'amount' in order:
            gross[order['currency'].upper()] += order['amount']
    mature_clickers = {mid for mid, at in first_click.items() if at + timedelta(days=7) <= now}
    converted = {member_by_user[o['user_id']].pk for o in purchases
        if member_by_user[o['user_id']].pk in mature_clickers
        and first_click[member_by_user[o['user_id']].pk] < o['paid_at']
        <= first_click[member_by_user[o['user_id']].pk] + timedelta(days=7)}
    sources = dict(PageEvent.objects.filter(user_id__in=ids, event_type='signup_completed')
        .order_by('-created_at').values_list('user_id', 'utm_source'))
    sources_count = Counter(sources.get(m.user_id) or 'Unknown' for m in members)
    complete = sum(any(p[2] for p in profiles.get(m.user_id, [])) for m in members)
    first_completion = {}
    for event in events:
        if event.kind == 'profile_complete':
            first_completion.setdefault(event.member_id, event.occurred_at)
    completion_minutes = [(first_completion[m.pk] - m.joined_at).total_seconds() / 60 for m in members
                          if m.pk in first_completion and first_completion[m.pk] >= m.joined_at]
    from zelda_api.entity_verification_models import EntityVerificationReport
    founders = {uid for uid, rows in profiles.items() if any(role == 'Founder' for role, _, _ in rows)}
    checked_founders = EntityVerificationReport.objects.filter(founder_profile__user_id__in=founders,
        status=EntityVerificationReport.COMPLETE).values('founder_profile__user_id').distinct().count()
    empty = sum(not profiles.get(m.user_id) or all(not (getattr(p, 'company_name', '') or
        getattr(p, 'description', '') or getattr(p, 'investment_focus', '') or getattr(p, 'acquisition_thesis', ''))
        for _, p, _ in profiles[m.user_id]) for m in members if m.user_id)
    upload_users, supply_users = set(), set()
    for uid, rows in profiles.items():
        for role, profile, _ in rows:
            if role in ('Founder', 'Seller'):
                supply_users.add(uid)
                # Founders upload a deck; sellers upload a CIM. Both can have a profile pitch video.
                if profile.pitch_video or (profile.pitch_deck if role == 'Founder' else profile.cim_document):
                    upload_users.add(uid)
    from matchmaking.models import DataRoomDocument, ProfileVideo
    # Data room uploads belong to founders in the current schema.
    upload_users.update(DataRoomDocument.objects.filter(founder__user_id__in=supply_users)
        .values_list('founder__user_id', flat=True))
    # Explore elevator pitches are pitch-video uploads too, unless staff removed them.
    explore = ProfileVideo.objects.exclude(status=ProfileVideo.STATUS_REMOVED)
    upload_users.update(explore.filter(founder__user_id__in=supply_users).values_list('founder__user_id', flat=True))
    upload_users.update(explore.filter(seller__user_id__in=supply_users).values_list('seller__user_id', flat=True))
    interactions = set(InvestorInterestEvent.objects.filter(investor_id__in=ids,
        event_type__in=['message_sent', 'intro_request']).values_list('investor_id', flat=True))
    interactions.update(AcquisitionInterestEvent.objects.filter(buyer_id__in=ids,
        event_type__in=['message_sent', 'intro_request']).values_list('buyer_id', flat=True))
    videos = list(PitchVideoView.objects.filter(viewer_id__in=ids, video_duration_seconds__gt=0))
    logins = defaultdict(list)
    for event in events:
        if event.kind == 'login':
            logins[event.member_id].append(event.occurred_at)
    active_ids = {m.user_id for m in members if any(at >= now - timedelta(days=7) for at in logins[m.pk])}
    supply = sum(any(r in ('Founder', 'Seller') for r, _, _ in profiles[uid]) for uid in active_ids)
    demand = sum(any(r in ('Investor', 'Buyer') for r, _, _ in profiles[uid]) for uid in active_ids)
    retention = []
    for day in (1, 7, 30):
        eligible = [m for m in members if m.joined_at + timedelta(days=day + 1) <= now]
        returned = sum(any(m.joined_at + timedelta(days=day) <= at < m.joined_at + timedelta(days=day + 1)
            for at in logins[m.pk]) for m in eligible)
        retention.append(f'Day {day}: {percentage(returned, len(eligible))}')
    actions = Counter(e.member_id for e in events if e.kind not in ('zelda_panel_heartbeat', 'signup_completed'))
    positions = {m.pk: m.position for m in members}
    power = [f'#{positions[mid]}: {n} observed actions' for mid, n in actions.most_common(10)]
    active_subscribers = set(Subscription.objects.filter(user_id__in=ids, status='active').values_list('user_id', flat=True))
    risk = [m for m in members if m.user_id in active_subscribers and m.joined_at <= now - timedelta(days=7)
        and not any(at >= now - timedelta(days=7) for at in logins[m.pk])]
    referrals = ReferralInvite.objects.filter(inviter_id__in=ids)
    seconds = sum(e.properties.get('seconds', 0) for e in events if e.kind == 'zelda_panel_heartbeat')
    values = {
        1: percentage(len(buyers), size), 2: str(len(buyers)),
        3: ', '.join(f'{sku}: {n}' for sku, n in sorted(ranked.items()) if n == max(ranked.values())) if ranked else 'No live purchases yet',
        4: ', '.join(f'{sku}: {n}' for sku, n in sorted(available.items()) if n == min(available.values())) if available else 'N/A (no products currently available)',
        5: f'{len(first_click)} unique users; {len(clicks)} clicks',
        6: percentage(len(converted), len(mature_clickers)),
        7: percentage(len(click_sessions & closes), len(click_sessions)),
        8: f'{seconds / len(opens):.1f} visible seconds per observed panel session' if opens else 'N/A (no observed panel sessions)',
        9: '; '.join(f'{role}: {percentage(n, size)}' for role, n in counts.items()) or 'No members yet',
        10: percentage(complete, size),
        11: f'{mean(completion_minutes):.1f} minutes ({len(completion_minutes)} observed users)' if completion_minutes else 'Gathering completion events',
        12: percentage(len(upload_users), len(supply_users)),
        14: f'{empty} current users; {sum(m.user_id is None for m in members)} deleted accounts',
        15: percentage(checked_founders, len(founders)),
        16: '; '.join(f'{source}: {n}' for source, n in sources_count.items()) or 'No members yet',
        29: '; '.join(f'{page}: {n}' for page, n in Counter(e.properties.get('page', 'other') for e in clicks).items()) or 'No observed clicks yet',
        34: percentage(len(interactions), size),
        36: f'{len(videos)} play sessions; {mean(min(1, v.max_watched_seconds / v.video_duration_seconds) for v in videos) * 100:.1f}% mean furthest position' if videos else 'No recorded video plays',
        39: f'{supply} active Founders/Sellers : {demand} active Investors/Buyers',
        40: '; '.join(retention), 42: '; '.join(power) or 'No observed actions yet',
        43: f'{len(risk)} users: ' + ', '.join(f'#{m.position}' for m in risk),
        47: f'{percentage(referrals.values("inviter_id").distinct().count(), size)} inviters; {referrals.count()} sent; {referrals.filter(status="ACCEPTED").count()} accepted',
        20: abandonment(ids, cohort, now),
        21: first_payment(members, cohort),
    }
    groups, ordinal = [], 0
    for title, rows in GROUPS:
        cards = []
        for label, definition in rows:
            ordinal += 1
            cards.append({'id': ordinal, 'label': label, 'definition': definition,
                'value': values.get(ordinal, 'Needs tracking'),
                'status': 'Measured' if ordinal in values else 'Needs tracking'})
        groups.append({'title': title, 'cards': cards})
    roster = [{'position': m.position, 'user': m.user, 'role': roles.get(m.user_id, 'No role yet'),
        'joined_at': m.joined_at, 'source': sources.get(m.user_id) or 'Unknown',
        'buyer': m.user_id in buyers, 'last_login': max(logins[m.pk], default=None)} for m in members]
    return {'cohort': cohort, 'groups': groups, 'roster': roster, 'size': size,
        'measured_count': len(values),
        'gross_revenue': '; '.join(f'USD {amount / 100:.2f}' if currency == 'USD' else f'{currency} {amount} minor units' for currency, amount in gross.items()) or 'No recorded product cash amounts',
        'unpriced_sales': sum('amount' not in o for o in purchases),
        'as_of': now}
