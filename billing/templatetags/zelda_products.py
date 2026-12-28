from django import template

from zelda_api import filed_authority
from zelda_api.jurisdiction import US_STATES
from zelda_api.registry_links import REGISTRY_LOOKUP_URLS
from billing.zelda_catalog import catalog, role_catalog, available_first, is_coming_soon, is_paused, launch_reports, REPORTS

register = template.Library()


@register.filter
def zelda_coming_soon(product_key):
    """{% if 'valuation'|zelda_coming_soon %} — one source of truth: zelda_catalog."""
    return is_coming_soon(product_key)


@register.filter
def zelda_paused(product_key):
    """{% if 'entity'|zelda_paused %}: on sale before, new purchases held back now (also Coming Soon)."""
    return is_paused(product_key)


@register.simple_tag
def zelda_launch_reports():
    """{% zelda_launch_reports as launch %}: launch copy built from what checkout actually allows."""
    return launch_reports()


@register.simple_tag
def zelda_products():
    return catalog()


@register.simple_tag
def zelda_individual_reports():
    return [{'key': key, 'name': value[0]} for key, value in REPORTS.items()]


@register.simple_tag
def valuation_range_disclosure():
    from zelda_api.disclaimers import valuation_range_copy
    return valuation_range_copy()


@register.simple_tag(takes_context=True)
def zelda_role_products(context):
    # Purchasable products first, so the first product tab is one users can buy.
    return available_first(role_catalog(context.get('user')))


@register.filter
def zelda_upcoming_products(products):
    return [product for product in products if product['coming_soon']]


@register.simple_tag(takes_context=True)
def zelda_release_opt_ins(context):
    """Product keys the signed-in user already asked to hear about."""
    user = context.get('user')
    if not user or not getattr(user, 'is_authenticated', False):
        return set()
    return set(user.zelda_release_opt_ins.values_list('product', flat=True))


@register.simple_tag(takes_context=True)
def truth_delta_credit_balance(context):
    user = context.get('user')
    if not user or not getattr(user, 'is_authenticated', False):
        return 0
    from billing.models import TruthDeltaCreditWallet
    return TruthDeltaCreditWallet.objects.filter(user=user).values_list('balance', flat=True).first() or 0


@register.simple_tag
def entity_registration_jurisdictions():
    options = []
    measured = filed_authority.jurisdictions()
    for code, label in sorted(US_STATES.items(), key=lambda state: state[1]):
        if code not in measured:
            coverage = 'unavailable'
        elif filed_authority.classification_for(code) != filed_authority.STATE_REGISTRY:
            coverage = 'unavailable'
        else:
            coverage = filed_authority.coverage_for(code)
        options.append((code, label, coverage, REGISTRY_LOOKUP_URLS.get(code, "")))
    return options
