"""Readable saved-report values, without changing evidence or its precision."""
import re
from decimal import Decimal, InvalidOperation

from django import template

register = template.Library()


@register.filter
def evidence_category(value):
    from zelda_api.truth_delta_models import ClaimedDatapoint
    labels = dict(ClaimedDatapoint.CATEGORY_CHOICES)
    return labels.get(value, str(value or '').replace('_', ' ').capitalize())


@register.filter
def evidence_value(value):
    if value is None or value == '':
        return 'Not stated'
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return str(value)
    if not number.is_finite() or abs(number.adjusted()) > 30:
        return str(value)
    rendered = format(number, ',f')
    return rendered.rstrip('0').rstrip('.') if '.' in rendered else rendered


@register.filter
def evidence_role(value):
    return {'establishes': 'Establishing source', 'corroborates': 'Corroborating source',
            'context': 'Background context'}.get(value, 'Source role not recorded')


@register.filter
def section_coverage_note(value):
    # Old snapshots retain their original gaps. Clarify their presentation
    # without rewriting history or changing what qualifies as evidence.
    match = re.fullmatch(r'No ([a-z ]+) statement was extracted from the document\.', str(value))
    return f'The saved analysis has no {match[1]} section summary.' if match else value


# One verdict vocabulary for every saved-report surface. The stored states are
# never changed; only their display. Matches reassessment_detail.html and the
# IC memo coverage counts ("Not established" is never a contradiction).
EVIDENCE_STATE_LABELS = {
    'VERIFIED': 'Supported',
    'CONTRADICTED': 'Contradicted',
    'INSUFFICIENT': 'Not established',
    'SELF_REPORTED': 'Self-reported',
}

# Plain-language reasons for a claim that could not be established. Mirrors
# zelda_api.truth_delta_narrative.REASON_SENTENCES and adds the run-level
# states that module does not cover.
_EXTRA_REASONS = {
    'verification_failed': 'Verification could not finish, so this claim was not checked.',
    'verification_not_run': 'Verification has not run for this document yet.',
    'not_checked': 'This claim was not independently checked.',
}


@register.filter
def evidence_state(value):
    return EVIDENCE_STATE_LABELS.get(str(value or ''), 'Not established')


@register.filter
def evidence_reason(value):
    if not value:
        return ''
    from zelda_api.truth_delta_narrative import REASON_SENTENCES
    return (REASON_SENTENCES.get(value) or _EXTRA_REASONS.get(value)
            or 'The stored evidence does not establish a comparable finding.')


def evidence_amount(value, category='', currency=''):
    """A stored figure with its currency when the category is monetary; never rounded."""
    rendered = evidence_value(value)
    if rendered == 'Not stated' or rendered == str(value) and not re.fullmatch(r'-?[\d,]+(\.\d+)?', rendered):
        return rendered
    from zelda_api.financial_metrics import MONETARY_CATEGORIES
    if category in MONETARY_CATEGORIES:
        return f'{currency.upper()} {rendered}' if currency else f'{rendered} (currency not stated)'
    return rendered
