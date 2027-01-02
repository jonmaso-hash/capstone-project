"""The seven one-time Zelda products sold in the hub. Amounts are USD cents."""
import re

from django.conf import settings

REPORTS = {
    'intelligence_memo': (
        'Zelda Intelligence Memo',
        199,
        'A concise orientation memo from Zelda: what the evidence says, what Zelda noticed, and what is worth investigating next.',
    ),
    'ic_memo': (
        'Zelda IC Memo',
        499,
        'A new investment-committee analysis of your selected evidence: business, market, team, financials, risks and questions for management.',
    ),
    'truth_delta': (
        'Truth Delta Report',
        1999,
        'Checks document claims against available external evidence, keeping contradictions, missing evidence and unavailable sources distinct.',
    ),
    'entity': (
        'Entity Integrity Report',
        999,
        'Public company identity and registration evidence. Missing public records do not mean a business is false or illegitimate.',
    ),
    'valuation': (
        'Business valuation',
        99,
        'Verified financials from your documents, with assumptions and limitations, and a numeric valuation range only when '
        'the documents support one. Not an appraisal or transaction price.',
    ),
}

PRODUCTS = {
    'intelligence_memo': REPORTS['intelligence_memo'],
    'ic_memo': REPORTS['ic_memo'],
    'truth_delta': REPORTS['truth_delta'],
    'complete_bundle': (
        'Zelda Complete Intelligence Bundle',
        4999,
        'All five individual Zelda reports, plus an exclusive free match reassessment for your own company profile. '
        'Review a separate evidence-backed comparison and choose whether to apply it to your private alignment view. '
        'Supporting evidence may improve alignment; no increase, introduction, investment or acquisition is guaranteed. '
        f'The five reports cost ${sum(report[1] for report in REPORTS.values()) / 100:.2f} individually; '
        'this bundle adds the reassessment benefit rather than a report-price saving.',
    ),
    'three_pack': (
        'Zelda 3-Report Pack',
        2499,
        'Choose any three of the five individual Zelda reports for one company and evidence set.',
    ),
    'entity': REPORTS['entity'],
    'valuation': REPORTS['valuation'],
}

DILIGENCE_PRODUCTS = {
    'truth_delta_diligence': (
        'Truth Delta Report',
        1000,
        'One Truth Delta report for an investor or buyer evaluating a company.',
    ),
    'truth_delta_credit_pack': (
        'Truth Delta 3-Report Credit Pack',
        2500,
        'Three reusable Truth Delta credits. Redeem one credit for one new Truth Delta report on any company you evaluate.',
    ),
}

ALL_STRIPE_PRODUCTS = {**PRODUCTS, **DILIGENCE_PRODUCTS}

# Launch availability (2026-12). End-to-end QA on 2026-12-06 found that these
# products complete payment, generation and delivery but their reports misread
# well-labelled financial evidence (see the Zelda e2e QA report). They stay
# listed as "Coming soon" with a Zelda 2.0 release opt-in; no new checkout can
# start for them. Paid orders, fulfillment, retries, purchased reports and
# already-purchased Truth Delta credits are unaffected. Entity Integrity stays
# on sale wherever it was offered unless ZELDA_ENTITY_PURCHASES_ENABLED is off,
# which pauses it on this same Coming Soon path (worded as paused, not as a
# Zelda 2.0 release). Standalone IC Memo opens only when its
# release switch is on AND the workers report fresh, passing renderer
# readiness for this release (zelda_api.ic_memo_readiness).
COMING_SOON_PRODUCTS = frozenset({
    'intelligence_memo', 'ic_memo', 'truth_delta', 'valuation', 'three_pack', 'complete_bundle',
    # The investor/buyer Truth Delta purchases are the same Truth Delta report.
    'truth_delta_diligence', 'truth_delta_credit_pack',
})
COMING_SOON_MESSAGE = ('{name} is coming soon with Zelda 2.0. Nothing was charged. '
                       'You can ask to be notified when it is released.')
# A paused product was on sale and is held back for now. It takes the Coming Soon path (no new checkout, paid orders
# and saved reports unaffected) but is never described as an unreleased Zelda 2.0 product.
PAUSED_MESSAGE = ('New {name} purchases are paused. Nothing was charged. Reports you already bought stay in your '
                  'Library, and you can ask to be notified when purchases reopen.')


def is_paused(product_key):
    """Entity Integrity with its purchase switch (ZELDA_ENTITY_PURCHASES_ENABLED) off."""
    return product_key == 'entity' and not settings.ZELDA_ENTITY_PURCHASES_ENABLED


def is_coming_soon(product_key):
    """No new checkout can start. True for paused products too."""
    if product_key == 'entity':
        return is_paused(product_key)
    if product_key == 'valuation' and settings.ZELDA_VALUATION_ENABLED:
        return False
    if product_key == 'ic_memo' and settings.ZELDA_IC_MEMO_ENABLED:
        from zelda_api.ic_memo_readiness import ic_memo_checkout_open
        if ic_memo_checkout_open():
            return False
    return product_key in COMING_SOON_PRODUCTS


def valuation_preview_checkout_closed():
    """Availability for the separately priced unlock of an existing Lite report."""
    return 'valuation' in COMING_SOON_PRODUCTS


def coming_soon_message(product_key):
    message = PAUSED_MESSAGE if is_paused(product_key) else COMING_SOON_MESSAGE
    return message.format(name=ALL_STRIPE_PRODUCTS[product_key][0])


def availability_label(product_key):
    return 'Paused' if is_paused(product_key) else 'Coming soon'


def join_names(names):
    names = list(names)
    return ' and '.join(names) if len(names) < 3 else ', '.join(names[:-1]) + ' and ' + names[-1]


def launch_reports():
    """What founders and sellers can buy now, from the same gate checkout uses: launch copy never claims more."""
    on_sale = join_names(value[0] for key, value in REPORTS.items() if not is_coming_soon(key))
    paused = [value[0] for key, value in REPORTS.items() if is_paused(key)]
    summary = f'On sale now as one-time purchases: {on_sale}.' if on_sale else 'No Zelda reports are on sale right now.'
    summary = ' '.join([summary] + [f'New {name} purchases are paused.' for name in paused])
    others = 'others paused or coming soon' if paused else 'others coming soon'
    row = f'{on_sale} (one-time); {others}' if on_sale else ('Paused or coming soon' if paused else 'Coming soon')
    return {'on_sale': on_sale, 'paused': paused, 'summary': summary, 'row': row}


def _without_prices(description):
    """Drop sentences that quote a dollar amount: Coming Soon entries quote no prices."""
    sentences = re.split(r'(?<=[.!?])\s+', description)
    return ' '.join(sentence for sentence in sentences if '$' not in sentence)


def _entry(key, value):
    coming_soon = is_coming_soon(key)
    return dict(key=key, name=value[0], amount=value[1], price=f'{value[1] / 100:.2f}',
                description=_without_prices(value[2]) if coming_soon else value[2], coming_soon=coming_soon,
                paused=is_paused(key), availability=availability_label(key) if coming_soon else '')


def available_first(products):
    """Purchasable products first, keeping each group's existing order."""
    return sorted(products, key=lambda product: product.get('coming_soon', False))


def diligence_catalog():
    return sorted(
        [
            _entry(key, value)
            for key, value in DILIGENCE_PRODUCTS.items()
        ],
        key=lambda product: (product['amount'], product['name']),
    )


def role_catalog(user):
    if not user or not getattr(user, 'is_authenticated', False):
        return catalog()
    investor_profile = getattr(user, 'match_investor_profile', None)
    buyer_profile = getattr(user, 'match_buyer_profile', None)
    if investor_profile is not None or buyer_profile is not None:
        return diligence_catalog()
    return catalog()



def selected_reports(product, selected=()):
    if product == 'truth_delta_diligence':
        return ['truth_delta']
    if product in REPORTS:
        return [product]
    if product == 'complete_bundle':
        return list(REPORTS)
    if product == 'three_pack' and isinstance(selected, list):
        if len(selected) == 3 and len(set(selected)) == 3 and all(key in REPORTS for key in selected):
            return sorted(selected)
    raise ValueError('Choose three different reports for the 3-Report Pack.')


def catalog():
    return sorted(
        [
            _entry(key, value)
            for key, value in PRODUCTS.items()
        ],
        key=lambda product: (product['amount'], product['name']),
    )


def catalog_with_purchase_state(user):
    """Founder-workspace catalog annotated from the user's actual paid orders.

    Individual reports count as purchased whether bought alone or inside a
    pack/bundle. Package cards count only direct purchases of that package.
    paid_at is the purchase/update timestamp because Stripe payment is the
    authoritative point at which the user bought the new report run.
    """
    products = available_first(catalog())
    if not user or not getattr(user, 'is_authenticated', False):
        return products

    from .models import ZeldaOrder

    from django.urls import reverse
    orders = list(
        ZeldaOrder.objects.filter(user=user, paid_at__isnull=False)
        .only('id', 'product', 'reports', 'paid_at', 'status', 'finished_at')
        .order_by('-paid_at')
    )
    latest_report_purchase = {}
    latest_product_purchase = {}
    # The newest READY saved version of each report / package. Opening it is a
    # plain GET of the stored order: no checkout, no regeneration.
    latest_ready_report = {}
    latest_ready_package = {}
    # The newest paid order of each report / package, whatever its state, so a
    # run that could not finish is not described as still processing.
    latest_report_order = {}
    latest_package_order = {}
    for order in orders:
        latest_product_purchase.setdefault(order.product, order.paid_at)
        latest_package_order.setdefault(order.product, order)
        for report_key in order.reports or []:
            latest_report_purchase.setdefault(report_key, order.paid_at)
            latest_report_order.setdefault(report_key, order)
        if order.status == 'ready':
            latest_ready_package.setdefault(order.product, order)
            for report_key in order.reports or []:
                latest_ready_report.setdefault(report_key, order)

    for product in products:
        key = product['key']
        if key in REPORTS:
            purchased_at = latest_report_purchase.get(key)
            product['purchase_kind'] = 'report'
        else:
            purchased_at = latest_product_purchase.get(key)
            product['purchase_kind'] = 'package'
        product['purchased'] = purchased_at is not None
        product['last_purchased_at'] = purchased_at
        ready = latest_ready_report.get(key) if key in REPORTS else latest_ready_package.get(key)
        product['latest_ready_url'] = (
            (reverse('billing:zelda_report', args=[ready.id, key]) if key in REPORTS
             else reverse('billing:zelda_order', args=[ready.id])) if ready else '')
        product['latest_ready_at'] = (ready.finished_at or ready.paid_at) if ready else None
        newest = latest_report_order.get(key) if key in REPORTS else latest_package_order.get(key)
        unfinished = newest.status if newest and not ready and newest.status in ('paid', 'processing', 'failed') else ''
        product['purchase_pending'] = unfinished in ('paid', 'processing')
        product['purchase_failed'] = unfinished == 'failed'
        product['latest_order_url'] = reverse('billing:zelda_order', args=[newest.id]) if unfinished else ''
        if purchased_at:
            # Secondary to "View latest report"; the price is stated before checkout.
            product['cta_label'] = (f"Create updated reports · ${product['price']} one-time" if product['purchase_kind'] == 'package'
                                    else f"Create an updated report · ${product['price']} one-time")
        else:
            product['cta_label'] = 'Buy package' if product['purchase_kind'] == 'package' else 'Create report'
        if product['coming_soon']:
            # Earlier purchases still show (Purchased + date); a new run cannot start.
            product['cta_label'] = 'Paused · get notified' if product['paused'] else 'Coming soon · get notified'
    return products
