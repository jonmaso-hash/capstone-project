"""Read-only membership presentation. Existing feature/quota gates remain authoritative."""
from django.urls import reverse

from zelda_api import quotas


ROLE_RELATIONS = (
    ('founder', 'match_founder_profile'), ('investor', 'match_investor_profile'),
    ('seller', 'match_seller_profile'), ('buyer', 'match_buyer_profile'),
)


def user_role(user):
    for role, relation in ROLE_RELATIONS:
        profile = getattr(user, relation, None)
        if profile is not None:
            return role, profile
    return '', None


def public_benefits():
    """Plan descriptions use limits from the code enforcing them, not price copy."""
    from matchmaking.models import HIGHLIGHT_DURATION, HIGHLIGHT_COOLDOWN
    from matchmaking.views import FREE_CRM_LEAD_LIMIT
    ai = f'{quotas.PREMIUM_CREDITS} AI analyses per rolling {quotas.CREDIT_WINDOW_DAYS} days, subject to a rolling {quotas.WEEKLY_WINDOW_DAYS}-day allowance'
    highlight = f'{int(HIGHLIGHT_DURATION.total_seconds() / 3600)}-hour Highlight, available every {HIGHLIGHT_COOLDOWN.days} days'
    from .zelda_catalog import is_coming_soon
    # Launch copy follows the catalog's Coming Soon list, so it cannot drift
    # from what checkout actually allows.
    unlock_paused = is_coming_soon('valuation')
    reports_paused = is_coming_soon('intelligence_memo')
    valuation = (f'{quotas.VALUATION_INVESTOR_BUYER_MONTHLY_LIMIT} full valuation requests per rolling {quotas.CREDIT_WINDOW_DAYS} days'
                 + ('; unlocking previews beyond the allowance is coming soon with Zelda 2.0' if unlock_paused
                    else '; optional paid preview unlock after the allowance'))
    free_valuation = ('Free valuation previews; full reports arrive with Zelda 2.0' if unlock_paused
                      else 'Free valuation previews; full access requires a separate unlock')
    seller_reports = ('No included full-valuation allowance; Entity Integrity Report coming soon, other Zelda reports arrive with Zelda 2.0'
                      if reports_paused and is_coming_soon('entity') else
                      'No included full-valuation allowance; Entity Integrity Report available as a one-time purchase, other Zelda reports arrive with Zelda 2.0'
                      if reports_paused else 'No included full-valuation allowance; Zelda reports are separate purchases')
    founder_memo = ('Full own-company IC Memo view from existing analyzed evidence; new paid IC Memos arrive with Zelda 2.0'
                    if is_coming_soon('ic_memo') else
                    'Full own-company IC Memo view from existing analyzed evidence; new paid reports are separate')
    return {
        'free': [f'{quotas.FREE_CREDITS} AI analyses per rolling {quotas.CREDIT_WINDOW_DAYS} days, subject to a rolling {quotas.WEEKLY_WINDOW_DAYS}-day allowance',
                 free_valuation,
                 f'Free founders can add {FREE_CRM_LEAD_LIMIT} CRM leads per calendar month'],
        'founder': [ai, 'Founder Insights, featured placement and Premium Match Alerts', highlight,
                    'Unlimited new Fundraising CRM leads',
                    founder_memo,
                    'No included full-valuation allowance'],
        'seller': [ai, 'Buyer Interest Analytics, featured placement and Premium Match Alerts', highlight,
                   seller_reports],
        'investor': [ai, 'Uncapped introduction requests, deal-flow CSV export and Premium Match Alerts', valuation],
        'buyer': [ai, 'Uncapped introduction requests, acquisition CSV export and Premium Match Alerts', valuation],
        'firm': [ai, f'{quotas.VALUATION_FIRM_MONTHLY_LIMIT} full valuation requests per seat per rolling {quotas.CREDIT_WINDOW_DAYS} days',
                 f'Investor Premium tools with a higher rolling {quotas.WEEKLY_WINDOW_DAYS}-day AI allowance'],
    }


def valuation_access(user):
    """The same display data on Membership and the standalone intake form."""
    from .zelda_catalog import role_catalog
    role, profile = user_role(user)
    status = quotas.valuation_tier_status(user)
    catalog_valuation = next((item for item in role_catalog(user) if item['key'] == 'valuation'), None)
    return {
        **status, 'role': role, 'staff': user.is_staff,
        'window_days': quotas.CREDIT_WINDOW_DAYS,
        'can_upgrade': bool(role in ('investor', 'buyer') and not status['is_plan_premium'] and not user.is_staff),
        'catalog_valuation': catalog_valuation,
    }


def current_membership(user):
    from matchmaking.models import HIGHLIGHT_DURATION, HIGHLIGHT_COOLDOWN
    from .models import TruthDeltaCreditWallet
    role, profile = user_role(user)
    premium = bool(profile and profile.is_premium)
    firm = getattr(user, 'firm_membership', None)
    links = [dict(label='Your valuations', url=reverse('zelda_api:valuation_history')),
             dict(label='New valuation or preview', url=reverse('zelda_api:valuation_request'))]
    if role:
        links.insert(0, dict(label='Your dashboard', url=reverse(f'matchmaking:{role}_dashboard')))
    if role == 'founder':
        from matchmaking.data_room_quota import room_limit, MB
        from zelda_api.ic_memo import latest_analyzed_pitch_deck_and_memo
        links.append(dict(label='Fundraising CRM', url=reverse('matchmaking:fundraising_crm')))
        links.append(dict(label='Your Data Room', url=reverse('matchmaking:data_room', args=[user.username])))
        storage_mb = room_limit(profile) // MB  # Pure limit lookup; room_usage can write legacy metadata.
        doc, memo = latest_analyzed_pitch_deck_and_memo(user)
        if doc and memo:
            links.append(dict(label='Own-company IC Memo' if premium else 'Own-company IC Memo (Lite)',
                              url=reverse('zelda_api:ic_memo', args=[doc.pk])))
    else:
        storage_mb = None
    if role and premium:
        # Named after the benefit it delivers, so the plan list and the link agree.
        links.append(dict(label='Founder Insights' if role == 'founder' else 'Your analytics',
                          url=reverse('accounts:profile_analysis', args=[user.username])))
    if role in ('investor', 'buyer') and premium:
        route = 'export_search_csv' if role == 'investor' else 'export_acquisition_csv'
        links.append(dict(label='Export CSV', url=reverse('matchmaking:' + route)))
    highlight = None
    if role in ('founder', 'seller') and premium:
        highlight = {'active': profile.is_highlighted, 'available': profile.can_activate_highlight,
                     'ends_at': profile.last_highlight_at + HIGHLIGHT_DURATION if profile.is_highlighted else None,
                     'available_at': profile.last_highlight_at + HIGHLIGHT_COOLDOWN if profile.last_highlight_at else None}
    return {
        'role': role, 'is_premium': premium, 'firm': firm, 'links': links,
        'benefits': (public_benefits().get('firm' if firm else role, []) if premium else
                     public_benefits()['free'][:(3 if role == 'founder' else 2)]),
        'ai_remaining': None if user.is_staff else quotas.remaining_analyses(user),
        'ai_limit': quotas.credit_limit(user),
        'weekly_remaining': None if user.is_staff else quotas.remaining_weekly_analyses(user),
        'weekly_limit': quotas.weekly_credit_limit(user),
        'ai_window_days': quotas.CREDIT_WINDOW_DAYS, 'weekly_days': quotas.WEEKLY_WINDOW_DAYS,
        'staff': user.is_staff, 'valuation': valuation_access(user),
        'truth_delta_credits': (TruthDeltaCreditWallet.objects.filter(user=user).values_list('balance', flat=True).first() or 0)
                              if role in ('investor', 'buyer') else None,
        'highlight': highlight, 'storage_mb': storage_mb,
    }
