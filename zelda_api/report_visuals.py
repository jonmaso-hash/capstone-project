"""Presentation of stored report counts and recorded dates."""

from collections import Counter
from datetime import date, datetime, time

from django.utils.timezone import is_aware, localtime


def timeline(*milestones):
    events = []
    for label, when in milestones:
        clock = time.min
        if isinstance(when, datetime):
            when = localtime(when) if is_aware(when) else when
            when, clock = when.date(), when.time()
        elif isinstance(when, str):
            try:
                when = date.fromisoformat(when)
            except ValueError:
                continue
        if isinstance(when, date):
            events.append((clock, {'label': label, 'date': when, 'year_only': False}))
        elif type(when) is int and 1 <= when <= 9999:
            events.append((clock, {'label': label, 'date': date(when, 1, 1), 'year_only': True}))
    events.sort(key=lambda entry: (entry[1]['date'], entry[0]))
    return [event for _, event in events]


def claim_chart(counts):
    if not counts or not counts['total']:
        return None
    rows = [('Supported', counts['verified']), ('Contradicted', counts['contradicted']),
            ('Not established', counts['not_established'])]
    return {'title': 'Claim outcomes', 'rows': rows, 'maximum': counts['total'],
            'caption': 'Share of checked claims in each outcome.'}


def memo_sections_chart(shown, available):
    if not shown or shown > available:
        return None
    return {'title': 'Memo section coverage', 'rows': [('Sections generated', shown)], 'maximum': available,
            'caption': 'Sections with content from this analysis.'}


def observation_chart(observations):
    rows = [('Observations', len(observations['noticed'])),
            ('Follow-up topics', len(observations['worth_investigating']))]
    total = sum(value for _, value in rows)
    if total:
        return {'title': 'Memo findings', 'rows': rows, 'maximum': total,
                'caption': 'Items listed in the memo.'}
    return None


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
    events = timeline(
        *(event for row in rows for event in row.get('events', [])),
        ('Founding year reported in the submitted evidence', report.claimed_founding_year),
        ('Domain registration', report.domain_registered_date),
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
