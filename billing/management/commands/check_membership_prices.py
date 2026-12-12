"""
Read-only rollout check for the four paid membership prices (and the launch promotion).

    python manage.py check_membership_prices
    python manage.py check_membership_prices --promo-code CODE

Calls only Stripe GET endpoints (Price, Product, PromotionCode, Coupon retrieve/list);
it creates and changes nothing. Exits 1 if any plan would be refused at checkout or
the promotion code would not give the advertised first-month discount.
"""
import stripe
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from billing.disclosures import plan_price_usd
from billing.membership_prices import PLAN_PRICE_SETTINGS, MembershipPriceMismatch, verify_membership_price
from billing.pricing import FIRST_MONTH_PROMO_PERCENT_OFF, promo_price_usd


def _plain(value):
    return value.to_dict() if isinstance(value, stripe.StripeObject) else dict(value or {})


class Command(BaseCommand):
    help = 'Read-only: confirm each STRIPE_*_PRICE_ID is the advertised active monthly USD price.'

    def add_arguments(self, parser):
        parser.add_argument('--promo-code', help='Customer-facing promotion code to check (read-only).')

    def handle(self, *args, **options):
        key = (settings.STRIPE_SECRET_KEY or '').strip()
        if not key:
            raise CommandError('STRIPE_SECRET_KEY is not set')
        stripe.api_key = key
        mode = 'LIVE' if key.startswith(('sk_live_', 'rk_live_')) else 'TEST' if key.startswith(('sk_test_', 'rk_test_')) else 'UNKNOWN'
        self.stdout.write(f'Stripe mode: {mode}')
        failures = 0
        product_ids = {}
        for plan, setting in PLAN_PRICE_SETTINGS.items():
            expected = plan_price_usd(plan)
            try:
                price_id = verify_membership_price(plan)
                price = _plain(stripe.Price.retrieve(price_id))
                product = _plain(stripe.Product.retrieve(price['product']))
                product_ids[plan] = product.get('id')
                active = 'active' if product.get('active') else 'INACTIVE PRODUCT'
                if not product.get('active'):
                    failures += 1
                self.stdout.write(f'{"PASS" if product.get("active") else "FAIL"} {plan:<17} {setting}={price_id} '
                                  f'${expected}.00 USD/month | product "{product.get("name")}" ({active})')
            except (MembershipPriceMismatch, stripe.error.StripeError) as exc:
                failures += 1
                self.stdout.write(f'FAIL {plan:<17} expected ${expected}.00 USD/month: {exc}')

        code = options.get('promo_code')
        if code:
            failures += self._check_promo(code, product_ids)
        elif FIRST_MONTH_PROMO_PERCENT_OFF:
            self.stdout.write(f'NOTE promotion not checked (pass --promo-code); pages advertise {FIRST_MONTH_PROMO_PERCENT_OFF}% off the first month')

        self.stdout.write(f'RESULT {"PASS" if not failures else "FAIL"} ({failures} problem{"s" if failures != 1 else ""})')
        if failures:
            raise SystemExit(1)

    def _check_promo(self, code, product_ids):
        matches = [_plain(p) for p in stripe.PromotionCode.list(code=code, limit=10).auto_paging_iter()]
        if len(matches) != 1:
            self.stdout.write(f'FAIL promo "{code}": {len(matches)} promotion codes found (need exactly 1)')
            return 1
        promo = matches[0]
        coupon = promo.get('coupon') or (promo.get('promotion') or {}).get('coupon')
        if isinstance(coupon, str):
            coupon = _plain(stripe.Coupon.retrieve(coupon, expand=['applies_to']))
        else:
            coupon = _plain(stripe.Coupon.retrieve(coupon['id'], expand=['applies_to']))
        problems = []
        if not promo.get('active'):
            problems.append('promotion code is not active')
        if not coupon.get('valid'):
            problems.append('coupon is not valid')
        if coupon.get('percent_off') != FIRST_MONTH_PROMO_PERCENT_OFF:
            problems.append(f"percent_off is {coupon.get('percent_off')!r}, not {FIRST_MONTH_PROMO_PERCENT_OFF}")
        if coupon.get('duration') != 'once':
            problems.append(f"duration is {coupon.get('duration')!r}, not 'once' (first invoice only)")
        restricted = ((coupon.get('applies_to') or {}).get('products')) or []
        missing = [plan for plan, pid in product_ids.items() if restricted and pid not in restricted]
        if missing:
            problems.append('coupon does not apply to: ' + ', '.join(missing))
        if (promo.get('restrictions') or {}).get('minimum_amount'):
            problems.append('promotion code has a minimum amount')
        if problems:
            self.stdout.write(f'FAIL promo "{code}": ' + '; '.join(problems))
            return 1
        firsts = ', '.join(f'{plan.split("_")[0].title()} ${promo_price_usd(plan_price_usd(plan))}' for plan in PLAN_PRICE_SETTINGS)
        limits = f"max_redemptions={promo.get('max_redemptions')}, expires_at={promo.get('expires_at')}, " \
                 f"first_time_transaction={(promo.get('restrictions') or {}).get('first_time_transaction')}"
        self.stdout.write(f'PASS promo "{code}": {coupon.get("percent_off")}% off once -> first invoice {firsts} before tax ({limits})')
        return 0
