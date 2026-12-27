import hashlib
import requests
import re
from django.core.cache import cache

HARD_FILTER_CACHE_TTL = 60 * 60 * 24 * 7  # 7 days — these fields change rarely


def _business_email_verified(user):
    # Local import avoids models -> utils import cycles during Django startup.
    from .models import business_email_verified
    return business_email_verified(user)

def _is_adjacent_stage(stage1, stage2):
    """Helper to determine if two stages are close enough to be relevant."""
    adjacents = {
        'pre-seed': ['seed'],
        'seed': ['pre-seed', 'series a'],
        'series a': ['seed', 'series b'],
        'series b': ['series a', 'series c']
    }
    return stage2 in adjacents.get(stage1, [])


# 'Series A' / 'series-A' / 'Series_A' are the same stage typed three ways,
# and both sides of the comparison are free text, so the raw .lower() the
# hard filter used to do excluded pairs that plainly agree. Folded to the
# spelling _is_adjacent_stage's table already uses.
_STAGE_ALIASES = {'pre seed': 'pre-seed', 'preseed': 'pre-seed'}


def _normalize_stage(value):
    """
    Canonical form of a free-text stage label, for comparison only. Never
    persisted — this exists so a hyphen can't cost a founder an entire
    investor's deal flow.
    """
    if not value:
        return ''
    collapsed = re.sub(r'[\s_\-]+', ' ', value.strip().lower())
    return _STAGE_ALIASES.get(collapsed, collapsed)

def passes_hard_filters(application, investor):
    """
    Hard-constraint gate — the actual fix for the "high semantic score on a
    legally/logistically nonviable deal" false-positive problem. Unlike the
    Match Score contract, which lets a poor fit through at a low band so an
    investor can still see and judge it, a failure here excludes the
    founder from that investor's results entirely — never scored, never
    shown, no reason surfaced. That is why so little qualifies.

    Every check fails OPEN when the investor hasn't declared that
    constraint, so this can only ever narrow an investor's own existing
    results — it never retroactively hides matches for investors who never
    set these fields.

    Result is cached: the key is built directly from every field this
    function reads, so a changed profile automatically produces a
    different (uncached) key — there's no separate invalidation logic to
    write or get wrong. ticket_size_max is deliberately absent below
    because the computation no longer reads it; see _compute_hard_filters.
    """
    # A founder-controlled field this investor may not see must not decide
    # whether they can discover the founder. Exclusion here is a per-record
    # signal -- the founder simply does not appear -- and the investor sets
    # the threshold it is compared against, so letting a hidden raise amount
    # participate would let them move ticket_size_min and bisect it by
    # watching the founder come and go. So a hidden value is treated exactly
    # like an undeclared one: the check is skipped, the founder is shown.
    raise_visible, stage_visible = _hard_filter_visibility(application, investor)
    from .currencies import profile_currency

    # The key carries each field only when it is visible, and carries the
    # visibility decision itself -- so a result cached while the raise was
    # visible is not served after the founder hides it. v3: every v2 entry was
    # keyed on the raw amount whether or not the investor could see it.
    key_material = (
        f"v4:{investor.id}:{investor.ticket_size_min}:{investor.investment_stage}:{application.id}:"
        f"{profile_currency(investor)}:{profile_currency(application) if raise_visible else 'hidden'}:"
        f"{application.raising_amount if raise_visible else 'hidden'}:"
        f"{application.stage if stage_visible else 'hidden'}"
    )
    cache_key = f"hard_filter:{hashlib.sha256(key_material.encode('utf-8')).hexdigest()}"
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    result = _compute_hard_filters(
        application, investor, raise_visible=raise_visible, stage_visible=stage_visible
    )
    cache.set(cache_key, result, HARD_FILTER_CACHE_TTL)
    return result


def _hard_filter_visibility(application, investor):
    """
    Whether this investor may see the raise amount and stage.

    Uses a precomputed `visible_fields` when the caller has one -- the bulletin
    board resolves a whole list in one query via attach_visible_fields -- and
    falls back to the per-object authority otherwise, so a single call stays
    correct without making the board an N+1.
    """
    visible = getattr(application, 'visible_fields', None)
    if visible is not None:
        return 'raising_amount' in visible, 'stage' in visible
    from matchmaking.models import can_view_profile_field
    viewer = getattr(investor, 'user', None)
    return (
        can_view_profile_field(viewer, application, 'raising_amount'),
        can_view_profile_field(viewer, application, 'stage'),
    )


def _compute_hard_filters(application, investor, raise_visible=True, stage_visible=True):
    """
    Only genuinely nonviable pairings are excluded here. Anything that is
    merely a poor fit belongs in ranking, where the investor can still see
    it and judge for themselves.

    On cheque size: ticket_size_min/max describe the cheque this investor
    writes into a round; raising_amount is the size of the whole round.
    They are different quantities, and comparing them directly excluded
    every well-capitalised founder from every realistically-sized cheque
    writer — a $250k–$1.5M investor is an ordinary participant in a $4M
    seed round, not a mismatch for it. The one combination that cannot
    work is an investor whose SMALLEST cheque exceeds the entire round,
    since there is no way to deploy it; that is all we exclude on. A
    cheque smaller than the round is just syndication.

    On an undeclared raise: raising_amount is a non-null DecimalField
    defaulting to 0, so 0 overwhelmingly means "hasn't said yet" rather
    than "raising nothing" — and the founders who haven't said yet are
    exactly the new ones a cold marketplace can least afford to hide.
    Skipped rather than failed, on the same principle the Match Score
    contract applies throughout: absent data must not read as a strike
    against the founder, and must never become evidence either way.
    """
    # A raise hidden from this investor is skipped exactly like an undeclared
    # one, for the reason above: absent data never counts against the founder,
    # and a hidden value must not become evidence either.
    raising_amount = application.raising_amount if raise_visible else None
    from .currencies import currencies_match
    if investor.ticket_size_min is not None and raising_amount and currencies_match(application, investor):
        if investor.ticket_size_min > raising_amount:
            return False

    # Adjacency is checked in both directions: the table is one-way (it
    # lists 'series c' as a neighbour of 'series b' but has no 'series c'
    # key of its own), and a one-way read of it silently excluded the
    # later-stage half of every such pair.
    if investor.investment_stage and stage_visible:
        app_stage = _normalize_stage(application.stage)
        inv_stage = _normalize_stage(investor.investment_stage)
        if app_stage != inv_stage \
                and not _is_adjacent_stage(app_stage, inv_stage) \
                and not _is_adjacent_stage(inv_stage, app_stage):
            return False

    return True

def get_uncontacted_high_matches(investor_profile):
    """
    Counts founders in the Strong band this investor has not yet contacted.

    This number is rendered to the user as "You have N strong matches you
    haven't reached out to yet", so it has to mean something. It used to
    count `blended >= 80`, a cutoff this consumer chose for itself, on a
    scale where an absent embedding contributed a fabricated 50. Now it
    asks the contract: Strong requires two independent signals and at
    least one both parties declared, so the count is of pairings that
    actually clear that bar.

    No threshold argument any more, deliberately. A consumer that can
    pick its own cutoff is a consumer that can disagree with every other
    consumer about what a strong match is.
    """
    from matchmaking.match_components import evaluate_venture_match
    from matchmaking.match_score import Band
    from matchmaking.models import Application, Connection

    requested_ids = set(
        Connection.objects.filter(investor=investor_profile).values_list('founder_id', flat=True)
    )

    founders = Application.objects.discoverable().exclude(review_status='DENIED').exclude(id__in=requested_ids)

    return sum(
        1 for founder in founders
        if evaluate_venture_match(founder, investor_profile).band == Band.STRONG
    )


def has_published_elevator_pitch(profile, role):
    """
    Does this founder/seller have a live clip on Explore?

    Deliberately reads ProfileVideo rather than Application.pitch_video.
    They are different things and the model docstring already says so:
    an Elevator Pitch is the <=30s clip powering the anonymous Explore
    feed, while pitch_video is the 1-3 minute video on the profile and in
    the authenticated Pitch Videos section.

    The onboarding checklist used to treat them as one item -- "Upload a
    pitch deck or pitch video", satisfied by pitch_video. A founder could
    tick it, believe they were discoverable on Explore, and Explore would
    stay empty, because nothing in the funnel ever asked for the thing
    Explore actually reads. On the audit fixture that showed up as zero
    ProfileVideo rows of any kind: not a filtering bug, no supply.
    """
    from matchmaking.models import ProfileVideo

    if profile is None:
        return False
    return ProfileVideo.objects.filter(
        **{role: profile},
        kind=ProfileVideo.KIND_ELEVATOR_PITCH,
        status=ProfileVideo.STATUS_PUBLISHED,
    ).exists()


def compute_founder_journey_stage(user):
    """
    Computes the founder's onboarding/engagement stage for the guided Zelda
    icon: red (no profile) -> yellow (profile, no pitch asset) -> green
    (has a pitch asset, then rotates ongoing engagement nudges).
    """
    application = getattr(user, 'match_founder_profile', None)

    if not application:
        return {
            'stage_color': 'red',
            'headline': "Let's build your founder profile — investors can't find you yet.",
            'checklist': [
                {'label': 'Create your founder profile', 'done': False},
            ],
        }

    has_pitch_asset = bool(application.pitch_deck) or bool(application.pitch_video)

    if not has_pitch_asset:
        return {
            'stage_color': 'yellow',
            'headline': 'Make your profile stand out — post a 30-second elevator pitch, then a deck or longer video.',
            'checklist': [
                {'label': 'Create your founder profile', 'done': True},
                # Ahead of the deck deliberately. The elevator pitch is the
                # light, public artifact that puts a founder on Explore --
                # the one page a stranger can browse without an account --
                # while a deck or 1-3 min video is a substantive fundraising
                # asset. Asking for the heavy one first reversed the funnel:
                # a founder had to produce the deck before they were ever
                # invited to be discoverable at all, which is why Explore
                # had zero videos from any of the seeded founders.
                #
                # This changes what the founder is SHOWN, not when they move
                # to green. The stage still turns on has_pitch_asset above;
                # ProfileVideo deliberately stays out of that condition, so
                # yellow and green keep meaning exactly what they meant.
                {'label': 'Post a 30-second elevator pitch to Explore',
                 'done': has_published_elevator_pitch(application, 'founder')},
                {'label': 'Upload a pitch deck or a 1–3 min pitch video', 'done': False},
            ],
        }

    from matchmaking.models import Follow

    has_blog = user.articles.exists()
    has_job = user.job_listings.exists()
    has_follow = Follow.objects.filter(follower=user).exists()
    has_zelda_doc = user.zelda_documents.exists()

    return {
        'stage_color': 'green',
        'headline': "Your profile is complete — an investor will reach out if your business matches their focus.",
        'checklist': [
            {'label': 'Create your founder profile', 'done': True},
            {'label': 'Upload a pitch deck or a 1–3 min pitch video', 'done': True},
            {'label': 'Post a 30-second elevator pitch to Explore',
             'done': has_published_elevator_pitch(application, 'founder')},
            {'label': 'Publish a blog post to boost visibility', 'done': has_blog},
            {'label': 'Post a job to show you\'re growing', 'done': has_job},
            {'label': 'Connect with other businesses', 'done': has_follow},
            {'label': 'Upload your business plan to Zelda for a competitiveness match', 'done': has_zelda_doc},
            {'label': 'Verify your business email', 'done': _business_email_verified(user)},
        ],
    }


def compute_investor_journey_stage(user, *, include_match_counts=True):
    """
    Computes the investor's onboarding/engagement stage for the guided Zelda
    icon: red (no profile) -> yellow (incomplete mandate) -> green (complete,
    then surfaces uncontacted high-confidence matches as an ongoing nudge).
    """
    investor_profile = getattr(user, 'match_investor_profile', None)

    if not investor_profile:
        return {
            'stage_color': 'red',
            'headline': "Let's build your investor mandate — set your focus so Zelda can start matching founders.",
            'checklist': [
                {'label': 'Create your investor profile', 'done': False},
            ],
        }

    if investor_profile.completion_percentage < 100:
        return {
            'stage_color': 'yellow',
            'headline': 'Finish your investment mandate so Zelda can match you accurately.',
            'checklist': [
                {'label': 'Create your investor profile', 'done': True},
                {'label': 'Complete every mandate field', 'done': False},
            ],
        }

    has_portfolio = bool(investor_profile.portfolio_raw_text)
    uncontacted_count = get_uncontacted_high_matches(investor_profile) if include_match_counts else 0

    if uncontacted_count > 0:
        headline = f"You have {uncontacted_count} strong match{'es' if uncontacted_count != 1 else ''} you haven't reached out to yet."
    else:
        headline = "Your mandate is set — Zelda will notify you as new high-confidence matches appear."

    return {
        'stage_color': 'green',
        'headline': headline,
        'checklist': [
            {'label': 'Create your investor profile', 'done': True},
            {'label': 'Complete every mandate field', 'done': True},
            {'label': 'Upload your portfolio for a similarity match', 'done': has_portfolio},
            {'label': 'Verify your business email', 'done': _business_email_verified(user)},
        ],
        'uncontacted_high_matches': uncontacted_count,
    }


def get_uncontacted_high_deal_matches(buyer_profile):
    """
    Business Marketplace twin of get_uncontacted_high_matches: sellers in
    the Strong band this buyer has not yet contacted. Same reasoning, and
    deliberately the same absence of a threshold argument - one contract,
    one definition of Strong, on both sides of the marketplace.
    """
    from matchmaking.match_components import evaluate_deal_match
    from matchmaking.match_score import Band
    from matchmaking.models import SellerApplication, AcquisitionConnection

    requested_ids = set(
        AcquisitionConnection.objects.filter(buyer=buyer_profile).values_list('seller_id', flat=True)
    )

    sellers = SellerApplication.objects.discoverable().exclude(review_status='DENIED').exclude(id__in=requested_ids)

    return sum(
        1 for seller in sellers
        if evaluate_deal_match(seller, buyer_profile).band == Band.STRONG
    )


def compute_seller_journey_stage(user):
    """
    Computes the seller's onboarding/engagement stage for the guided Zelda
    icon: red (no listing) -> yellow (listing, no CIM) -> green (has a CIM,
    then rotates ongoing engagement nudges). Mirrors compute_founder_journey_stage.
    """
    seller_profile = getattr(user, 'match_seller_profile', None)

    if not seller_profile:
        return {
            'stage_color': 'red',
            'headline': "Let's list your business — acquirers can't find it yet.",
            'checklist': [
                {'label': 'Create your business listing', 'done': False},
            ],
        }

    has_cim = bool(seller_profile.cim_document)

    if not has_cim:
        return {
            'stage_color': 'yellow',
            'headline': 'Make your listing stand out — post a 30-second elevator pitch, then upload a CIM.',
            'checklist': [
                {'label': 'Create your business listing', 'done': True},
                # Even more clearly first on this side than for founders: a
                # CIM is a confidential, late-stage document prepared for a
                # specific acquirer, while the elevator pitch is public and
                # takes minutes.
                {'label': 'Post a 30-second elevator pitch to Explore',
                 'done': has_published_elevator_pitch(seller_profile, 'seller')},
                {'label': 'Upload a CIM document', 'done': False},
            ],
        }

    from matchmaking.models import Follow

    has_follow = Follow.objects.filter(follower=user).exists()
    has_zelda_doc = user.zelda_documents.exists()

    return {
        'stage_color': 'green',
        'headline': "Your listing is complete — an acquirer will reach out if your business matches their mandate.",
        'checklist': [
            {'label': 'Create your business listing', 'done': True},
            {'label': 'Upload a CIM document', 'done': True},
            {'label': 'Post a 30-second elevator pitch to Explore',
             'done': has_published_elevator_pitch(seller_profile, 'seller')},
            {'label': 'Get a Zelda valuation to price your asking price with confidence', 'done': has_zelda_doc},
            {'label': 'Connect with other businesses', 'done': has_follow},
            {'label': 'Verify your business email', 'done': _business_email_verified(user)},
        ],
    }


def compute_buyer_journey_stage(user, *, include_match_counts=True):
    """
    Computes the buyer's onboarding/engagement stage for the guided Zelda
    icon: red (no profile) -> yellow (incomplete mandate) -> green (complete,
    then surfaces uncontacted high-confidence matches). Mirrors
    compute_investor_journey_stage.
    """
    buyer_profile = getattr(user, 'match_buyer_profile', None)

    if not buyer_profile:
        return {
            'stage_color': 'red',
            'headline': "Let's build your acquisition mandate — set your thesis so Zelda can start matching businesses.",
            'checklist': [
                {'label': 'Create your buyer profile', 'done': False},
            ],
        }

    if buyer_profile.completion_percentage < 100:
        return {
            'stage_color': 'yellow',
            'headline': 'Finish your acquisition mandate so Zelda can match you accurately.',
            'checklist': [
                {'label': 'Create your buyer profile', 'done': True},
                {'label': 'Complete every mandate field', 'done': False},
            ],
        }

    uncontacted_count = get_uncontacted_high_deal_matches(buyer_profile) if include_match_counts else 0

    if uncontacted_count > 0:
        headline = f"You have {uncontacted_count} strong match{'es' if uncontacted_count != 1 else ''} you haven't reached out to yet."
    else:
        headline = "Your mandate is set — Zelda will notify you as new high-confidence matches appear."

    return {
        'stage_color': 'green',
        'headline': headline,
        'checklist': [
            {'label': 'Create your buyer profile', 'done': True},
            {'label': 'Complete every mandate field', 'done': True},
            {'label': 'Verify your business email', 'done': _business_email_verified(user)},
        ],
        'uncontacted_high_matches': uncontacted_count,
    }


def clean_financial_input(raw_value):
    if not raw_value:
        return 0
    
    # Cast to string to handle potential Decimal objects or existing clean integers
    raw_str = str(raw_value)
    
    # Handle ranges
    if '-' in raw_str:
        raw_str = raw_str.split('-')[0]
        
    # Remove everything except digits
    clean_str = re.sub(r'[^\d]', '', raw_str)
    
    try:
        return int(clean_str)
    except ValueError:
        return 0
