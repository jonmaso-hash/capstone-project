"""
Shared legal disclaimer text for every AI-generated intelligence surface
(Intelligence Memo, Truth Delta, IC Memo, Valuation) — one string so the
wording can't drift between report types as they're edited independently.

Also home to the evidence-source description, for the same reason and after
the same failure: five surfaces named Truth Delta's sources in their own
words, and three of them ended up asserting Crunchbase, which does not run
without an API key it deliberately doesn't have.
"""
from django.conf import settings

# Addressed to "you", not "investors": the same constant renders on reports read
# by founders, sellers and buyers, and the old wording told three of those four
# audiences that somebody else was responsible for their diligence.
DUE_DILIGENCE_DISCLAIMER = (
    "This report is provided for informational and due-diligence purposes only. It is not "
    "financial, investment, legal, tax, or accounting advice. Do not rely solely on this "
    "report when making an investment or transaction decision. You are responsible for "
    "conducting your own independent due diligence and, where appropriate, consulting "
    "qualified professional advisers. It is not a binding representation by Interlink Foundry."
)

# Truth Delta finished and found nothing to check. One string for the page and
# the score endpoint. It must never say "no public data found": no claim
# reached a public source, so nothing about public data was learned.
NO_CLAIMS_SUMMARY = (
    "Verification finished with nothing to check: no verifiable claims were extracted from "
    "this document, so no claim was compared against public sources."
)

# Shown before every payment that buys a business valuation (alone, in the
# Complete Bundle, or in a 3-Report Pack) and on the paid unlock. The report
# withholds a numeric range unless the evidence supports one (see
# zelda_api/valuation_gate.py); the buyer must know that before paying.
VALUATION_RANGE_RULE = (
    "A numeric valuation range is given only when your documents support one: annual revenue from "
    "a financial statement that states its period, currency and scale, and a basis for the valuation "
    "multiple stated in the documents themselves. Otherwise the report gives the verified financials "
    "and lists the missing inputs, with no numeric range."
)
# Shown before a valuation purchase. While valuation purchases are Coming Soon
# (billing.zelda_catalog) only VALUATION_RANGE_RULE is shown: there is no price.
VALUATION_RANGE_DISCLOSURE = VALUATION_RANGE_RULE + " The price is the same either way."


def valuation_range_copy(*, preview=False):
    """The disclosure for the current purchase path."""
    from billing.zelda_catalog import is_coming_soon, valuation_preview_checkout_closed

    closed = valuation_preview_checkout_closed() if preview else is_coming_soon('valuation')
    return VALUATION_RANGE_RULE if closed else VALUATION_RANGE_DISCLOSURE

# The preview of a finished report that has no range says so before the unlock.
NO_RANGE_PREVIEW = (
    "This report has no numeric range: your documents did not support one. The full report gives "
    "the verified financials and lists the inputs a range would need."
)

UNVERIFIED_STATEMENT_SUMMARY = 'No historical figures could be verified from the submitted income statement.'
VALUATION_REJECTED_TABLE_NOTICE = (
    'Zelda could not verify the revenue table in this upload. The valuation will explain what evidence is missing '
    'without a numeric range or financial analysis. Upload a readable statement for a completed year with clear '
    'currency, units and year columns before paying if you want a full analysis.'
)
VALUATION_MISSING_TABLE_NOTICE = (
    'Zelda could not verify annual revenue in this upload. You can still get a document review without a numeric range.'
)


def verifying_source_names():
    """
    The sources that can actually yield a datapoint to compare a claim
    against, right now, under this deployment's configuration.

    Derived from the same settings the fetch layer reads, because
    `DataSourceManager.get_all_active()` skips any integration whose
    `authenticate()` returns False — and Crunchbase's returns False without
    CRUNCHBASE_API_KEY. A surface that names it anyway is describing a lookup
    that never happens.

    News is deliberately absent even when configured: every
    `NewsIntegration.extract_*` returns None, and its docstring says
    headlines are "not a claim source itself". It gives Claude context; it
    does not verify a claim.
    """
    names = ['SEC EDGAR']
    if getattr(settings, 'CRUNCHBASE_API_KEY', ''):
        names.append('Crunchbase')
    return names


def _join(names):
    if len(names) == 1:
        return names[0]
    return f"{', '.join(names[:-1])} and {names[-1]}"


def evidence_sources_sentence():
    """
    One sentence describing what a claim is actually checked against, for
    every surface that needs to say so.

    Two things it deliberately does NOT say. It does not promise coverage:
    only revenue and employees are populated by any live source today, and
    only for companies that file with the SEC, so the sources are named
    "where they report the metric". And it does not list news among them.
    """
    sentence = (
        f"Claims are compared against {_join(verifying_source_names())}, "
        f"where those sources report the metric."
    )
    if getattr(settings, 'NEWS_API_KEY', ''):
        sentence += " Recent news is read for context and is not used to verify a claim."
    return sentence
