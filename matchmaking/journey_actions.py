# matchmaking/journey_actions.py
"""
Per-checklist-item copy for the "Next best improvement" card the Zelda
widget shows (see zelda_api/views.py::JourneyStatusAPIView). Every
statement here is true regardless of how matching or ranking changes
later — e.g. "uploading a deck lets Zelda generate a brief" is something
the app actually does (zelda_api/pipeline_views.py), not an invented
number like "improves match quality by 12%" that nothing computes.

Keyed by the exact checklist label text from matchmaking/utils.py's
compute_*_journey_stage functions — a handful of labels (e.g. "Verify
your business email") are shared verbatim across roles, so one entry
covers all of them; the founder- and seller-specific "generate a Zelda
brief from your deck/CIM" entries deliberately differ since the two
document types feed different Zelda reports.
"""

from django.urls import reverse


ACTION_INFO = {
    'Choose your marketplace role': {
        'why_it_matters': 'Choose what you want to do on Interlink so we can guide you to your dashboard.',
        'action_label': 'Choose a role',
    },
    # Founder
    'Create your founder profile': {
        'why_it_matters': "I need your profile before I can start matching you with investors.",
        'estimated_minutes': 5,
        'action_label': 'Create Profile',
    },
    'Upload a pitch deck or a 1–3 min pitch video': {
        'why_it_matters': "Upload a pitch deck and I can generate a full Zelda Intelligence Brief for investors — deeper diligence than a profile alone.",
        'estimated_minutes': 2,
        'action_label': 'Upload Pitch Deck',
    },
    'Post a 30-second elevator pitch to Explore': {
        'why_it_matters': "A 30-second clip puts you on Explore, the one page anyone can browse without an account — it's how someone who isn't looking for you yet finds you.",
        'estimated_minutes': 3,
        'action_label': 'Upload a 30-second pitch',
    },
    'Publish a blog post to boost visibility': {
        'why_it_matters': "A blog post gives investors more context on your thinking and helps you show up in search.",
        'estimated_minutes': 10,
        'action_label': 'Write a Post',
    },
    "Post a job to show you're growing": {
        'why_it_matters': "An open job posting is a concrete signal to investors that you're scaling.",
        'estimated_minutes': 5,
        'action_label': 'Post a Job',
    },
    'Connect with other businesses': {
        'why_it_matters': "Following other founders and investors helps me learn who you want to be matched with.",
        'estimated_minutes': 1,
        'action_label': 'Browse the Bulletin',
    },
    'Upload your business plan to Zelda for a competitiveness match': {
        'why_it_matters': "I'll cross-check your plan against real filings and market data before founders and investors see it.",
        'estimated_minutes': 3,
        'action_label': 'Upload to Zelda',
    },
    'Verify your business email': {
        'why_it_matters': "Verified profiles build more trust with the people reviewing your opportunity.",
        'estimated_minutes': 2,
        'action_label': 'Verify Email',
    },

    # Investor
    'Create your investor profile': {
        'why_it_matters': "I need your mandate before I can start surfacing founders.",
        'estimated_minutes': 5,
        'action_label': 'Create Mandate',
    },
    'Complete every mandate field': {
        'why_it_matters': "A complete mandate gives me the detail I need to match you accurately.",
        'estimated_minutes': 3,
        'action_label': 'Complete Mandate',
    },
    'Upload your portfolio for a similarity match': {
        'why_it_matters': "I can surface founders whose profile resembles companies already in your portfolio.",
        'estimated_minutes': 3,
        'action_label': 'Upload Portfolio',
    },

    # Seller
    'Create your business listing': {
        'why_it_matters': "I need your listing before I can start matching you with buyers.",
        'estimated_minutes': 5,
        'action_label': 'Create Listing',
    },
    'Upload a CIM document': {
        'why_it_matters': "Upload a CIM and I can generate a full Zelda Intelligence Brief for buyers — deeper diligence than a listing alone.",
        'estimated_minutes': 3,
        'action_label': 'Upload CIM',
    },
    'Get a Zelda valuation to price your asking price with confidence': {
        'why_it_matters': "I can generate an AI-backed valuation estimate from your financials.",
        'estimated_minutes': 3,
        'action_label': 'Get a Valuation',
    },

    # Buyer
    'Create your buyer profile': {
        'why_it_matters': "I need your acquisition mandate before I can start surfacing listings.",
        'estimated_minutes': 5,
        'action_label': 'Create Mandate',
    },
}


# Where each checklist item sends the user. Lived as four local dicts inside
# zelda_api/views.py::JourneyStatusAPIView, which meant nothing could check
# them against the labels they key off. PR #23 renamed a label and both this
# and ACTION_INFO silently stopped matching -- ACTION_INFO.get() returns None
# and the caller just skips the card, so a yellow founder lost their "Next
# best improvement" with no error anywhere. Importable now, and covered by
# JourneyLabelMappingTests.
#
# Per-role rather than one merged dict because the same label can point
# somewhere different: "Connect with other businesses" goes to the founder
# bulletin for founders and the acquisition bulletin for sellers.
URL_BY_LABEL = {
    'investor': {
        'Create your investor profile': 'usersettings:edit_investor_profile',
        'Complete every mandate field': 'usersettings:edit_investor_profile',
        'Upload your portfolio for a similarity match': 'usersettings:edit_investor_profile',
        'Verify your business email': 'accounts:business_verification',
    },
    'seller': {
        'Create your business listing': 'usersettings:edit_seller_profile',
        'Upload a CIM document': 'usersettings:edit_seller_profile',
        'Post a 30-second elevator pitch to Explore': 'matchmaking:manage_elevator_pitch',
        'Get a Zelda valuation to price your asking price with confidence': 'zelda_api:valuation_request',
        'Connect with other businesses': 'matchmaking:acquisition_bulletin_board',
        'Verify your business email': 'accounts:business_verification',
    },
    'buyer': {
        'Create your buyer profile': 'usersettings:edit_buyer_profile',
        'Complete every mandate field': 'usersettings:edit_buyer_profile',
        'Verify your business email': 'accounts:business_verification',
    },
    'founder': {
        'Create your founder profile': 'usersettings:edit_founder_profile',
        'Upload a pitch deck or a 1–3 min pitch video': 'usersettings:edit_founder_profile',
        'Post a 30-second elevator pitch to Explore': 'matchmaking:manage_elevator_pitch',
        'Publish a blog post to boost visibility': 'blog:blog_view',
        "Post a job to show you're growing": 'jobs:create',
        'Connect with other businesses': 'matchmaking:bulletin_board',
        'Upload your business plan to Zelda for a competitiveness match': 'zelda_api:valuation_request',
        'Verify your business email': 'accounts:business_verification',
    },
}

# Thresholds on the checklist's done/total ratio — a word, not a number,
# is what the UI shows (see JourneyStatusAPIView and the "My Progress"
# tab); the ratio itself only ever drives the strength bar's width.
_STRENGTH_LABELS = (
    (1.0, 'Strong'),
    (0.6, 'Good'),
    (0.01, 'Building'),
)


def compute_profile_strength(checklist):
    """
    {'ratio': 0-1 float, 'label': str} from a journey-stage checklist —
    never shown to the user as a raw percentage, only as a labeled bar.

    The denominator is the CURRENT checklist, so adding an action to a
    stage lowers every existing user's ratio there. That is deliberate:
    this measures how far through the journey you are, not an absolute
    profile quality, and the journey got a step longer.

    Adding the elevator pitch to yellow moved a profile-only founder from
    1/2 to 1/3. Both are "Building", so the label does not regress, and
    the new step is the cheapest one on the list -- publishing it lands
    2/3, which is "Good". Before, a yellow founder had no way to move the
    bar at all short of producing a deck, which promoted them out of the
    stage entirely. So the shorter bar comes with the first genuine
    intermediate progress step the stage has ever had.
    """
    total = len(checklist)
    if total == 0:
        return {'ratio': 0.0, 'label': 'Just Started'}

    done = sum(1 for item in checklist if item['done'])
    ratio = done / total

    for threshold, label in _STRENGTH_LABELS:
        if ratio >= threshold:
            return {'ratio': ratio, 'label': label}
    return {'ratio': ratio, 'label': 'Just Started'}


def journey_progress(user, pending_role=None, *, include_match_counts=False):
    from matchmaking.utils import (
        compute_buyer_journey_stage,
        compute_founder_journey_stage,
        compute_investor_journey_stage,
        compute_seller_journey_stage,
    )
    from zelda_api.next_actions import momentum_next_action

    role_stages = {
        'founder': compute_founder_journey_stage,
        'investor': compute_investor_journey_stage,
        'seller': compute_seller_journey_stage,
        'buyer': compute_buyer_journey_stage,
    }
    for role in role_stages:
        profile = getattr(user, f'match_{role}_profile', None)
        if profile is not None:
            break
    else:
        role = pending_role if pending_role in role_stages else None
        profile = None

    if profile is not None and profile.archived_at is not None:
        label = f'Your {role} profile is archived.'
        stage = {'stage_color': 'yellow', 'headline': label, 'checklist': [], 'archived': True}
        action = {
            'label': label,
            'why_it_matters': 'Reactivate it to take part in discovery and matching again.',
            'action_label': 'Reactivate profile',
            'action_url': reverse('usersettings:home') + '#archive-delete',
        }
        mode = 'setup'
    elif role is None:
        label = 'Choose your marketplace role'
        stage = {'stage_color': 'red', 'headline': label, 'checklist': [{'label': label, 'done': False}]}
        action = {'label': label, 'action_url': reverse('accounts:choose_role'), **ACTION_INFO[label]}
        mode = 'setup'
    else:
        if role in ('investor', 'buyer'):
            stage = role_stages[role](user, include_match_counts=include_match_counts)
        else:
            stage = role_stages[role](user)

        label = next((item['label'] for item in stage['checklist'] if not item['done']), None)
        if label in ACTION_INFO and label in URL_BY_LABEL[role]:
            action = {'label': label, 'action_url': reverse(URL_BY_LABEL[role][label]), **ACTION_INFO[label]}
            mode = 'setup'
        else:
            action = momentum_next_action(user)
            mode = 'momentum'

    return {
        **stage,
        'next_best_action': action,
        'next_action_url': action['action_url'] if action else None,
        'journey_mode': mode,
        'profile_strength': compute_profile_strength(stage['checklist']),
    }
