"""Report charts and timelines derived from stored results."""

import re
from collections import Counter

from billing.templatetags.report_presentation import evidence_state

from .memo_lists import memo_list_items
from .report_timeline import timeline


def claim_chart(counts):
    if not counts or not counts['total']:
        return None
    rows = [(evidence_state(state), counts[key]) for state, key in (
        ('VERIFIED', 'verified'), ('CONTRADICTED', 'contradicted'), ('INSUFFICIENT', 'not_established'),
    )]
    return {'title': 'Claim outcomes', 'rows': rows, 'maximum': counts['total'],
            'caption': 'Share of checked claims in each outcome.'}


def ic_memo_chart(memo, visible_fields):
    rows = []
    for field, label in (('supported_points', 'Supported points'), ('open_concerns', 'Open concerns'),
                         ('questions_for_management', 'Questions for management')):
        if field in visible_fields:
            items = memo_list_items(getattr(memo, field, ''), allow_display_bullets=True)
            if items is not None:
                rows.append((label, len(items)))
    total = sum(count for _, count in rows)
    if total:
        return {'title': 'Memo findings and questions', 'rows': rows, 'maximum': total, 'count_only': True,
                'caption': 'Items in the visible memo lists.'}
    return None


def observation_chart(observations):
    rows = [('Observations', len(observations['noticed'])),
            ('Follow-up topics', len(observations['worth_investigating']))]
    total = sum(value for _, value in rows)
    if total:
        return {'title': 'Observations and follow-ups', 'rows': rows, 'maximum': total, 'count_only': True,
                'caption': 'Items listed in the memo.'}
    return None


_DAY = r'\d{4}-\d{2}-\d{2}'
_OFFERING_DATES = (
    (r'^Form D offering, first sale (' + _DAY + r'):', 'Offering first sale'),
    (r'\b(?:First filed|Filed) (' + _DAY + r')\b', 'Form D filed'),
    (r'\blast amended (' + _DAY + r')\b', 'Form D amended'),
)
_ANNUAL_PERIOD = re.compile(r'\bin its (?:(FY\d{4}) )?10-K \(period ending (' + _DAY + r')\)')


def _legacy_sec_dates(row):
    """Recover dates from the original deterministic SEC finding format."""
    evidence = row.get('evidence', '') or ''
    if row.get('check') == 'sec_offering' and row.get('evidence_source') == 'SEC Form D':
        events = []
        amended = re.search(r'\blast amended (' + _DAY + r')\b', evidence)
        for pattern, label in _OFFERING_DATES:
            match = re.search(pattern, evidence)
            if not match:
                continue
            if label == 'Form D filed' and ('Earlier filings for this offering' in evidence or
                                           (amended and amended[1] == match[1])):
                continue
            events.append((label, match[1]))
        return events
    if row.get('check') == 'sec_revenue' and row.get('evidence_source') == 'SEC 10-K':
        period = _ANNUAL_PERIOD.search(evidence)
        if period:
            label = f'{period[1]} reporting period ended' if period[1] else 'Annual reporting period ended'
            return [(label, period[2])]
    return []


def entity_visuals(report, rows, *milestones):
    from .entity_verification_models import EntityVerificationReport

    # Use the labels shown in the report. Keep source outages distinct from a
    # finding of no record, and omit old rows with no recognized result.
    counts = Counter(row['result_label'] for row in rows if row['result_label'])
    labels = [*EntityVerificationReport.RESULT_LABELS.values(), EntityVerificationReport.SOURCE_UNAVAILABLE_LABEL]
    chart = None
    if counts:
        chart = {'title': 'Public-record check outcomes', 'maximum': sum(counts.values()),
                 'rows': [(label, counts[label]) for label in labels if counts[label]],
                 'caption': 'Counts of recorded checks by outcome.'}
    recorded = [(row, row.get('events') or _legacy_sec_dates(row)) for row in rows]
    offering_dates = {when for row, events in recorded if row.get('check') == 'sec_offering'
                      for label, when in events if label in ('Form D filed', 'Form D amended')}
    company_events = []
    for row, events in recorded:
        for label, when in events:
            if row.get('check') == 'sec_incorporation' and label in ('SEC Form D filed', 'Form D filed', 'Form D amended'):
                if when in offering_dates:
                    continue
                if label == 'SEC Form D filed':
                    label = 'SEC Form D record dated'
            company_events.append((label, when, row.get('evidence_source') or ''))
    events = timeline(
        *company_events,
        ('Reported founding year', report.claimed_founding_year, 'Interlink profile'),
        ('Domain registration', report.domain_registered_date, 'Domain registration record'),
        *milestones,
        ('Public sources checked', report.checked_at or report.created_at),
    )
    return chart, events


def valuation_range_chart(report):
    low, high = report.valuation_low, report.valuation_high
    if low is None or high is None or not 0 <= low <= high or high <= 0:
        return None
    return {'title': 'Estimated valuation range', 'maximum': high,
            'rows': [('Low estimate', low), ('High estimate', high)], 'currency': True,
            'caption': 'The bars share a scale from zero to the upper estimate.'}
