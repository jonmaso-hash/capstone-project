"""Dated report events with the precision and source supplied by the record."""

import re
from datetime import date, datetime, time

from django.utils.timezone import is_aware, localtime

from .authorization import authorize
from .utils import split_pages

_MONTHS = ('jan', 'feb', 'mar', 'apr', 'may', 'jun', 'jul', 'aug', 'sep', 'oct', 'nov', 'dec')
_MONTH = (r'Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|'
          r'Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?')
_YEAR = r'(?:18|19|20)\d{2}'
_DATE = (rf'{_YEAR}-\d{{2}}-\d{{2}}|{_YEAR}-\d{{2}}|(?:{_MONTH})\.?\s+'
         rf'(?:\d{{1,2}},?\s+)?{_YEAR}|{_YEAR}')
_ROUND = r'pre[-– ]seed|seed|bridge|angel|series\s+[a-z]\d?'
_AMOUNT = r'(?:(?:USD\s+)?[$€£]\s*\d[\d,.]*(?:\s*(?:thousand|million|billion|[kmb]))?)'
_CLAUSE = re.compile(r'\n|;|(?<=[.!?])\s+(?=[A-Z])')
_TENTATIVE = re.compile(r'\b(?:plan(?:s|ned)?|expected?|forecast|projected|target|aim|if|would|might|could|will|not)\b', re.I)


def _document_date(value):
    month = re.fullmatch(rf'({_MONTH})\.?\s+(?:(\d{{1,2}}),?\s+)?({_YEAR})', value, re.I)
    if month:
        number = _MONTHS.index(month[1][:3].lower()) + 1
        return f'{month[3]}-{number:02d}' + (f'-{int(month[2]):02d}' if month[2] else '')
    return value


def document_milestones(document, principal):
    """Read dated incorporation, founding and closed rounds for readers with document text access."""
    if not document or principal is None or not authorize(principal).text_permitted(document):
        return []
    company = (document.source_entity or '').strip()
    subject = r'(?:we|the company' + (f'|{re.escape(company)}' if company else '') + r')'
    completed = re.compile(rf'^(?:{subject}\s+(?:(?:was|were)\s+)?)?(?P<verb>incorporated|founded)'
                           rf'(?:\s+in\s+(?P<place>[A-Za-z][A-Za-z .-]{{1,48}}),)?[\s,:-]+'
                           rf'(?:(?:in|on)\s+)?(?P<date>{_DATE})$', re.I)
    funding = re.compile(
        rf'^(?:prior (?:funding|capital raised):\s*)?(?P<amount>{_AMOUNT})\s+(?P<round>{_ROUND})'
        rf'(?:\s+round)?(?:\s+from\s+[^,]{{1,75}})?,?\s+closed\s+(?:(?:in|on)\s+)?(?P<date>{_DATE})$', re.I)
    funding_subject = re.compile(
        rf'^(?:{subject}\s+)?closed\s+(?:an?\s+|(?:our|its|the)\s+)?(?:(?P<amount>{_AMOUNT})\s+)?'
        rf'(?P<round>{_ROUND})(?:\s+round)?\s+(?:in|on)\s+(?P<date>{_DATE})$', re.I)
    funding_heading = re.compile(
        rf'^(?:the\s+)?(?:(?P<amount>{_AMOUNT})\s+)?(?P<round>{_ROUND})(?:\s+round)?'
        rf'\s+closed\s+(?:in|on)\s+(?P<date>{_DATE})$', re.I)

    events = []
    for page, text in split_pages(document.raw_text_full):
        source = f'Uploaded document · page {page}' if page else 'Uploaded document'
        for candidate in _CLAUSE.split(text):
            clause = ' '.join(candidate.strip(' \t•–—*-').rstrip('.').split())
            if not clause or len(clause) > 180 or _TENTATIVE.search(clause):
                continue
            match = completed.fullmatch(clause)
            if match:
                place = f' in {match["place"]}' if match['place'] else ''
                events.append((match['verb'].capitalize() + place, _document_date(match['date']), source))
                continue
            match = funding.fullmatch(clause) or funding_subject.fullmatch(clause) or funding_heading.fullmatch(clause)
            if match:
                name = match['round'].capitalize()
                if name.startswith('Series '):
                    name = f'Series {name.split()[1].upper()}'
                label = f'{name} round closed'
                if match['amount']:
                    label += f' · {match["amount"]}'
                events.append((label, _document_date(match['date']), source))
    return events


def timeline(*milestones):
    events = []
    seen = set()
    for label, when, *attribution in milestones:
        source = attribution[0] if attribution else ''
        clock = time.min
        precision = 'day'
        if isinstance(when, datetime):
            when = localtime(when) if is_aware(when) else when
            precision = 'time'
            clock = when.time()
        elif type(when) is int and 1 <= when <= 9999:
            when, precision = date(when, 1, 1), 'year'
        elif isinstance(when, str):
            try:
                if re.fullmatch(r'\d{4}', when):
                    when, precision = date(int(when), 1, 1), 'year'
                elif re.fullmatch(r'\d{4}-\d{2}', when):
                    when, precision = date.fromisoformat(when + '-01'), 'month'
                else:
                    when = date.fromisoformat(when)
            except ValueError:
                continue
        if not isinstance(when, date):
            continue
        day = when.date() if isinstance(when, datetime) else when
        # The first occurrence of a repeated statement retains its page reference.
        key = (label.casefold(), when, precision, source.split(' · page ', 1)[0])
        if key not in seen:
            seen.add(key)
            events.append((day, clock, {'label': label, 'date': when, 'precision': precision, 'source': source}))
    events.sort(key=lambda entry: entry[:2])
    return [event for _, _, event in events]
