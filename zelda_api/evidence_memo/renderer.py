"""Evidence renderer: the evidence-bearing sections of an IC Memo, written from the fact ledger alone.

Rendered from the ledger: Financial Analysis, Supported Points (source attribution), Open Concerns (disclosure gaps
and extraction failures), What Would Change the Picture, the Disclosed and Missing lines of the three scenarios, Zelda
Advantage (verification outcomes) and Questions for Management (premises from the ledger only).

`refs` maps a statement record id to its citation (`s(records)`, `group(refs)`) and a claim id to its (ref, category)
(`by_claim`). Every figure and quote comes from a record; a record with no citation cannot be quoted. No model calls,
no network, no writes. Standard library only.
"""
import re

from . import ledger as L

RENDERED = ('Financial Analysis', 'Supported Points', 'Open Concerns', 'What Would Change the Picture', 'Upside Scenario',
            'Base Scenario', 'Downside Scenario', 'Zelda Advantage', 'Questions for Management')

_OUTCOME = {
    'corroborated': 'corroborated by a public source',
    'conflicting': 'conflicted with a public source',
    'source_unavailable': 'not concluded, because the public source could not be reached',
    'inconclusive': 'no external evidence was found, so no conclusion could be drawn',
}
# How a check is named, by the claim category it ran under: the name must say what was checked.
_CHECK_NOUN = {'customers': 'customer count', 'employees': 'employee count', 'funding_raised': 'funding raised',
               'market_size': 'market size'}
_FIN_GROUPS = [
    ('Recurring revenue', ('arr', 'mrr')),
    ('Revenue', ('revenue',)),
    ('Bookings', ('bookings',)),
    ('Gross margin', ('gross_margin',)),
    ('Net loss', ('net_loss',)),
    ('Cash and burn', ('cash', 'burn')),
    ('Customers', ('customers',)),
    ('Sites', ('sites',)),
    ('Students served', ('students_served',)),
    ('Contracts', ('contracts',)),
    ('Pilots', ('pilots',)),
    ('Active tutors', ('tutors_active',)),
    ('Retention', ('nrr', 'churn')),
    ('Pricing and unit cost', ('price', 'setup_fee', 'commission', 'hardware_cost')),
    ('Capital raised to date', ('prior_funding',)),
    ('Current raise', ('raise',)),
    ('Use of funds', ('use_of_funds',)),
]
_FIN_TOPICS = ('revenue', 'gross_margin', 'net_loss', 'cash', 'burn', 'runway', 'valuation')
_GAP_ORDER = ('cash', 'burn', 'runway', 'revenue', 'net_loss', 'gross_margin', 'retention', 'cac', 'customers',
              'pricing', 'raise_amount', 'valuation', 'use_of_funds', 'market_size', 'prior_funding', 'headcount',
              'concentration', 'founders')
_MAX_GAP_QUESTIONS = 5
_GAP_NOUNS = {'revenue': 'revenue figure', 'net_loss': 'net loss or profit figure', 'retention': 'retention or churn figure',
              'valuation': 'valuation', 'raise_amount': 'amount being raised', 'concentration': 'customer concentration figure',
              'founders': 'leadership', 'customers': 'customer count', 'market_size': 'market size estimate'}
# Counts that are not customers, reported as their own measures when no customer count is found.
_RELATED_COUNTS = ('students_served', 'contracts', 'pilots', 'tutors_active', 'sites')
_GAP_QUESTIONS = {
    'cash': 'What are the current cash balance and average monthly burn, and as of what date?',
    'revenue': 'What revenue has the company earned, and for which periods?',
    'net_loss': 'What was the net loss for the most recent full period?',
    'gross_margin': 'What is the gross margin, and for which period?',
    'retention': 'What are customer retention or churn figures, and over what period?',
    'cac': 'What does it cost to acquire a customer, and how is that measured?',
    'customers': 'How many customers pay for the product, if any?',
    'pricing': 'What are the product\'s prices and terms?',
    'raise_amount': 'How much is the company raising in this round?',
    'valuation': 'What valuation or instrument terms apply to the round?',
    'use_of_funds': 'How will the proceeds of the round be allocated?',
    'market_size': 'What market size estimate does the company use, and what is its source?',
    'prior_funding': 'How much capital has the company raised to date, and from whom?',
    'headcount': 'How many people does the company employ?',
    'concentration': 'What share of revenue comes from the largest customers?',
}


def _norm(text):
    return re.sub(r'\s+', ' ', (text or '').replace('“', '"').replace('”', '"')).strip().lower().rstrip('.')


def _sentences(text):
    """A record's sentences. A split needs two lower-case letters or digits before the full stop, so "Dr. Smith",
    "U.S. market" and "$4.0 million" stay whole."""
    return [s.strip() for s in re.split(r'(?<=[a-z0-9)%]{2}[.;])\s+(?=[A-Z])', text) if s.strip()]


_FINANCIAL_DOCUMENT = re.compile(r'\b(?:projections?|forecasts?|financials?|financial\s+(?:model|statements?)|models?)\b',
                                 re.I)


def _join(items, word='and'):
    items = list(items)
    if len(items) <= 1:
        return ''.join(items)
    return ', '.join(items[:-1]) + f' {word} ' + items[-1]


class Renderer:
    def __init__(self, led, snapshot, refs):
        self.led, self.snap = led, snapshot
        self.refs = refs
        self.facts = led['facts']
        self.records = {st['id']: st for st in snapshot['statements']}
        self.gaps = {g['topic']: g for g in led['gaps']}
        self.calcs = led['calculations']
        self.by_id = {f['id']: f for f in self.facts}

    # ---- small pieces --------------------------------------------------------------------------------------
    def metric(self, metric, kind=('actual', 'plan')):
        return [f for f in self.facts if f['metric'] == metric and f['kind'] in kind]

    def excerpt(self, record_id, fact=None):
        """The sentence of a record that carries the fact's figure; the whole record when it is one sentence."""
        text = self.records[record_id]['text']
        parts = _sentences(text)
        if fact is not None and len(parts) > 1:
            text = next((s for s in parts if fact['value_text'].lower() in s.lower()), text)
        return text.rstrip('.;')

    def quote(self, record_id, fact=None):
        """A quotation of a record (or of the sentence carrying the fact), citing every record that holds it."""
        st = self.records[record_id]
        text = self.excerpt(record_id, fact)
        holders = [r for r in (fact['records'] if fact else [record_id]) if _norm(text) in _norm(self.records[r]['text'])]
        source = f' (source stated in the deck: “{st["stated_source"]}”)' if st.get('stated_source') else ''
        return f'“{text}”{source} {self.refs.group(self.refs.s(holders or [record_id]))}'

    def statements_of(self, kind):
        return [s for s in self.led['statements'] if s['kind'] == kind]

    def record_of(self, statement):
        return int(statement['id'][1:])

    def interest_sentence(self, lead='The company also claims, without figures,'):
        claims = self.statements_of('interest_claim')
        if not claims:
            return ''
        return f'{lead} {_join(self.quote(self.record_of(s)) for s in claims)}.'

    def on_request_sentences(self, financial=True):
        notes = [s for s in self.statements_of('on_request') if bool(_FINANCIAL_DOCUMENT.search(s['text'])) == financial]
        return [f'The deck states {self.quote(self.record_of(s))}. No figure from the documents offered was found in '
                'the extracted statements or the deck\'s text.' for s in notes]

    def phrase(self, f):
        """How a figure is named in prose: "23 sites", "45% for engineering", "gross margin of 71%"."""
        value = f['value_text'][:1].lower() + f['value_text'][1:] if f['value_text'][:1].isalpha() else f['value_text']
        if f['metric'] == 'use_of_funds':
            return value + (f' for {f["detail"]}' if f['detail'] else '')
        if not f['unit'].startswith(('USD', 'percent')):
            return f'{value} {f["unit"]}'
        return f'{L.label(f)} of {f["value_text"]}'

    def check_name(self, f):
        ref, category = self.refs.by_claim[f['check']['claim']]
        noun = _CHECK_NOUN.get(category) or {'arr': 'ARR', 'mrr': 'MRR'}.get(f['metric'], category.replace('_', ' '))
        return f'{noun} of {f["value_text"]} [{ref}]'

    def check_sentences(self, facts):
        """One sentence per recorded outcome, naming each check; then the figures no check covered."""
        out, by_outcome = [], {}
        for f in facts:
            if f['check']['status'] == 'checked':
                by_outcome.setdefault(f['check']['outcome'], []).append(self.check_name(f))
            elif f['check']['status'] == 'not_run':
                ref, _ = self.refs.by_claim[f['check']['claim']]
                # A check with no recorded result never ran: it found nothing and concluded nothing.
                out.append(f'No check result is recorded for {self.phrase(f)} [{ref}]; it is reported as the company\'s '
                           'own statement.')
        for outcome, names in by_outcome.items():
            names = list(dict.fromkeys(names))
            verb = 'was' if len(names) == 1 else 'were'
            out.insert(0, f'{_join(names)[:1].upper()}{_join(names)[1:]} {verb} checked against public sources: '
                          f'{_OUTCOME[outcome]}.')
        unchecked = list(dict.fromkeys(self.phrase(f) for f in facts
                                       if f['check']['status'] == 'unchecked' and f['kind'] != 'target'))
        if unchecked:
            text = _join(unchecked)
            out.append(f'{text[:1].upper()}{text[1:]}: not checked against public sources.')
        return out

    def statements_for(self, facts, quoted):
        """Quote each record once; a record quoted in an earlier group is referred to by its reference."""
        out, here = [], set()
        for f in facts:
            group_metrics = {x['metric'] for x in facts}
            own = [r for r in f['records'] if all(g['metric'] in group_metrics
                                                  for g in self.facts if r in g['records'])] or f['records']
            record = own[0]
            if record in here:
                continue
            if record in quoted:
                if all(r in quoted for r in f['records']):
                    out.append(f'The statement {self.refs.group(self.refs.s(f))} quoted above also gives {self.phrase(f)}.')
                continue
            quoted.add(record)
            here.add(record)
            out.append(f'The company states {self.quote(record, f)}.')
        return list(dict.fromkeys(out))

    def gap_label(self, topic):
        return _GAP_NOUNS.get(topic) or dict((t[0], t[1]) for t in L.TOPICS)[topic].lower()

    def gaps_where(self, topics, status=('not_found', 'confirmed', 'unknown')):
        skip = {'runway'} if self.runway() else set()
        return [self.gaps[t] for t in _GAP_ORDER if t in topics and t in self.gaps and self.gaps[t]['status'] in status
                and t not in skip]

    def runway(self):
        return next((c for c in self.calcs if c['relation'] == 'runway_months' and c['status'] == 'computed'), None)

    def cash_question(self):
        """The cash question, with the stated cash and burn as its premise when the deck gives both."""
        c = self.runway()
        if not c:
            return _GAP_QUESTIONS['cash']
        cash, burn = (self.by_id[i] for i in c['inputs'])
        refs = self.refs.s(cash) + self.refs.s(burn)
        return (f'The deck states cash of {cash["value_text"]} {cash["period"]["text"]} and an average monthly burn of '
                f'{burn["value_text"]} in {L.period_text(burn["period"])} {self.refs.group(refs)}. What are the cash balance '
                'and monthly burn now?')

    def not_found_sentence(self, gaps):
        plain = [g for g in gaps if g['status'] == 'not_found' and 'without a figure' not in g['basis']]
        if not plain:
            return ''
        labels = [self.gap_label(g['topic']) for g in plain]
        return f'No {_join(labels, "or")} was found in the extracted statements or the deck\'s text.'

    def confirmed_sentences(self, gaps):
        out = {}
        for g in gaps:
            if g['status'] == 'confirmed':
                st = next(s for s in self.led['statements'] if s['text'] == g['evidence'])
                out.setdefault(st['id'], (st, []))[1].append(self.gap_label(g['topic']))
        return [f'The deck states that it does not include the {_join(labels)}: {self.quote(int(st["id"][1:]))}.'
                for st, labels in out.values()]

    def named_without_figure(self, g):
        st = next((s for s in self.snap['statements'] if any(_norm(s['text']) in _norm(e) or _norm(e) in _norm(s['text'])
                                                               for e in g['evidence'].split('; ') if len(e) > 12)), None)
        cited = self.quote(st['id']) if st else f'“{g["evidence"].split("; ")[-1]}” (slide {g["slides"][-1]}, deck text)'
        if g['topic'] == 'market_size':
            return (f'The deck describes the market only qualitatively: {cited}; no specific market size estimate was '
                    'found in the extracted statements or the deck\'s text.')
        return (f'The deck mentions the {self.gap_label(g["topic"])} without a figure: {cited}; no figure for it was found '
                'in the extracted statements or the deck\'s text.')

    def uncovered_bullets(self):
        """One line per deck line no extracted statement holds: an extraction failure, worded as what the deck says."""
        lines = [u for u in self.led['uncovered_lines'] if not u.get('routine')]
        if not lines:
            return []
        # A bare one-digit count ("9") is too common to show that a line's figure was kept.
        kept = {f['value_text'] for f in self.facts if any(ch.isdigit() for ch in f['value_text'])
                and (sum(ch.isdigit() for ch in f['value_text']) >= 2 or re.search(r'[$%]', f['value_text']))}
        out = [f'Extraction kept no statement of {len(lines)} line{"s" if len(lines) > 1 else ""} in the deck\'s text; '
               'this report does not use them as evidence:']
        for u in lines:
            partial = any(re.search(rf'(?<![\d.,]){re.escape(v)}(?![\d,])', u['line']) for v in kept)
            out.append(f'  – Slide {u["slide"]} of the deck states “{u["line"].rstrip(".")}”'
                       + (' (only a figure from it was kept)' if partial else '') + '.')
        return out

    # ---- sections --------------------------------------------------------------------------------------------
    def financial_analysis(self):
        bullets, quoted = [], set()
        for title, metrics in _FIN_GROUPS:
            facts = [f for m in metrics for f in self.metric(m, ('actual', 'plan'))]
            if title == 'Pricing and unit cost':
                facts += [f for f in self.metric('hardware_cost', ('target',)) if f not in facts]
            if not facts:
                continue
            parts = self.statements_for(facts, quoted)
            if title == 'Revenue':
                parts += self.comparison_sentences()
            if title == 'Cash and burn':
                parts += self.runway_sentences()
            if title == 'Use of funds':
                parts += self.allocation_sentences()
            if any(f['kind'] == 'target' for f in facts):
                parts.append('A target is a goal the company states, not a result.')
            parts += self.check_sentences([f for f in facts if f['kind'] != 'target'])
            bullets.append(f'• {title}: ' + ' '.join(parts))
        targets = [f for f in self.facts if f['kind'] == 'target' and f['metric'] != 'hardware_cost']
        if targets:
            records = list(dict.fromkeys(f['records'][0] for f in targets))
            bullets.append('• Targets: The company states these targets, which are goals, not results: '
                           + '; '.join(self.quote(r) for r in records) + '.')
        notes = self.on_request_sentences()
        if notes:
            bullets.append('• Available on request: ' + ' '.join(notes))
        gaps = self.gaps_where(_FIN_TOPICS)
        line = ' '.join(x for x in [self.not_found_sentence(gaps)] + self.confirmed_sentences(gaps) if x)
        if line:
            bullets.append(f'• Not found: {line}')
        return '\n'.join(bullets)

    def comparison_sentences(self):
        out = []
        for c in self.calcs:
            if c['relation'] != 'period_change':
                continue
            a, b = (self.by_id[i] for i in c['inputs'])
            if c['status'] == 'computed':
                out.append(f'Calculated, not stated by the company: {L.label(b)} changed by {c["value"]}% between '
                           f'{L.period_text(a["period"])} and {L.period_text(b["period"])} {self.refs.group(self.refs.s(a) + self.refs.s(b))}'
                           f' ({c["basis"]}).')
            else:
                out.append(f'The {L.label(a)} figures cover {L.period_text(a["period"])} and {L.period_text(b["period"])}; '
                           f'{c["reason"]}, so no change between them is calculated.')
        return out

    def runway_sentences(self):
        out = []
        for c in self.calcs:
            if c['relation'] != 'runway_months':
                continue
            cash, burn = (self.by_id[i] for i in c['inputs'])
            if c['status'] == 'computed':
                date = cash['period']['text'].replace('as of ', '')
                gap = self.gaps.get('runway')
                if gap and gap['status'] == 'not_found':
                    out.append('No stated runway was found in the extracted statements or the deck\'s text.')
                out.append(f'Calculated, not stated by the company: cash of {cash["value_text"]} as of {date} '
                           f'{self.refs.group(self.refs.s(cash))} divided by the average monthly burn of {burn["value_text"]} in '
                           f'{L.period_text(burn["period"])} {self.refs.group(self.refs.s(burn))} gives about {c["value"]} months '
                           f'of runway from {date}, assuming burn stays at that average.')
            else:
                out.append(f'Runway is not calculated: {c["reason"]}.')
        return out

    def allocation_sentences(self):
        computed = [c for c in self.calcs if c['relation'] == 'allocation' and c['status'] == 'computed']
        if not computed:
            return []
        raise_fact = self.by_id[computed[0]['inputs'][1]]
        refs = sorted({r for c in computed for r in self.refs.s(self.by_id[c['inputs'][0]])} | set(self.refs.s(raise_fact)),
                      key=lambda x: int(x[1:]))
        parts = []
        for c in computed:
            alloc = self.by_id[c['inputs'][0]]
            approx = 'about ' if ('approximate' in alloc['qualifiers']
                                  or re.search(r'\b(?:about|approximately|roughly|around)\b', alloc['value_text'], re.I)) else ''
            parts.append(f'{approx}{L._money(c["value"])}' + (f' for {alloc["detail"]}' if alloc['detail'] else ''))
        return [f'Calculated, not stated by the company, from the stated shares of the {raise_fact["value_text"]} '
                f'being raised {self.refs.group(refs)}: {_join(parts)}, if the full amount is raised.']

    def supported_points(self):
        """Each slide's statements once: the sentence carrying each figure, cited to every record that holds it."""
        by_slide = {}
        for f in self.facts:
            slide = min(f['slides'] or [0])
            entry = by_slide.setdefault(slide, dict(quotes={}, target=False, extra=[]))
            entry['quotes'].setdefault(_norm(self.excerpt(f['records'][0], f)), self.quote(f['records'][0], f))
            entry['target'] |= f['kind'] == 'target'
        for kind, lead in (('interest_claim', 'The company also claims, without figures,'),
                           ('on_request', 'The deck also states')):
            for s in self.statements_of(kind):
                slide = min(s['slides'] or [0])
                by_slide.setdefault(slide, dict(quotes={}, target=False, extra=[]))['extra'].append((lead, s))
        out = []
        for slide in sorted(by_slide):
            entry, parts = by_slide[slide], []
            if entry['quotes']:
                parts.append(f'The company states {"; ".join(entry["quotes"].values())}.')
            for lead in dict.fromkeys(lead for lead, _ in entry['extra']):
                quotes = [self.quote(self.record_of(s)) for ld, s in entry['extra'] if ld == lead]
                if not entry['quotes']:
                    lead = lead.replace(' also', '')
                parts.append(f'{lead} {_join(quotes)}.')
            if entry['target']:
                parts.append('Targets among these are goals, not results.')
            out.append(f'• Slide {slide}: ' + ' '.join(parts))
        return '\n'.join(out)

    def open_concerns(self):
        bullets = []
        checked = [f for f in self.facts if f['check']['status'] != 'unchecked']
        if checked and {f['check'].get('outcome') for f in checked} == {'inconclusive'}:
            refs = sorted({self.refs.by_claim[f['check']['claim']][0] for f in checked}, key=lambda x: int(x[1:]))
            checks = 'the one check' if len(refs) == 1 else f'none of the {len(refs)} checks'
            bullets.append(f'No deck figure was corroborated: {checks} against public sources '
                           f'{self.refs.group(refs)} found {"no " if len(refs) == 1 else ""}external evidence '
                           f'({"it is" if len(refs) == 1 else "each is"} named under Zelda Advantage).')
        elif checked:
            bullets.append('No deck figure was corroborated. ' + ' '.join(self.check_sentences(checked)))
        interest = self.interest_sentence('The company claims, without figures,')
        if interest:
            bullets.append(interest + ' No figure supporting these claims was found in the extracted statements or the '
                           'deck\'s text.')
        gaps = self.gaps_where(_GAP_ORDER)
        bullets += self.confirmed_sentences(gaps)
        plain = self.not_found_sentence([g for g in gaps if g['topic'] != 'customers'])
        if plain:
            bullets.append(plain)
        for g in gaps:
            if g['status'] == 'not_found' and 'without a figure' in g['basis']:
                bullets.append(self.named_without_figure(g))
        if 'customers' in self.gaps and self.gaps['customers']['status'] == 'not_found':
            related = [f for m in _RELATED_COUNTS for f in self.metric(m, ('actual',))]
            sentence = 'No customer count was found in the extracted statements or the deck\'s text.'
            if related:
                parts = list(dict.fromkeys(f'{L.label(f)} {self.refs.group(self.refs.s(f))}' for f in related))
                sentence += (f' The deck\'s own measures are reported separately under Financial Analysis, each as '
                             f'stated: {_join(parts)}.')
            bullets.append(sentence)
        bullets += self.uncovered_bullets()
        for f in self.facts:
            if f['stated_source']['status'] == 'stated':
                record = f['records'][0]
                bullets.append(f'The deck attributes “{self.records[record]["text"].rstrip(".")}” '
                               f'{self.refs.group(self.refs.s([record]))} to “{f["stated_source"]["text"]}”; that source '
                               'was not checked.')
        labelled = [f for f in self.facts if f['metric_basis'] == 'extraction category'
                    and f['metric'] in ('market_size', 'revenue')]
        for f in labelled:
            bullets.append(f'The extracted statement {self.quote(f["records"][0])} does not name what it measures; it is '
                           f'read here as {L.label(f)} only because extraction filed it under '
                           f'“{self.records[f["records"][0]]["category"]}”.')
        return '\n'.join(b if b.startswith('  –') else f'• {b}' for b in dict.fromkeys(bullets))

    def what_would_change(self):
        out = []
        gaps = self.gaps_where(('cash', 'burn', 'runway', 'revenue', 'net_loss', 'gross_margin', 'retention'))
        plain = [self.gap_label(g['topic']) for g in gaps if g['status'] == 'not_found' and 'without' not in g['basis']]
        confirmed = [self.gap_label(g['topic']) for g in gaps if g['status'] == 'confirmed']
        if plain:
            out.append(f'The largest open items are figures not found in the extracted statements or the deck\'s text: '
                       f'{_join(plain)}.')
        if confirmed:
            out.append(f'The deck states that it does not include the {_join(confirmed)}; supplying them would fill the '
                       'largest open items.')
        revenue = self.metric('revenue') + self.metric('arr') + self.metric('mrr')
        if revenue:
            periods = list(dict.fromkeys(L.period_text(f['period']) for f in revenue))
            refs = sorted({r for f in revenue for r in self.refs.s(f)}, key=lambda x: int(x[1:]))
            out.append(f'Financial statements covering the stated periods ({"; ".join(periods)}) would allow the stated '
                       f'revenue figures {self.refs.group(refs)} to be checked.')
        checked = [f for f in self.facts if f['check']['status'] != 'unchecked']
        outcomes = {f['check'].get('outcome') for f in checked}
        if checked and outcomes == {'inconclusive'}:
            refs = sorted({self.refs.by_claim[f['check']['claim']][0] for f in checked}, key=lambda x: int(x[1:]))
            one = len(refs) == 1
            out.append(f'{"The one check" if one else f"All {len(refs)} checks"} against public sources '
                       f'{self.refs.group(refs)} found no external evidence, so no conclusion could be drawn; documents '
                       f'from the company would be needed to settle {"it" if one else "them"}.')
        else:
            out += self.check_sentences(checked)
        for s in self.statements_of('on_request'):
            if _FINANCIAL_DOCUMENT.search(s['text']):
                out.append(f'The deck states {self.quote(self.record_of(s))}; those documents, with their assumptions, '
                           'would show the company\'s own forecasts, though not the missing actual figures.')
        if [u for u in self.led['uncovered_lines'] if not u.get('routine')]:
            n = len([u for u in self.led['uncovered_lines'] if not u.get('routine')])
            out.append(f'The deck\'s text also states {n} line{"s" if n > 1 else ""} that extraction did not keep (listed '
                       'under Open Concerns); this report does not use them as evidence.')
        if not self.snap.get('checks'):
            out.append('No check against public sources was recorded for this deck.')
        return ' '.join(out)

    def scenario(self, which):
        actual = lambda metrics: [f for m in metrics for f in self.metric(m, ('actual',))]
        quoted = set()
        if which == 'Base Scenario':
            facts = actual(('arr', 'mrr', 'revenue', 'customers', 'gross_margin', 'pilots', 'students_served', 'contracts'))
            missing = self.gaps_where(('cash', 'burn', 'revenue', 'customers', 'gross_margin', 'net_loss'))
            question = next((c for c in self.calcs if c['status'] == 'question'
                             and c['relation'] in ('period_change', 'run_rate_vs_period', 'revenue_to_bookings',
                                                   'implied_units')), None)
        elif which == 'Upside Scenario':
            facts = [f for f in self.facts if f['kind'] == 'target'] + actual(('nrr',)) + \
                [f for f in self.facts if f['metric'] in ('raise', 'use_of_funds')]
            missing = self.gaps_where(('retention', 'cac', 'use_of_funds', 'raise_amount'))
            question = next((c for c in self.calcs if c['relation'] == 'target_vs_actual'), None)
        else:
            facts = actual(('net_loss', 'burn', 'cash', 'churn'))
            missing = self.gaps_where(('cash', 'burn', 'runway', 'net_loss', 'retention', 'concentration'))
            question = next((c for c in self.calcs if c['relation'] == 'runway_months' and c['status'] == 'question'), None)
        parts = self.statements_for(facts, quoted)
        if which == 'Base Scenario' and self.interest_sentence():
            parts.append(self.interest_sentence('The company claims, without figures,' if not parts else
                                                'The company also claims, without figures,'))
        if which == 'Downside Scenario':
            parts += self.runway_sentences()
        if any(f['kind'] == 'target' for f in facts):
            parts.append('The targets are goals, not results.')
        parts += self.check_sentences([f for f in facts if f['kind'] != 'target'])
        disclosed = ' '.join(parts) or 'No extracted statement bears on this scenario.'
        missing_parts = [self.not_found_sentence(missing)] + self.confirmed_sentences(missing)
        if which == 'Upside Scenario' and any(f['kind'] == 'target' for f in facts):
            missing_parts.append('No plan connecting the stated targets with the stated figures was found in the extracted '
                                 'statements.')
        missing_text = ' '.join(x for x in missing_parts if x) or 'Nothing further was identified from the records.'
        ask = self.question_text(question) if question else self.gap_question(missing)
        if not ask and which == 'Downside Scenario' and self.runway():
            ask = self.cash_question()
        return f'Disclosed: {disclosed}\nMissing: {missing_text}' + (f'\nA reviewer could ask: {ask}' if ask else '')

    def question_text(self, c):
        refs = sorted({r for i in c['inputs'] for r in self.refs.s(self.by_id[i])}, key=lambda x: int(x[1:]))
        return f'{c["question"].rstrip("?")} {self.refs.group(refs)}?'.replace(' ?', '?')

    def gap_question(self, gaps):
        for g in gaps:
            topic = 'cash' if g['topic'] in ('cash', 'burn', 'runway') else g['topic']
            if topic == 'cash':
                return self.cash_question()
            if topic in _GAP_QUESTIONS:
                return _GAP_QUESTIONS[topic]
        return ''

    def zelda_advantage(self):
        checked = [f for f in self.facts if f['check']['status'] != 'unchecked']
        if not self.snap.get('claims'):
            return ('No claim from this deck was checked against public sources: extraction recorded no checkable claim. '
                    'Every figure in this report is the company\'s own statement.')
        names = list(dict.fromkeys(self.check_name(f) for f in checked if f['check']['status'] == 'checked'))
        if names:
            lines = [f'Zelda checked {len(names)} claim{"s" if len(names) != 1 else ""} from the deck against public '
                     f'sources: {_join(names)}.']
        else:
            lines = ['No check against public sources is recorded for the claims from this deck.']
        outcomes = {f['check']['outcome'] for f in checked if f['check']['status'] == 'checked'}
        if names and len(outcomes) == 1 and len(names) == len(checked):
            lines.append(f'For each, {_OUTCOME[outcomes.pop()]}.' if len(names) > 1
                         else f'Its outcome: {_OUTCOME[outcomes.pop()]}.')
        else:
            lines += self.check_sentences(checked)
        unchecked = sum(1 for f in self.facts if f['check']['status'] == 'unchecked' and f['kind'] != 'target')
        if unchecked == 1:
            lines.append('1 other deck figure was not checked against public sources and is reported as the company\'s '
                         'own statement.')
        elif unchecked:
            lines.append(f'{unchecked} other deck figures were not checked against public sources and are reported as '
                         'the company\'s own statements.')
        return ' '.join(lines)

    def questions(self):
        out = []
        for c in self.calcs:
            if c['status'] == 'question':
                out.append(self.question_text(c))
        for f in self.facts:
            if f['stated_source']['status'] == 'stated':
                out.append(f'The deck attributes the {f["value_text"]} figure {self.refs.group(self.refs.s(f))} to '
                           f'“{f["stated_source"]["text"]}”: how was it produced, and can the underlying data be shared?')
        claims = self.statements_of('interest_claim')
        if claims:
            out.append(f'The deck claims {_join(self.quote(self.record_of(s)) for s in claims)} without figures: what '
                       f'figures support {"these claims" if len(claims) > 1 else "this claim"}?')
        for s in self.statements_of('on_request'):
            out.append(f'The deck states {self.quote(self.record_of(s))}: can these be shared, with the assumptions behind '
                       'them?')
        seen = []
        for g in self.gaps_where(_GAP_ORDER, ('not_found', 'confirmed')):
            topic = 'cash' if g['topic'] in ('cash', 'burn', 'runway') else g['topic']
            if topic in _GAP_QUESTIONS and topic not in seen and len(seen) < _MAX_GAP_QUESTIONS:
                seen.append(topic)
                out.append(self.cash_question() if topic == 'cash' else _GAP_QUESTIONS[topic])
        checked = [f for f in self.facts if f['check']['status'] == 'checked']
        if checked:
            # Each check is named: a check citation must name what it checked.
            named = list(dict.fromkeys(self.check_name(f) for f in checked))
            out.append('Which documents support ' + _join(named) +
                       ((', which a public source could not confirm?' if len(named) == 1
                         else ', none of which a public source could confirm?')
                        if {f['check']['outcome'] for f in checked} == {'inconclusive'} else '?'))
        return '\n'.join(f'• {q}' for q in dict.fromkeys(out))

    def sections(self):
        return {
            'Financial Analysis': self.financial_analysis(),
            'Supported Points': self.supported_points(),
            'Open Concerns': self.open_concerns(),
            'What Would Change the Picture': self.what_would_change(),
            'Upside Scenario': self.scenario('Upside Scenario'),
            'Base Scenario': self.scenario('Base Scenario'),
            'Downside Scenario': self.scenario('Downside Scenario'),
            'Zelda Advantage': self.zelda_advantage(),
            'Questions for Management': self.questions(),
        }
