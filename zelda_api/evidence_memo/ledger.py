"""Fact ledger: what one document's extraction and verification records establish (no model calls, no network).

Input is a records snapshot: statements (id, category, text, stated_source, pages), claims (id, category, value,
period_kind, page, sentence), checks (claim_id, state, reason) from the latest Truth Delta report, and the deck's text
layer. Output is a plain, deterministic dict:

- facts: one per figure a record states, with its metric, value, unit, period, kind (actual / target / plan),
  qualifiers, slide citation, stated source and recorded check outcome. ARR and MRR are run-rate metrics, kept apart
  from period revenue; a target never becomes an actual; a figure no check covered is "unchecked", kept apart from a
  check that ran and was inconclusive.
- statements: records with no figure (team, product, a deck's own statement of what it does not include, an
  unquantified claim of interest, a document offered on request).
- gaps: each disclosure topic the records do not cover, classed as
    confirmed   the deck itself says it is not included (a record states the absence),
    not_found   neither the records nor the deck's text layer state it (or the text names it without a figure);
                a text-layer search alone leaves the disclosure status uncertain,
    unknown     the deck text mentions the topic with a figure but no record covers it.
- uncovered_lines: deck text lines (slide titles left out) that no record holds: extraction failures. Routine lines
  (cover slide, location, founding) are marked.
- calculations: a figure computed from compatible inputs with its basis shown, or, where the records do not
  establish that basis, a neutral reconciliation question with no derived figure in it.

Standard library only. The offline QA grader (tools/qa/ic_memo_grader) builds on this module; nothing here reads
the grader, a saved snapshot or a QA reference.
"""
import json
import re

from .figures import figures as find_figures

VERSION = 'ledger.1'


# ---------------------------------------------------------------------------------------------------------------
# Periods


_MONTHS = ['january', 'february', 'march', 'april', 'may', 'june', 'july', 'august', 'september', 'october',
           'november', 'december']
_MON = r'(January|February|March|April|May|June|July|August|September|October|November|December)'
_DASH = r'\s*(?:–|—|-|to|through)\s*'
_COUNT_WORDS = {'one': 1, 'two': 2, 'three': 3, 'four': 4, 'five': 5, 'six': 6, 'seven': 7, 'eight': 8, 'nine': 9,
                'ten': 10, 'eleven': 11, 'twelve': 12}


def _month(name):
    return _MONTHS.index(name.lower()) + 1


def _ym(year, month):
    return f'{int(year):04d}-{int(month):02d}'


def _span(text, start, end, months):
    return dict(type='span', start=start, end=end, months=months, text=text)


_PERIODS = [
    (re.compile(rf'as of {_MON}(?: (\d{{1,2}}),)? (\d{{4}})', re.I),
     lambda m: dict(type='point', date=_ym(m.group(3), _month(m.group(1))) + (f'-{int(m.group(2)):02d}' if m.group(2) else ''),
                    text=m.group(0))),
    (re.compile(r'trailing (\d+|six|twelve) months', re.I),
     lambda m: dict(type='trailing', months=int(_COUNT_WORDS.get(m.group(1).lower(), m.group(1))), text=m.group(0))),
    (re.compile(r'\bQ([1-4]) (\d{4})(?: \([^)]*\))?', re.I),
     lambda m: _span(m.group(0), _ym(m.group(2), 3 * int(m.group(1)) - 2), _ym(m.group(2), 3 * int(m.group(1))), 3)),
    (re.compile(r'\bH([12]) (\d{4})', re.I),
     lambda m: _span(m.group(0), _ym(m.group(2), 6 * int(m.group(1)) - 5), _ym(m.group(2), 6 * int(m.group(1))), 6)),
    (re.compile(rf'{_MON}{_DASH}{_MON},? (\d{{4}})', re.I),
     lambda m: _span(m.group(0), _ym(m.group(3), _month(m.group(1))), _ym(m.group(3), _month(m.group(2))),
                     _month(m.group(2)) - _month(m.group(1)) + 1)),
    (re.compile(r'\bcalendar (\d{4})', re.I), lambda m: _span(m.group(0), _ym(m.group(1), 1), _ym(m.group(1), 12), 12)),
    (re.compile(r'\b(?:fiscal|FY) ?(\d{4})', re.I),
     lambda m: dict(type='fiscal_year', year=int(m.group(1)), months=12, text=m.group(0))),
    (re.compile(rf'\bby (?:the )?(?:end of )?(?:{_MON} )?(\d{{4}})', re.I),
     lambda m: dict(type='by', date=_ym(m.group(2), _month(m.group(1))) if m.group(1) else m.group(2), text=m.group(0))),
    (re.compile(r'\bsince (launch|inception|founding)', re.I),
     lambda m: dict(type='cumulative', since=m.group(1).lower(), text=m.group(0))),
    (re.compile(r'\bthe same (quarter|month|year|period)\b', re.I),
     lambda m: dict(type='relative', unit=m.group(1).lower(), text=m.group(0))),
    (re.compile(rf'\b(?:closed|in) (?:{_MON} )?(\d{{4}})', re.I),
     lambda m: dict(type='event', date=_ym(m.group(2), _month(m.group(1))) if m.group(1) else m.group(2), text=m.group(0))),
    # "2024 revenue: $500,000", "2024 net loss": a bare year naming a flow; calendar or fiscal is not stated.
    (re.compile(r'(?<![\w$,.])((?:19|20)\d{2}) (?=[a-z])', re.I),
     lambda m: dict(type='year', year=int(m.group(1)), months=12, text=m.group(1))),
]


def _find_period(sentence):
    for pattern, build in _PERIODS:
        m = pattern.search(sentence)
        if m:
            return build(m)
    return None


def period_text(period):
    """The reader-facing period label: the resolved period without its parenthetical ("Q1 2024", not "Q1 2024 (January
    through March), stated as "that quarter""). The full text and its resolution stay in the ledger."""
    if not period:
        return 'no period stated'
    text = period.get('resolved_from') or period['text']
    return re.sub(r'\s{2,}', ' ', re.sub(r'\s*\([^)]*\)', '', text)).strip() or period['text']


# ---------------------------------------------------------------------------------------------------------------
# Figures in a record: metric, unit, kind, qualifiers


_STOP = {'across', 'on', 'in', 'by', 'as', 'from', 'for', 'to', 'with', 'of', 'since', 'were', 'was', 'are', 'is',
         'per', 'a', 'an', 'the', 'that', 'who', 'and', 'or', 'pending', 'building', 'at', 'converted'}
_UNIT_NOUNS = {'customers': 'customers', 'practices': 'practices', 'clients': 'customers', 'sites': 'sites',
               'employees': 'employees', 'people': 'employees', 'students': 'students', 'tutors': 'tutors',
               'contracts': 'contracts', 'vineyards': 'vineyards', 'pilots': 'pilots', 'patents': 'patents',
               'days': 'days', 'weeks': 'weeks', 'minutes': 'minutes', 'years': 'years', 'operators': 'operators'}

# (metric, pattern over the figure's context). First match wins; money and percentages read the words around the
# figure, counts read their noun first.
_METRIC_RULES = [
    ('largest_customer_share', r'largest customer'),
    ('pilot_conversion', r'pilots? converted'),
    ('nrr', r'net revenue retention|\bnrr\b'),
    ('churn', r'churn'),
    ('arr', r'annual recurring revenue|\barr\b'),
    ('mrr', r'monthly recurring revenue|\bmrr\b'),
    ('bookings', r'bookings'),
    ('gross_margin', r'gross margin'),
    ('net_loss', r'net loss'),
    ('burn', r'\bburn\b'),
    ('cash', r'\bcash\b'),
    ('commission', r'commission|take rate'),
    ('setup_fee', r'setup fee|set-up fee|implementation fee|one-time'),
    ('raise', r'\braising\b|\bseeking\b|\bthe ask\b'),
    ('price', r'subscription|\bprice\b|\bpricing\b'),
    ('hardware_cost', r'hardware cost|unit cost'),
    ('use_of_funds', r'use of funds|will go to'),
    ('prior_funding', r'pre-seed|\bseed\b|series [a-d]\b|angels?\b|\braised\b|\bclosed\b'),
    ('serviceable_market', r'serviceable|\bsam\b'),
    ('market_size', r'\bmarket\b'),
    ('revenue', r'revenue'),
]
_COUNT_METRICS = {'customers': 'customers', 'practices': 'customers', 'sites': 'sites', 'employees': 'employees',
                  'students': 'students_served', 'tutors': 'tutors_active', 'contracts': 'contracts',
                  'vineyards': 'pilots', 'pilots': 'pilots', 'patents': 'patents_pending'}
_CATEGORY_METRICS = {'market': 'market_size', 'problem': 'problem_statistic', 'revenue': 'revenue'}

_TARGET_CUE = re.compile(r'\b(?:goal|target|believe we can reach|aim|plan to reach)\b', re.I)
_PLAN_METRICS = {'raise', 'use_of_funds'}
_ABSENCE = re.compile(r'\b(?:does not include|do not include|not included|not disclosed|is not (?:provided|stated)|'
                      r'are not (?:provided|stated))\b', re.I)


def _record_figures(text):
    """(value, kind, raw, start, end) for every figure, plus small count words before a plural noun and "half"."""
    taken = [m.span() for pattern, _ in _PERIODS for m in pattern.finditer(text)]
    out = []
    for f in find_figures(text):
        start = text.find(f.raw, f.start)
        if f.kind == 'year' or any(a <= start < b for a, b in taken):
            continue
        out.append((f.value, f.kind, f.raw, start, start + len(f.raw)))
    for m in re.finditer(r'\b(one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)\s+'
                         r'(?=(?:[\w-]+\s+)?[a-z-]+s\b)', text, re.I):
        out.append((float(_COUNT_WORDS[m.group(1).lower()]), 'num', m.group(1), m.start(), m.start() + len(m.group(1))))
    for m in re.finditer(r'\b(?:about |roughly |around )?half\b(?= of)', text, re.I):
        out.append((50.0, 'pct', m.group(0), m.start(), m.end()))
    return sorted(out, key=lambda f: f[3])


def _noun(after):
    compound = re.match(r'-([A-Za-z]+)', after)
    if compound:                                     # "a 40-office group"
        return compound.group(1).lower()
    words = re.findall(r"[A-Za-z][\w'-]*", after.lstrip(' -'))
    phrase = []
    for w in words[:4]:
        if w.lower() in _STOP:
            break
        phrase.append(w.lower())
    for w in reversed(phrase):
        if w in _UNIT_NOUNS:
            return _UNIT_NOUNS[w]
    return phrase[-1] if phrase else ''


def _unit(kind, raw, before, after, noun):
    if kind == 'pct':
        m = re.match(r'\s*(?:of (ARR|revenue|the round)|per (month|year))', after, re.I)
        return 'percent' + (f' of {m.group(1)}' if m and m.group(1) else f' per {m.group(2)}' if m and m.group(2) else '')
    if raw.startswith('$'):
        m = re.match(r'\s*(?:one-time\s+)?per\s+(?:[\w-]+\s+)?(site|practice|sensor|incident|seat|user|session)\b'
                     r'(?:\s+per\s+(year|month))?', after, re.I)
        if m:
            return f'USD per {m.group(1).lower()}' + (f' per {m.group(2).lower()}' if m.group(2) else '')
        if re.match(r'\s*(?:a|per)\s+year\b', after, re.I):
            return 'USD per year'
        if re.search(r'\bmonthly\b', before, re.I):
            return 'USD per month'
        return 'USD'
    return noun or 'count'


def _metric(kind, raw, before, after, label, noun, category):
    near = f'{label} {before} # {after}'.lower()
    count = kind == 'num' and not raw.startswith('$')
    if count:
        for metric in ('serviceable_market', 'largest_customer_share', 'pilot_conversion'):
            if re.search(dict(_METRIC_RULES)[metric], near):
                return metric
        if noun in _COUNT_METRICS:
            return _COUNT_METRICS[noun]
        if noun == 'years' and category.lower() == 'team':
            return 'team_experience'
        # A count is never a money metric: "a 40-office dental group" in a CEO's biography is not revenue.
        category = category.lower()
        return _CATEGORY_METRICS.get(category, f'{category or "other"}_figure')
    for metric, pattern in _METRIC_RULES:
        if re.search(pattern, near):
            return metric
    category = category.lower()
    return _CATEGORY_METRICS.get(category, f'{category or "other"}_figure')


def _qualifiers(record, before):
    out = []
    if re.search(r'\bestimat', record, re.I):
        out.append('company estimate' if re.search(r'company estimate', record, re.I) else 'estimate')
    tail = before[-24:].lower()
    if re.search(r'\b(?:roughly|about|approximately|around|nearly)\s*$', tail) or re.match(r'(?:about|roughly|around) half', before.lower()):
        out.append('approximate')
    if re.search(r'\b(?:under|below|less than)\s*$', tail):
        out.append('upper bound')
    if re.search(r'\b(?:over|more than|at least)\s*$', tail):
        out.append('lower bound')
    if re.search(r'\baverag', before, re.I):
        out.append('average')
    return out


def _sentences(text):
    return [s for s in re.split(r'(?<=[.!?])\s+(?=[A-Z])', text.strip()) if s]


def _source(statement, recorded):
    if not recorded:
        return dict(status='not_recorded')
    if statement['stated_source']:
        return dict(status='stated', text=statement['stated_source'])
    return dict(status='none_stated')


def _record_facts(statement, recorded):
    """Facts from one record, sentence by sentence; a relative period ("the same quarter") takes the period of an
    earlier sentence of the same record when that one names it, and stays unresolved otherwise."""
    facts, previous = [], None
    for sentence in _sentences(statement['text']):
        period = _find_period(sentence)
        if period and period['type'] == 'relative':
            if previous and previous['type'] == 'span' and (period['unit'] != 'quarter' or previous['months'] == 3):
                period = dict(previous, text=f'{previous["text"]}, stated as "{period["text"]}"', resolved_from=previous['text'])
            else:
                period = dict(period, resolved=False)
        figs = _record_figures(sentence)
        label = sentence.split(':', 1)[0] if ':' in sentence[:60] else ''
        for i, (value, kind, raw, start, end) in enumerate(figs):
            lo = figs[i - 1][4] if i else 0
            hi = figs[i + 1][3] if i + 1 < len(figs) else len(sentence)
            before, after = sentence[lo:start], sentence[end:hi]
            if label and start < len(label):
                label_here = ''
            else:
                label_here = label
            noun = _noun(after) if kind == 'num' and not raw.startswith('$') else ''
            metric = _metric(kind, raw, before, after, label_here, noun, statement['category'])
            # Where the record's words name no metric, the metric comes from extraction's category label only.
            named = metric in dict(_METRIC_RULES) and re.search(dict(_METRIC_RULES)[metric],
                                                                f'{label_here} {before} # {after}'.lower())
            named = named or (noun in _COUNT_METRICS and metric == _COUNT_METRICS[noun]) or metric == 'team_experience'
            if statement['category'].lower() == 'targets' or _TARGET_CUE.search(sentence) or (period and period['type'] == 'by'):
                fact_kind = 'target'
            elif metric in _PLAN_METRICS:
                fact_kind = 'plan'
            else:
                fact_kind = 'actual'
            facts.append(dict(
                metric=metric, value=round(value, 6), value_text=raw, unit=_unit(kind, raw, before, after, noun),
                metric_basis='deck words' if named else 'extraction category',
                period=period, kind=fact_kind, qualifiers=_qualifiers(sentence, before),
                detail=re.sub(r'^(?:of the round )?(?:will )?go(?:es)? to ', '', re.split(r'[,;]', after.strip(' :%'), maxsplit=1)[0].strip())
                if metric == 'use_of_funds' else '',
                slides=statement['pages'], records=[statement['id']], quote=statement['text'],
                stated_source=_source(statement, recorded)))
        if period and period['type'] in ('span', 'fiscal_year', 'year'):
            previous = period
    return facts


def _norm(text):
    return re.sub(r'\s+', ' ', text).strip().lower().rstrip('.')


def _check_for(fact, claims, results):
    """The check recorded for a fact: a claim states the same figure in the same words. No claim: unchecked. A claim
    with no result: the check never ran. Otherwise the recorded state and its outcome."""
    quotes = [_norm(fact['quote'])]
    for claim in claims:
        if claim['value'] is None or abs(claim['value'] - fact['value']) > max(abs(fact['value']) * 0.005, 1e-9):
            continue
        sentence = _norm(claim['sentence'])
        if not any(sentence and (sentence in q or q in sentence) for q in quotes):
            continue
        result = results.get(claim['id'])
        if result is None:
            return dict(status='not_run', claim=claim['id'])
        state, reason = result['state'], result['reason']
        outcome = ('corroborated' if state == 'verified' else 'conflicting' if state == 'contradicted'
                   else 'source_unavailable' if reason == 'source_unavailable' else 'inconclusive')
        return dict(status='checked', claim=claim['id'], state=state, reason=reason, outcome=outcome)
    return dict(status='unchecked')


def _merge(facts):
    """One fact per figure: the same metric, value, unit and kind stated by two records is one fact citing both,
    with the resolved period when only one record resolves it."""
    merged = []
    for fact in facts:
        twin = next((m for m in merged if (m['metric'], m['value'], m['unit'], m['kind']) ==
                     (fact['metric'], fact['value'], fact['unit'], fact['kind'])
                     and _same_period(m['period'], fact['period'])), None)
        if twin is None:
            merged.append(fact)
            continue
        twin['records'] = sorted(set(twin['records'] + fact['records']))
        twin['slides'] = sorted(set(twin['slides'] + fact['slides']))
        if _resolved(fact['period']) and not _resolved(twin['period']):
            twin['period'] = fact['period']
        if twin['stated_source']['status'] != 'stated' and fact['stated_source']['status'] == 'stated':
            twin['stated_source'] = fact['stated_source']
    return merged


def _resolved(period):
    return bool(period) and period['type'] != 'relative'


def _same_period(a, b):
    if not _resolved(a) or not _resolved(b):
        return True
    strip = lambda p: {k: v for k, v in p.items() if k not in ('text', 'resolved_from')}
    return strip(a) == strip(b)


# ---------------------------------------------------------------------------------------------------------------
# Disclosure topics


TOPICS = [
    # id, label, metrics that cover it, deck vocabulary, needs a figure to count as stated
    ('revenue', 'Revenue', {'revenue', 'arr', 'mrr'}, r'revenue|\bARR\b|\bMRR\b', True),
    ('gross_margin', 'Gross margin', {'gross_margin'}, r'gross margin', True),
    ('net_loss', 'Net loss or profit', {'net_loss'}, r'net loss|net income|\bprofit|EBITDA', True),
    ('cash', 'Cash balance', {'cash'}, r'\bcash\b', True),
    ('burn', 'Burn rate', {'burn'}, r'\bburn\b', True),
    ('runway', 'Runway', {'runway'}, r'\brunway\b', True),
    ('customers', 'Customer count', {'customers'}, r'\bcustomers?\b|\bclients?\b|paid plans', True),
    ('retention', 'Retention or churn', {'nrr', 'churn'}, r'churn|retention|cohort', True),
    ('cac', 'Customer acquisition cost', {'cac'}, r'\bCAC\b|acquisition cost|payback', True),
    ('pricing', 'Pricing', {'price', 'commission', 'setup_fee'}, r'\bpric|subscription|commission|\bfees?\b', True),
    ('raise_amount', 'Amount being raised', {'raise'}, r'\braising\b|\bseeking\b|\bround\b', True),
    ('valuation', 'Valuation or terms', {'valuation'}, r'valuation|pre-money|post-money|\bcap\b', True),
    ('use_of_funds', 'Use of funds', {'use_of_funds'}, r'use of funds|will go to|allocat', True),
    ('market_size', 'Market size', {'market_size', 'serviceable_market'}, r'\bmarket\b', True),
    # "seed" alone names the round being raised ("Seed Deck", "raising a seed round"), not capital raised before it.
    ('prior_funding', 'Capital raised to date', {'prior_funding'}, r'pre-seed|\bangels?\b|\braised\b|\bclosed\b|\bled by\b',
     True),
    ('headcount', 'Headcount', {'employees'}, r'\bemployees?\b|\bfull[- ]time\b|\bheadcount\b|\bemploy\b', True),
    ('concentration', 'Customer concentration', {'largest_customer_share'}, r'largest customer|concentration', True),
    ('founders', 'Founders and leadership', set(), r'\b(?:CEO|CTO|COO|CFO|founder|co-founder|head of)\b', False),
]
_FOOTER = re.compile(r'^Slide \d+$|\bSlide \d+\s*$', re.I)


def _running_lines(deck_text):
    """Lines printed on most pages (a running footer or header): on at least three pages and at least half of them."""
    pages, page = {}, None
    for raw in deck_text.splitlines():
        m = re.match(r'\[\[zelda:page (\d+)\]\]', raw.strip())
        if m:
            page = int(m.group(1))
        elif raw.strip():
            pages.setdefault(raw.strip(), set()).add(page)
    total = len({p for found in pages.values() for p in found})
    return {line for line, found in pages.items() if len(found) >= 3 and len(found) * 2 >= total}


def deck_lines(deck_text):
    """(page, line) for the deck's text layer, footers left out. Wrapped lines are rejoined on their page."""
    out, page = [], None
    running = _running_lines(deck_text)
    for raw in deck_text.splitlines():
        m = re.match(r'\[\[zelda:page (\d+)\]\]', raw.strip())
        if m:
            page = int(m.group(1))
            continue
        line = raw.strip()
        if not line or line in running or _FOOTER.search(line):
            continue
        if out and out[-1][0] == page and not re.search(r'[.:!?]$', out[-1][1]) and line[:1].islower():
            out[-1] = (page, f'{out[-1][1]} {line}')
        else:
            out.append((page, line))
    return out


def _has_figure(line):
    return any(f.kind != 'year' for f in find_figures(line)) or bool(
        re.search(r'\b(?:one|two|three|four|five|six|seven|eight|nine|ten|half)\s+[\w-]+', line, re.I))


def _gaps(facts, statements, record_texts, lines):
    covered = {}
    for fact in facts:
        if fact['kind'] != 'target':
            for topic in TOPICS:
                if fact['metric'] in topic[2]:
                    covered.setdefault(topic[0], []).append(fact['id'])
    absent_said = {}
    for st in statements:
        for topic in TOPICS:
            if st['kind'] == 'disclosed_absence' and re.search(topic[3], st['text'], re.I):
                absent_said.setdefault(topic[0], st)
    for record_id, text in record_texts:
        for topic in TOPICS:
            if not topic[4] and not _ABSENCE.search(text) and re.search(topic[3], text):
                covered.setdefault(topic[0], []).append(record_id)
    gaps = []
    for tid, label, _metrics, vocab, quantitative in TOPICS:
        if tid in covered:
            continue
        gap = dict(topic=tid, label=label)
        mentions = [(p, ln) for p, ln in lines if re.search(vocab, ln, re.I if tid != 'founders' else 0)]
        stated = [(p, ln) for p, ln in mentions if _has_figure(ln)] if quantitative else mentions
        if tid in absent_said:
            st = absent_said[tid]
            gap.update(status='confirmed', basis='the deck says it is not included', slides=st['slides'],
                       evidence=st['text'])
        elif not stated:
            gap.update(status='not_found', basis=('the deck text names it without a figure' if mentions
                                                   else 'the deck text does not mention it'),
                       slides=sorted({p for p, _ in mentions if p}), evidence='; '.join(ln for _, ln in mentions[:3]))
        else:
            gap.update(status='unknown', basis='the deck text mentions it with a figure; no record covers it',
                       slides=sorted({p for p, _ in stated if p}), evidence='; '.join(ln for _, ln in stated[:3]))
        gaps.append(gap)
    return gaps


def _tokens(text):
    return {w.strip('.,:;()"“”') for w in re.findall(r"[\w$%][\w$%,.'’-]*", text.lower())} - {''}


def _content(line):
    return [w for w in _tokens(line) if len(w) > 2 or any(c.isdigit() for c in w)]


# Statement kinds from the record's own category: the deck's unquantified claim of interest, and a document the deck
# offers on request (an availability note, not a disclosure of its contents).
_STATEMENT_KINDS = {'Interest': 'interest_claim', 'Available on request': 'on_request'}


def _statement_kind(st):
    if _ABSENCE.search(st['text']):
        return 'disclosed_absence'
    return _STATEMENT_KINDS.get(st['category'], 'statement')


# A routine line: where the company is based, when it was founded or incorporated, or a line of the cover slide.
_ROUTINE = re.compile(r'^(?:based\s+in|headquarter(?:s|ed)|hq\b|founded|incorporated|we\s+started\s+in)|'
                      r'\b(?:founded|incorporated)\s+(?:in\s+)?(?:\w+\s+)?(?:19|20)\d{2}\b', re.I)


def uncovered_lines(lines, record_texts):
    """Deck text lines no record holds (most of a line's words in no single record). The first line of each page is
    its title and is left out, as are lines of fewer than three content words."""
    records = [_tokens(t) for t in record_texts]
    out, seen = [], set()
    first = min((page for page, _ in lines), default=None)
    for page, line in lines:
        if page not in seen:
            seen.add(page)
            continue
        words = _content(line)
        if len(words) < 3:
            continue
        if any(sum(w in r for w in words) >= 0.6 * len(words) for r in records):
            continue
        out.append(dict(slide=page, line=line, routine=bool(page == first or _ROUTINE.search(line))))
    return out


# ---------------------------------------------------------------------------------------------------------------
# Calculations


def _months_between(a, b):
    ya, ma = map(int, a[:7].split('-'))
    yb, mb = map(int, b[:7].split('-'))
    return (yb - ya) * 12 + (mb - ma)


def _money(value):
    if value >= 1e6:
        return f'${value / 1e6:,.2f}'.rstrip('0').rstrip('.') + ' million'
    return f'${value:,.0f}'


_LABELS = {'arr': 'ARR', 'mrr': 'MRR', 'nrr': 'net revenue retention', 'net_loss': 'net loss', 'gross_margin': 'gross margin',
           'students_served': 'students served', 'tutors_active': 'active tutors', 'use_of_funds': 'use of funds',
           'prior_funding': 'capital raised', 'market_size': 'market size', 'setup_fee': 'setup fee'}


def label(f):
    return _LABELS.get(f['metric'], f['metric'].replace('_', ' '))


def _amount(f):
    unit = f['unit']
    if unit.startswith(('USD', 'percent')):
        return f['value_text'] + (f' {unit[4:]}' if unit.startswith('USD per') else '')
    return f'{f["value_text"]} {unit}'


def _stated(f):
    return f'{_amount(f)} ({period_text(f["period"])})' if f['period'] else _amount(f)


def _calc(relation, inputs, status, **fields):
    return dict(relation=relation, inputs=[f['id'] for f in inputs], status=status, **fields)


def _calculations(facts):
    by = {}
    for f in facts:
        by.setdefault((f['metric'], f['kind']), []).append(f)
    get = lambda metric, kind='actual': by.get((metric, kind), [])
    out = []

    # Same metric, two periods: a change only between equal, non-overlapping, fully stated spans.
    for metric in ('revenue', 'bookings', 'net_loss', 'gross_margin'):
        series = [f for f in get(metric) if f['unit'] == get(metric)[0]['unit']]
        for a, b in zip(series, series[1:]):
            pa, pb = a['period'], b['period']
            spans = all(p and p['type'] in ('span', 'year') for p in (pa, pb))
            if spans and pa.get('months') == pb.get('months') and pa['text'] != pb['text']:
                change = (b['value'] - a['value']) / a['value'] * 100 if a['value'] else None
                out.append(_calc('period_change', [a, b], 'computed', value=round(change, 1), unit='percent',
                                 basis=f'{_stated(b)} vs {_stated(a)}: equal {pa["months"]}-month periods'))
            else:
                why = ('the periods differ in length' if spans else 'a period is not fully stated')
                out.append(_calc('period_change', [a, b], 'question', reason=why,
                                 question=f'The deck states {metric.replace("_", " ")} of {_stated(a)} and {_stated(b)}. '
                                          f'What {metric.replace("_", " ")} does the company report for comparable periods?'))

    # A monthly run-rate annualised: the same run-rate, as of the same date. Not revenue earned.
    for m in get('mrr'):
        if m['period'] and m['period']['type'] == 'point':
            out.append(_calc('annualized_run_rate', [m], 'computed', value=m['value'] * 12, unit='USD per year',
                             basis=f'MRR {_stated(m)} x 12; an annualised run-rate, not revenue earned or stated ARR'))

    # Runway: cash at a date over an average monthly burn for a period ending at that date.
    for cash in get('cash'):
        for burn in get('burn'):
            pc, pb = cash['period'], burn['period']
            aligned = (pc and pb and pc['type'] == 'point' and pb['type'] == 'span' and 'average' in burn['qualifiers']
                       and burn['unit'] == 'USD per month' and pb['end'] == pc['date'][:7])
            if aligned:
                out.append(_calc('runway_months', [cash, burn], 'computed', value=round(cash['value'] / burn['value'], 1),
                                 unit='months',
                                 basis=f'cash {_stated(cash)} / average monthly burn {_stated(burn)}; months from '
                                       f'{pc["text"][6:]}, if burn stays at that average'))
            else:
                out.append(_calc('runway_months', [cash, burn], 'question', reason='cash date and burn period do not align',
                                 question=f'The deck states cash of {_stated(cash)} and burn of {_stated(burn)}. '
                                          'What are cash and monthly burn as of the same date?'))

    # Recurring revenue and list price: the records never establish that revenue is list price times units.
    for rr in get('arr') + get('mrr'):
        for price in get('price'):
            units = [f for f in get('customers') + get('sites')
                     if price['unit'].split(' per ')[1:2] and f['unit'].rstrip('s') in price['unit']] or get('customers')
            stated = ', '.join(f'{f["value_text"]} {f["unit"]}' for f in units)
            out.append(_calc('implied_units', [rr, price] + units, 'question',
                             reason='the records do not establish that recurring revenue is list price times units',
                             question=f'How do {rr["metric"].upper()} of {_stated(rr)}, the stated price of '
                                      f'{price["value_text"]} {price["unit"][4:]}'
                                      + (f' and the stated {stated}' if stated else '') + ' reconcile?'))

    # Run-rate vs period revenue: different measures, never combined.
    for rr in get('arr') + get('mrr'):
        spans = [f for f in get('revenue') if f['period'] and f['period']['type'] in ('span', 'year', 'fiscal_year')]
        if spans:
            latest = spans[-1]
            out.append(_calc('run_rate_vs_period', [rr, latest], 'question',
                             reason='a run-rate and revenue earned over a period are different measures',
                             question=f'How does {rr["metric"].upper()} of {_stated(rr)} relate to revenue of '
                                      f'{_stated(latest)}?'))

    # Revenue vs bookings: the records do not establish how recognised revenue relates to bookings.
    for bookings in get('bookings'):
        same_period = [r for r in get('revenue') if _resolved(r['period']) and bookings['period']
                       and _same_period(bookings['period'], r['period'])]
        for rev in same_period or get('revenue')[-1:]:
            rate = get('commission')
            same = bookings['period'] and rev['period'] and _same_period(bookings['period'], rev['period']) \
                and _resolved(rev['period'])
            out.append(_calc('revenue_to_bookings', [bookings, rev] + rate, 'question',
                             reason=('the records do not establish that revenue is the commission on bookings' if same
                                     else 'bookings and revenue cover different periods'),
                             question=f'The deck states gross bookings of {_stated(bookings)} and revenue of {_stated(rev)}'
                                      + (f', and a commission of {rate[0]["value_text"]}' if rate else '')
                                      + '. How does recognised revenue relate to bookings'
                                      + (' and the commission rate?' if rate else '?')))

    # Use of funds: percentages of the stated raise, both plans for the same round.
    raises = get('raise', 'plan')
    for alloc in get('use_of_funds', 'plan'):
        if len(raises) == 1 and alloc['unit'].startswith('percent'):
            r = raises[0]
            approx = 'about ' if 'approximate' in alloc['qualifiers'] else ''
            out.append(_calc('allocation', [alloc, r], 'computed', value=round(r['value'] * alloc['value'] / 100, 2),
                             unit='USD', basis=f'{approx}{re.sub(r"(?i)^(?:about|roughly|around) ", "", alloc["value_text"])}'
                                               f' of the {r["value_text"]} raise'
                                               + (f' ({alloc["detail"]})' if alloc['detail'] else '')))

    # A target is never combined with an actual: what would connect them is a plan, asked for.
    for (metric, kind), targets in sorted(by.items()):
        if kind != 'target':
            continue
        for t in targets:
            actual = [f for f in get(metric) if f['unit'] == t['unit']]
            if actual:
                out.append(_calc('target_vs_actual', [t, actual[-1]], 'question',
                                 reason='a target is not an actual; the plan connecting them is not in the records',
                                 question=(f'What plan connects the target of {_stated(t)} with the stated '
                                           f'{_stated(actual[-1])}?' if not t['unit'].startswith(('USD', 'percent')) else
                                           f'What plan connects the {label(t)} target of {_stated(t)} with the stated '
                                           f'{label(actual[-1])} of {_stated(actual[-1])}?')))
    for i, c in enumerate(out, 1):
        c['id'] = f'K{i:02d}'
    return out


# ---------------------------------------------------------------------------------------------------------------
# The ledger


def build(snapshot):
    recorded = snapshot.get('stated_source_recorded', False)
    raw_facts, statements = [], []
    for st in snapshot['statements']:
        facts = _record_facts(st, recorded)
        raw_facts.extend(facts)
        if not facts:
            statements.append(dict(id=f'R{st["id"]}', category=st['category'], text=st['text'], slides=st['pages'],
                                   kind=_statement_kind(st),
                                   stated_source=_source(st, recorded)))
    facts = _merge(raw_facts)
    results = {c['claim_id']: c for c in snapshot.get('checks', [])}
    for f in facts:
        f['check'] = _check_for(f, snapshot.get('claims', []), results)
    facts.sort(key=lambda f: (min(f['slides'] or [0]), f['records'][0]))
    for i, f in enumerate(facts, 1):
        f['id'] = f'F{i:02d}'

    lines = deck_lines(snapshot.get('deck_text', ''))
    ledger = dict(
        version=VERSION, order=snapshot['order'],
        records=dict(statements=len(snapshot['statements']), claims=len(snapshot.get('claims', [])),
                     checks=len(snapshot.get('checks', [])), check_engine=snapshot.get('check_engine'),
                     stated_source_recorded=recorded),
        uncovered_lines=uncovered_lines(lines, [f'{st["text"]} {st["stated_source"] or ""}' for st in snapshot['statements']]),
        facts=facts, statements=statements, gaps=_gaps(facts, statements, [(f'R{st["id"]}', st['text']) for st in snapshot['statements']], lines),
        calculations=_calculations(facts))
    return ledger


def dumps(ledger):
    """Canonical JSON: sorted keys, fixed separators, so identical inputs give identical bytes."""
    return json.dumps(ledger, sort_keys=True, ensure_ascii=False, indent=1) + '\n'
