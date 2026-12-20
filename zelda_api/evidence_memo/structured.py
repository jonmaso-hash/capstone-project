"""Structured Executive Summary and Business Model (prototype), behind ZELDA_IC_MEMO_EVIDENCE_RENDERER (default off).

The model no longer writes these two sections as prose. Its reply selects, per section, the evidence records to
present (by their refs) and diligence topics from a closed list. Every sentence is then rendered here from records:

  - what the company states: a quotation of each selected record, with its stated source;
  - the status each record carries: an interest claim has no figure, a target is a goal and not a result, a checked
    claim has its recorded outcome, any other figure was not checked;
  - calculations from the ledger only (use-of-funds shares, runway, equal-period changes, an average of two stated
    totals), each labelled as calculated, with its inputs cited;
  - for each topic, the record that states it (a completed pilot, a growth driver, how revenue relates to bookings and
    a commission), or, where no record states it, a neutral sentence that the deck does not state it and a question.

A causal reading or a comparison the records do not state is therefore never asserted: it can only appear as a
question. `support_statuses` applies the same rule to the sections the model still writes: a status or relationship
word (completed, converted, launched, driven by, implies, consistent with, yield) needs a cited record that states it,
even when the sentence shares many other words with that record.

Replay of recorded replies (which predate the selection key) derives the selection from the recorded prose: its cited
refs, and topics from a closed cue list. The cues only choose topics; no text of the prose reaches the memo.

Standard library only: no Django import, no model call, no network, no write.
"""
import json
import re

from .renderer import _join

SECTIONS = ('executive_summary', 'business_model_analysis')
TOPICS = {
    'business_model': 'how the company makes money',
    'growth_driver': 'what drives growth',
    'revenue_basis': 'how revenue relates to bookings and a commission or take rate',
    'pilot_status': 'whether pilots are complete and what they produced',
    'customer_spread': 'how units (sites, seats, locations) are spread across customers',
    'unit_economics': 'customer acquisition cost, lifetime value and payback',
    'target_plan': 'what connects a stated target with the stated figures',
}

# The selection the model is asked to return (flag on only).
SELECTION_INSTRUCTION = (
    'In addition to those keys, return "evidence_selection": an object with the keys "executive_summary" and '
    '"business_model_analysis". Each holds "records", the refs of the evidence items (S or C refs, most important '
    'first, at most 8) that section should present, and "topics", a list chosen only from: '
    + ', '.join(f'"{k}" ({v})' for k, v in TOPICS.items())
    + '. Those two sections are written from the items you select: their figures, statuses and any calculation come '
      'from the items. A topic is answered from an item that states it, or asked as a question; never state a cause, '
      'driver, status or comparison that no item states.')

_REF = re.compile(r'\b([SC]\d+)\b')

# ---------------------------------------------------------------------------------------------------------------
# Statuses and relationships: what the prose asserts, and the wording a record must carry to state it.
_STATUS = (
    ('completion', r'\bcomplet(?:ed|es|ing|ion)\b|\bfinish(?:ed|es)\b|\bconclud(?:ed|es)\b',
     r'\bcomplet\w*|\bfinish\w*|\bconclud\w*|\bended\b'),
    ('conversion', r'\bconvert(?:ed|s|ing)\b|\bconversions?\b(?=\s+(?:of|to|rate))',
     r'\bconvert\w*|\bconversions?\b'),
    ('launch', r'\blaunched\b|\bwent\s+live\b|\bis\s+live\b', r'\blaunch\w*|\blive\b'),
    ('cause', r'\bdriven\s+by\b|\bdriv(?:e|es|ing)\s+(?:(?:its|the|their|that)\s+)?(?:growth|revenue|expansion|adoption|sales)\b|'
              r'\b(?:growth|revenue)\s+drivers?\b|\bbecause\b|\bdue\s+to\b|\bas\s+a\s+result\s+of\b|\bresults?\s+from\b',
     r'\bdriv\w+|\bcomes?\s+from\b|\bcame\s+from\b|\bbecause\b|\bdue\s+to\b|\bas\s+a\s+result\b|\bresults?\s+from\b'),
    ('implication', r'\bimpl(?:y|ies|ied|ying)\b|\bconsistent\s+with\b|\byields?\b',
     r'\bimpl(?:y|ies|ied|ying)\b|\bconsistent\s+with\b|\byields?\b'),
    # Who the product is for: a record that names a problem its customers have ("Independent dental practices lose
    # ...") does not state who the company sells to.
    ('customer', r'\b(?:target|intended|implied|ideal|primary|core)\s+(?:customers?|users?|buyers?|clients?)\b|'
                 r'\b(?:is|are)\s+(?:aimed|targeted)\s+at\b',
     r'\b(?:built|designed|made|software|platform|product|tool|app|service|detection|analytics)\s+for\b|'
     r'\bfor\s+(?:independent|mid-size|small|large|k-12|u\.s\.)\b|\bserv(?:e|es|ing)\b|\btarget(?:s|ing|ed)\b|'
     r'\b(?:our\s+)?customers?\s+(?:are|is|include)\b|\bsells?\s+to\b|\bsold\s+to\b'),
)
# A status the prose holds open is not asserted: "whether the pilots were completed", "does not state what drives".
_OPEN = re.compile(r'\b(?:whether|if|not|no|never|without|unclear|unknown|nor|neither|what|how|why)\b', re.I)
_SENTENCES = re.compile(r'(?<=[a-z0-9)%\]”"]{2}[.?!])\s+(?=[A-Z“"])')
_LEAD = re.compile(r'^(\s*(?:[-•]\s+|\d+\.\s+)?(?:[A-Z][^.:\[\]]{0,80}:\s+)?)')


# The result of an external check is not a status of the company: "nothing could be concluded", "no conclusion could
# be drawn", "due to no external evidence" (fresh round P10, Harborline team: the employee-count outcome was dropped).
_CHECK_RESULT = re.compile(
    r'\b(?:nothing|not|never)\s+(?:(?:could|can|was|were|has|had)\s+)?(?:been\s+|be\s+)?conclud(?:ed|e)\b|'
    r'\bno\s+conclusions?\b|'
    r'\b(?:due\s+to|because\s+(?:of\s+)?|as\s+a\s+result\s+of)\s*(?:the\s+)?(?:(?:absence|lack)\s+of\s+)?(?:no\s+)?'
    r'(?:external|independent|public)\s+(?:evidence|sources?|data)\b|'
    r'\bbecause\s+(?:no|the)\s+(?:external|independent|public)\s+(?:evidence|sources?|data)\b', re.I)


def _asserted_statuses(clause):
    out = []
    results = [m.span() for m in _CHECK_RESULT.finditer(clause)]
    for name, asserted, _ in _STATUS:
        for m in re.finditer(asserted, clause, re.I):
            if any(a <= m.start() < b for a, b in results):
                continue
            if not _OPEN.search(clause[max(0, m.start() - 60):m.start()]):
                out.append(name)
                break
    return out


def _stated_by(name, record_text):
    return bool(re.search(dict((n, s) for n, _, s in _STATUS)[name], record_text or '', re.I))


def unsupported_statuses(sentence, statements):
    """The status or relationship kinds the sentence asserts that none of its cited statement records states.

    `statements`: S ref -> record text. Only S refs are read: a check reference is rendered from its recorded result.
    A question asks; it asserts nothing."""
    if sentence.rstrip().endswith('?'):
        return []
    cited = [r for r in _REF.findall(sentence) if r in statements]
    if not cited:
        return []
    return [name for name in _asserted_statuses(sentence) if not any(_stated_by(name, statements[r]) for r in cited)]


_CLAUSES = re.compile(r';\s+')
_WORD = re.compile(r'[a-z][a-z\-]{3,}')
_PLAIN = {'that', 'this', 'with', 'from', 'company', 'states', 'stated', 'deck', 'their', 'which', 'have', 'been',
          'into', 'about', 'target', 'customer', 'customers', 'intended', 'implied', 'ideal', 'primary', 'core', 'user',
          'users', 'buyer', 'buyers', 'client', 'clients', 'were', 'completed', 'driven', 'implies', 'other'}


def _content(text):
    return {w.rstrip('s') for w in _WORD.findall((text or '').lower()) if w not in _PLAIN}


def _source_for(clause, kinds, statements):
    """For an uncited clause: the one record that states each asserted kind and names what the clause names (two or
    more shared content words), or None."""
    found = [ref for ref, text in statements.items()
             if all(_stated_by(k, text) for k in kinds) and len(_content(clause) & _content(text)) >= 2]
    return found[0] if len(found) == 1 else None


def support_statuses(text, statements, quote, checks=None):
    """Each clause (;-part of a sentence) asserting a status or relationship that no record it cites states is
    replaced by those records, quoted (`quote(ref)`), as a sentence of its own; the sentence's other clauses stay, so a
    supported point beside it ("the figures do not explain what drove that loss") is kept. A clause without its own
    reference is read against the sentence's references. An uncited sentence that asserts one is cited to the record
    that states it, or omitted. The list marker or heading the sentence opened with stays. A check the replaced clause
    cited keeps its recorded outcome (`checks`: C ref -> rendered outcome sentence), unless the section already states
    it (P11 Brindle 9bc9b204, [C3]). Returns (text, changes): ('status' | 'omitted' | 'cited', kinds, clause)."""
    checks = checks or {}
    changes, lines = [], []
    for line in (text or '').split('\n'):
        out = []
        for sentence in _SENTENCES.split(line):
            if sentence.rstrip().endswith('?'):
                out.append(sentence)
                continue
            lead = _LEAD.match(sentence).group(1) if not out else ''
            body = sentence[len(lead):]
            sentence_refs = [r for r in _REF.findall(sentence) if r in statements]
            uncited = not _REF.search(sentence)
            pieces, kept, edited = [], [], False
            for clause in _CLAUSES.split(body):
                kinds = _asserted_statuses(clause)
                own = [r for r in _REF.findall(clause) if r in statements]
                refs = own or sentence_refs
                if uncited and kinds:
                    source = _source_for(clause, kinds, statements)
                    if source:
                        cited = re.sub(r'([.!]?)\s*$', lambda m: f' [{source}]' + m.group(1), clause, count=1)
                        changes.append(('cited', ', '.join(kinds), cited.strip()))
                        kept.append(cited)
                    else:
                        changes.append(('omitted', ', '.join(kinds), clause.strip()))
                    edited = True
                    continue
                missing = [k for k in kinds if refs and not any(_stated_by(k, statements[r]) for r in refs)]
                if not missing:
                    kept.append(clause)
                    continue
                edited = True
                if kept:
                    pieces.append(('kept', kept))
                    kept = []
                if own:
                    changes.append(('status', ', '.join(missing), clause.strip()))
                    pieces.append(('quote', list(dict.fromkeys(own))))
                else:
                    changes.append(('omitted', ', '.join(missing), clause.strip()))
                checked = [r for r in dict.fromkeys(_REF.findall(clause))
                           if r in checks and checks[r] and checks[r] not in (text or '')]
                if checked:
                    pieces.append(('checks', checked))
            if not edited:
                out.append(sentence)
                continue
            if kept:
                pieces.append(('kept', kept))
            parts = []
            for kind, value in pieces:
                if kind == 'quote':
                    parts.append(f'The company states {_quotes(quote(r) for r in value)}.')
                elif kind == 'checks':
                    parts.append(' '.join(checks[r] for r in value))
                else:
                    joined = '; '.join(c.strip() for c in value).rstrip()
                    joined = joined[:1].upper() + joined[1:]
                    parts.append(joined if re.search(r'[.!]$', joined) else joined.rstrip('.') + '.')
            if parts:
                out.append(lead + ' '.join(parts))
        lines.append(' '.join(out))
    return '\n'.join(lines), changes


# ---------------------------------------------------------------------------------------------------------------
# Selection


def parse_selection(raw, known_refs):
    """The model's "evidence_selection", validated: section -> {'records': [...], 'topics': [...]}. A section with no
    known ref and no known topic is left out (the caller then derives it)."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return {}
    if not isinstance(raw, dict):
        return {}
    out = {}
    for section in SECTIONS:
        part = raw.get(section)
        if not isinstance(part, dict):
            continue
        records = [r.strip().strip('[]') for r in part.get('records') or [] if isinstance(r, str)]
        records = list(dict.fromkeys(r for r in records if r in known_refs))[:8]
        topics = list(dict.fromkeys(t for t in part.get('topics') or [] if isinstance(t, str) and t in TOPICS))
        if records or topics:
            out[section] = dict(records=records, topics=topics, source='model')
    return out


_TOPIC_CUES = (
    ('growth_driver', (r'\bgrowth\b|\bexpan(?:sion|ds?|ding)\b',)),
    ('revenue_basis', (r'\bbookings?\b', r'\brevenue\b')),
    ('pilot_status', (r'\bpilots?\b',)),
    ('customer_spread', (r'\bper\s+(?:site|customer|location)\b|\b(?:sites|locations|seats)\s+per\b|\baverage\b',
                         r'\bcustomers?\b|\bpractices?\b')),
    ('unit_economics', (r'acquisition\s+cost|lifetime\s+value|payback|unit\s+economics',)),
    ('target_plan', (r'\btargets?\b|\bgoals?\b',)),
)


def select_from_text(text, known_refs, section):
    """Replay of a reply without a selection: the refs the recorded prose cites, and topics from fixed cues."""
    records = list(dict.fromkeys(r for r in _REF.findall(text or '') if r in known_refs))[:8]
    topics = [name for name, cues in _TOPIC_CUES if all(re.search(c, text or '', re.I) for c in cues)]
    if section == 'business_model_analysis':
        topics = ['business_model'] + [t for t in topics if t != 'business_model']
    return dict(records=records, topics=topics, source='derived')


# ---------------------------------------------------------------------------------------------------------------
# Rendering

_GROWTH = re.compile(r'\bgrowth\b|\bgrow(?:s|n|ing)?\b|\bexpan(?:sion|ds?|ding)\b', re.I)
_DRIVER = re.compile(r'\bdriven\s+by\b|\bdriv(?:e|es|ing)\b|\bcomes?\s+from\b|\bbecause\b|\bdue\s+to\b|\bthrough\b', re.I)
_PILOT = re.compile(r'\bpilots?\b', re.I)
_PILOT_STATUS = re.compile(r'\bcomplet\w*|\bfinish\w*|\bconclud\w*|\bended\b|\bconvert\w*|\bresults?\b|\boutcomes?\b', re.I)
_SPREAD = re.compile(r'\bper\s+customer\b|\baverage\b|\beach\s+customer\b|\bmost\s+customers\b|\bmedian\b', re.I)
_MODEL_METRICS = ('price', 'setup_fee', 'commission')
# The figures whose check status is stated: money, rates, counts and market figures (not a product's own spec, such
# as "every 15 minutes").
_STATUS_METRICS = {'arr', 'mrr', 'revenue', 'bookings', 'gross_margin', 'net_loss', 'cash', 'burn', 'customers', 'sites',
                   'students_served', 'contracts', 'pilots', 'tutors_active', 'nrr', 'churn', 'price', 'setup_fee',
                   'commission', 'hardware_cost', 'prior_funding', 'raise', 'use_of_funds', 'market_size',
                   'serviceable_market', 'problem_statistic', 'employees', 'largest_customer_share', 'pilot_conversion'}


def _quotes(items):
    # One quoted record per ;-item, so a record's own wording ("(company estimate)") reads as that record's alone, not
    # as said of every record in a comma list.
    return '; '.join(items)


class Structured:
    def __init__(self, renderer, company=''):
        self.r = renderer
        self.company = company
        self.record_by_ref = {ref: rid for rid, ref in renderer.refs.by_record.items()}
        self.claim_by_ref = {ref: cid for cid, (ref, _) in renderer.refs.by_claim.items()}
        self.kinds = {int(s['id'][1:]): s['kind'] for s in renderer.led['statements']}

    # ---- records -------------------------------------------------------------------------------------------
    def records(self, refs):
        out = []
        for ref in refs:
            if ref in self.record_by_ref:
                out.append(self.record_by_ref[ref])
            elif ref in self.claim_by_ref:
                out += [f['records'][0] for f in self.r.facts if f['check'].get('claim') == self.claim_by_ref[ref]]
        return [r for r in dict.fromkeys(out) if r in self.r.records]

    def facts_of(self, rec):
        return [f for f in self.r.facts if rec in f['records']]

    def text(self, rec):
        return self.r.records[rec]['text']

    def ref(self, rec):
        return self.r.refs.group(self.r.refs.s([rec]))

    def all_records(self):
        return sorted(self.r.records)

    # ---- pieces --------------------------------------------------------------------------------------------
    def stated(self, recs):
        plain, interest, targets, notes, absent = [], [], [], [], []
        for rec in recs:
            kind, facts = self.kinds.get(rec), self.facts_of(rec)
            if kind == 'interest_claim':
                interest.append(rec)
            elif kind == 'disclosed_absence':
                absent.append(rec)
            elif kind == 'on_request':
                notes.append(rec)
            elif facts and all(f['kind'] == 'target' for f in facts):
                targets.append(rec)
            else:
                plain.append(rec)
        out = []
        if plain:
            out.append(f'The company states {_quotes(self.r.quote(x) for x in plain)}.')
        if interest:
            out.append(f'The company also claims, without figures, {_quotes(self.r.quote(x) for x in interest)}.')
        if targets:
            out.append('The company states these targets, which are goals, not results: '
                       + '; '.join(self.r.quote(x) for x in targets) + '.')
        for x in absent:
            out.append(f'The deck states {self.r.quote(x)}.')
        for x in notes:
            out.append(f'The deck states {self.r.quote(x)}; no figure from those documents was found in the extracted '
                       'statements.')
        facts = list({f['id']: f for rec in plain for f in self.facts_of(rec)
                      if f['kind'] != 'target' and (f['metric'] in _STATUS_METRICS
                                                    or f['check']['status'] != 'unchecked')}.values())
        out += self.r.check_sentences(facts)
        return out

    def calculations(self, recs):
        chosen = set(recs)

        def keep(c):
            return all(set(self.r.by_id[i]['records']) & chosen for i in c['inputs'])
        saved = self.r.calcs
        self.r.calcs = [c for c in saved if c['status'] == 'computed' and keep(c)]
        try:
            out = [s for s in self.r.comparison_sentences() + self.r.runway_sentences() if s.startswith('Calculated')]
            if any(c['relation'] == 'allocation' for c in self.r.calcs):
                out += self.r.allocation_sentences()
        finally:
            self.r.calcs = saved
        return out

    # ---- topics: (statements, questions) -------------------------------------------------------------------
    def topic(self, name, recs, quoted):
        handler = getattr(self, f'topic_{name}')
        return handler(recs, quoted)

    def _quote_new(self, found, quoted):
        new = [x for x in found if x not in quoted]
        quoted.update(new)
        return [f'The company states {_quotes(self.r.quote(x) for x in new)}.'] if new else []

    def topic_business_model(self, recs, quoted):
        found = [rec for rec in self.all_records()
                 if any(f['metric'] in _MODEL_METRICS for f in self.facts_of(rec))]
        if found:
            return self._quote_new(found, quoted), []
        return (['No statement of how the company makes money (prices, fees or a commission) was found in the '
                 'extracted statements.'], ['How does the company make money, and at what prices?'])

    def topic_growth_driver(self, recs, quoted):
        found = [rec for rec in self.all_records() if _GROWTH.search(self.text(rec)) and _DRIVER.search(self.text(rec))]
        if found:
            return self._quote_new(found, quoted), []
        return (['The deck does not state what drives the company\'s growth.'],
                ['What does the company identify as the drivers of its growth, and what evidence supports them?'])

    def topic_revenue_basis(self, recs, quoted):
        found = [rec for rec in self.all_records()
                 if re.search(r'\brevenue\b', self.text(rec), re.I)
                 and re.search(r'\bcommission\b|\btake\s+rate\b', self.text(rec), re.I)
                 and re.search(r'\bbookings?\b|\bbooked\b', self.text(rec), re.I)]
        if found:
            return self._quote_new(found, quoted), []
        calcs = [c for c in self.r.calcs if c['relation'] == 'revenue_to_bookings']
        if not calcs:
            return [], []
        return (['The deck does not state how recognised revenue relates to bookings'
                 + (' and the commission rate.' if len(calcs[0]['inputs']) > 2 else '.')],
                [self.r.question_text(calcs[0])])

    def topic_pilot_status(self, recs, quoted):
        pilots = [rec for rec in self.all_records() if _PILOT.search(self.text(rec))]
        if not pilots:
            return [], []
        found = [rec for rec in pilots if _PILOT_STATUS.search(self.text(rec))]
        if found:
            return self._quote_new(found, quoted), []
        refs = self.r.refs.group(self.r.refs.s(pilots))
        lead = self._quote_new(pilots, quoted)
        return (lead + [f'The deck does not state whether the pilots {refs} are complete or what they produced.'],
                ['What is the status of the pilots, and what did they produce?'])

    def topic_customer_spread(self, recs, quoted):
        found = [rec for rec in self.all_records() if _SPREAD.search(self.text(rec))
                 and any(f['metric'] == 'sites' for f in self.facts_of(rec))]
        if found:
            return self._quote_new(found, quoted), []
        for rec in self.all_records():
            facts = self.facts_of(rec)
            customers = [f for f in facts if f['metric'] == 'customers' and f['kind'] == 'actual']
            units = [f for f in facts if f['metric'] == 'sites' and f['kind'] == 'actual']
            if customers and units and customers[0]['value']:
                avg = units[0]['value'] / customers[0]['value']
                return ([f'Calculated, not stated by the company, from the stated totals {self.ref(rec)}: about {avg:.1f} '
                         f'{units[0]["unit"]} per customer; the deck does not state how {units[0]["unit"]} are spread '
                         'across customers.'], [])
        return [], []

    def topic_unit_economics(self, recs, quoted):
        gap = self.r.gaps.get('cac')
        if gap and gap['status'] in ('not_found', 'unknown'):
            return (['No customer acquisition cost, lifetime value or payback period was found in the extracted '
                     'statements.'], ['What does it cost to acquire a customer, and how is that measured?'])
        return [], []

    def topic_target_plan(self, recs, quoted):
        chosen = set(recs)
        qs = [self.r.question_text(c) for c in self.r.calcs if c['relation'] == 'target_vs_actual'
              and set(self.r.by_id[c['inputs'][0]]['records']) & chosen]
        return [], qs

    # ---- the default selection --------------------------------------------------------------------------------
    _HEADLINE = ('arr', 'mrr', 'revenue', 'customers', 'raise', 'prior_funding')
    _MODEL = _MODEL_METRICS + ('bookings', 'revenue', 'arr', 'mrr', 'gross_margin', 'churn', 'nrr', 'customers', 'sites')

    def default_selection(self, section):
        """Neither a valid model selection nor prose to read one from (the reply omits the rendered sections): the
        records that state the section's usual facts. Executive Summary: the product statement and one record per
        headline figure; Business Model: pricing, revenue and customer records and the targets."""
        refs = self.r.refs.by_record
        recs = []
        if section == 'executive_summary':
            recs += [rid for rid in self.all_records() if self.r.records[rid].get('category') == 'Product'][:1]
            metrics = self._HEADLINE
        else:
            metrics = self._MODEL
        for metric in metrics:
            for f in self.r.facts:
                if f['metric'] == metric and f['kind'] == 'actual' and f['records']:
                    recs.append(f['records'][0])
                    break
        if section != 'executive_summary':
            recs += [f['records'][0] for f in self.r.facts if f['kind'] == 'target' and f['records']]
        records = [refs[rid] for rid in dict.fromkeys(recs) if rid in refs][:8]
        has = {f['metric'] for f in self.r.facts}
        pilots = any(_PILOT.search(self.text(rid)) for rid in self.all_records())
        if section == 'executive_summary':
            topics = ['pilot_status'] if pilots else []
        else:
            topics = ['business_model', 'growth_driver', 'unit_economics']
            topics += ['revenue_basis'] if 'bookings' in has else []
            topics += ['customer_spread'] if {'sites', 'customers'} <= has else []
            topics += ['target_plan'] if any(f['kind'] == 'target' for f in self.r.facts) else []
            topics += ['pilot_status'] if pilots else []
        return dict(records=records, topics=topics, source='default')

    # ---- sections ------------------------------------------------------------------------------------------
    def render(self, section, selection):
        recs = self.records(selection.get('records', []))
        topics = [t for t in selection.get('topics', []) if t in TOPICS]
        if section == 'business_model_analysis' and 'business_model' not in topics:
            topics.insert(0, 'business_model')
        quoted = set(recs)
        sentences = self.stated(recs)
        if section == 'business_model_analysis':
            sentences += self.calculations(recs)
        questions = []
        for t in topics:
            said, asked = self.topic(t, recs, quoted)
            sentences += said
            questions += asked
        if not sentences:
            sentences = ['No extracted statement was selected for this section.']
        body = ' '.join(dict.fromkeys(sentences))
        asked = list(dict.fromkeys(questions))
        return body + ''.join(f'\nA reviewer could ask: {q}' for q in asked)
