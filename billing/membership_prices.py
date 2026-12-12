"""
Membership checkout charges what the configured Stripe price says, so check it.

Each paid membership plan reaches Stripe through one setting
(STRIPE_<ROLE>_PRICE_ID). Nothing tied that id to the amount the pages quote:
on 2026-12-12 production pointed at price ids that did not exist in the live
Stripe account at all (three existed only in test mode), while the pages quoted
$99/$250. A customer would have hit "Couldn't start checkout" -- or, with a
stale but valid id, paid an amount the page never showed.

verify_membership_price() is the one check, used by checkout (refuse on any
mismatch) and by `manage.py check_membership_prices` (read-only rollout check).
A price matches only if it is active, recurring, monthly (interval_count 1),
licensed per-unit, USD, and exactly the plan's amount in cents.
"""
from django.conf import settings

from .disclosures import plan_price_usd

# The four individual paid plans and the setting that names each Stripe price.
# Firm is not here: it is closed to new subscriptions (billing.pricing).
PLAN_PRICE_SETTINGS = {
    'FOUNDER_PREMIUM': 'STRIPE_FOUNDER_PRICE_ID',
    'SELLER_PREMIUM': 'STRIPE_SELLER_PRICE_ID',
    'INVESTOR_PREMIUM': 'STRIPE_INVESTOR_PRICE_ID',
    'BUYER_PREMIUM': 'STRIPE_BUYER_PRICE_ID',
}


class MembershipPriceMismatch(Exception):
    """The configured Stripe price is missing or is not the advertised plan price."""


def _plain(value):
    import stripe
    return value.to_dict() if isinstance(value, stripe.StripeObject) else dict(value or {})


def price_problems(plan, price):
    """Every way `price` (a Stripe Price as a dict) differs from `plan`; empty when it matches."""
    expected = plan_price_usd(plan) * 100
    recurring = price.get('recurring') or {}
    checks = [
        (price.get('active') is True, 'price is not active'),
        (price.get('type') == 'recurring', f"type is {price.get('type')!r}, not 'recurring'"),
        (price.get('currency') == 'usd', f"currency is {price.get('currency')!r}, not 'usd'"),
        (recurring.get('interval') == 'month', f"interval is {recurring.get('interval')!r}, not 'month'"),
        (recurring.get('interval_count') == 1, f"interval_count is {recurring.get('interval_count')!r}, not 1"),
        (recurring.get('usage_type', 'licensed') == 'licensed', f"usage_type is {recurring.get('usage_type')!r}"),
        (price.get('billing_scheme', 'per_unit') == 'per_unit', f"billing_scheme is {price.get('billing_scheme')!r}"),
        (price.get('unit_amount') == expected, f"unit_amount is {price.get('unit_amount')!r}, not {expected}"),
    ]
    return [message for ok, message in checks if not ok]


def verify_membership_price(plan, price_id=None):
    """
    Return the price id for `plan` after confirming it in Stripe, or raise
    MembershipPriceMismatch with the reason. `price_id` defaults to the setting.
    """
    import stripe
    if plan not in PLAN_PRICE_SETTINGS:
        raise MembershipPriceMismatch(f'{plan} is not an individual paid plan')
    price_id = (price_id if price_id is not None else getattr(settings, PLAN_PRICE_SETTINGS[plan], '')).strip()
    if not price_id:
        raise MembershipPriceMismatch(f'{PLAN_PRICE_SETTINGS[plan]} is not set')
    try:
        price = _plain(stripe.Price.retrieve(price_id))
    except stripe.error.InvalidRequestError as exc:
        raise MembershipPriceMismatch(f'{PLAN_PRICE_SETTINGS[plan]}={price_id} does not resolve: {exc.user_message or exc}') from exc
    problems = price_problems(plan, price)
    if problems:
        raise MembershipPriceMismatch(f'{PLAN_PRICE_SETTINGS[plan]}={price_id}: ' + '; '.join(problems))
    return price_id
