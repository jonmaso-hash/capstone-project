"""
Evidence-rendered IC Memo sections, behind the QA flag ZELDA_IC_MEMO_EVIDENCE_RENDERER (default off).

With the flag on, generate_intelligence_memo builds its GroundedContext with `evidence_records=True`. The context then
carries the claims, the latest Truth Delta report's check outcomes and the deck's text layer, all read where the
context is authorized. `evidence_sections(context)` writes nine sections from those records and the context's own
statement items, and the memo stores them in place of the generated text:

  Financial Analysis, Supported Points, Open Concerns, What Would Change the Picture, the three scenarios,
  Zelda Advantage and Questions for Management.

The other sections, the evidence level and Information Readiness come from the existing path, unchanged.

Every citation is a ref the context assigned: a statement is cited by its S ref, a claim by its C ref. A record the
context did not include (over its statement cap) is not given to the renderer, so it can be neither quoted nor
cited. With the flag off nothing here runs and the context carries no records.

Standard library only: no Django import, no model call, no network, no write.
"""
import re

from . import ledger
from .renderer import RENDERED, Renderer

# Rendered section title -> IntelligenceMemo field.
SECTION_FIELDS = (
    ('Financial Analysis', 'financial_analysis'),
    ('Supported Points', 'supported_points'),
    ('Open Concerns', 'open_concerns'),
    ('What Would Change the Picture', 'what_would_change_the_picture'),
    ('Upside Scenario', 'upside_scenario'),
    ('Base Scenario', 'base_scenario'),
    ('Downside Scenario', 'downside_scenario'),
    ('Zelda Advantage', 'zelda_advantage'),
    ('Questions for Management', 'questions_for_management'),
)
assert tuple(title for title, _ in SECTION_FIELDS) == tuple(RENDERED)


class ContextRefs:
    """The context's own reference numbers: S refs for statement records, C refs for claims."""

    def __init__(self, items):
        self.by_record = {i.insight_id: i.ref for i in items if i.kind == 'statement' and i.insight_id is not None}
        self.by_claim = {i.claim_id: (i.ref, i.category) for i in items if i.kind == 'claim' and i.claim_id is not None}

    def s(self, fact_or_records):
        records = fact_or_records['records'] if isinstance(fact_or_records, dict) else fact_or_records
        return sorted({self.by_record[r] for r in records}, key=lambda x: int(x[1:]))

    def group(self, refs):
        return f'[{", ".join(refs)}]' if refs else ''


def snapshot(context):
    """The records the renderer reads: the context's statement items (in record order) and its evidence records."""
    records = context.evidence or {}
    statements = sorted(
        (dict(id=i.insight_id, category=i.category or '', text=i.statement or '', stated_source=i.stated_source or None,
              pages=sorted({s.page_number for s in i.sources if s.page_number is not None}))
         for i in context.items if i.kind == 'statement' and i.insight_id is not None),
        key=lambda st: st['id'])
    claim_ids = {i.claim_id for i in context.items if i.kind == 'claim'}
    claims = [c for c in records.get('claims', ()) if c['id'] in claim_ids]
    return dict(order=str(context.document_id), stated_source_recorded=True, statements=statements, claims=claims,
                checks=list(records.get('checks', ())), check_engine=records.get('check_engine'),
                deck_text=records.get('deck_text', ''))


def evidence_sections(context):
    """IntelligenceMemo field -> rendered text, or {} when the context carries no evidence records."""
    if getattr(context, 'evidence', None) is None:
        return {}
    snap = snapshot(context)
    bodies = Renderer(ledger.build(snap), snap, ContextRefs(context.items)).sections()
    return {field: bodies[title] for title, field in SECTION_FIELDS}


def _status_tools(context):
    snap = snapshot(context)
    refs = ContextRefs(context.items)
    r = Renderer(ledger.build(snap), snap, refs)
    return r, refs


def structured_sections(context, selection=None, prose=None):
    """Executive Summary and Business Model rendered from records (zelda_api/evidence_memo/structured.py): from the
    model's "evidence_selection", or, for a reply without one, a selection derived from the prose's citations and topic
    cues, or, with neither (the reply does not write these sections), the default selection from the records.
    Returns (field -> text, field -> selection used); ({}, {}) when the context carries no evidence records."""
    from . import structured
    if getattr(context, 'evidence', None) is None:
        return {}, {}
    r, refs = _status_tools(context)
    known = set(refs.by_record.values()) | {ref for ref, _ in refs.by_claim.values()}
    chosen = structured.parse_selection(selection, known)
    writer = structured.Structured(r, getattr(context, 'company', ''))
    out, used = {}, {}
    for section in structured.SECTIONS:
        used[section] = chosen.get(section) or structured.select_from_text((prose or {}).get(section, ''), known, section)
        if not used[section]['records']:
            used[section] = writer.default_selection(section)
        out[section] = writer.render(section, used[section])
    return out, used


_RECONCILE_Q = re.compile(r'^How do (?P<x>.+) reconcile\?$')
_RELATE_Q = re.compile(r'^How does (?P<a>.+?) relate to (?P<b>.+)\?$')


def reconciliations(context):
    """[(refs, statement)]: each reconciliation the ledger asks about, as a statement naming its figures: "The deck
    does not state how ARR of $840,000 (as of September 30, 2026), the stated price of $6,000 per site per year and the
    stated 23 sites reconcile [S2, S6, S10]." Empty when the context carries no evidence records."""
    if getattr(context, 'evidence', None) is None:
        return []
    r, refs = _status_tools(context)
    out = []
    for c in r.calcs:
        if c['status'] != 'question':
            continue
        cited = sorted({x for i in c['inputs'] for x in refs.s(r.by_id[i])}, key=lambda x: int(x[1:]))
        m, n = _RECONCILE_Q.match(c['question']), _RELATE_Q.match(c['question'])
        if m:
            text = f'The deck does not state how {m.group("x")} reconcile'
        elif n:
            text = f'The deck does not state how {n.group("a")} relates to {n.group("b")}'
        else:
            continue
        out.append((cited, f'{text} {refs.group(cited)}.'))
    return out


def check_statuses(context, text):
    """`structured.support_statuses` over a model-written section: (text, changes)."""
    from . import structured
    r, refs = _status_tools(context)
    by_ref = {ref: rid for rid, ref in refs.by_record.items() if rid in r.records}
    statements = {ref: r.records[rid]['text'] for ref, rid in by_ref.items()}
    checks = {ref: c['sentence'] for ref, c in _checks(r, refs)[0].items()}
    return structured.support_statuses(text, statements, lambda ref: r.quote(by_ref[ref]), checks)


_RESULTS = {'inconclusive': 'no_evidence', 'source_unavailable': 'no_evidence', 'corroborated': 'confirmed',
            'conflicting': 'contradicted'}


def _checks(r, refs):
    """Each check ref with what its records say: (checks, claim_record, outcomes, every checked fact)."""
    checks, claim_record, outcomes, every = {}, {}, {}, []
    for claim_id, (ref, category) in refs.by_claim.items():
        facts = [f for f in r.facts if f['check'].get('claim') == claim_id and f['check']['status'] == 'checked']
        if not facts:
            continue
        every += facts
        checks[ref] = dict(category=category, values=[f['value_text'] for f in facts if f.get('value_text')],
                           sentence=' '.join(r.check_sentences(facts)))
        record = next((refs.by_record.get(rid) for f in facts for rid in f['records'] if refs.by_record.get(rid)), None)
        if record:
            claim_record[ref] = record
        outcomes[ref] = _RESULTS.get(facts[0]['check']['outcome'], facts[0]['check']['outcome'])
    return checks, claim_record, outcomes, every


def check_fidelity(context, text):
    """`fidelity.check_fidelity` over a model-written section, with what the records say: (text, changes)."""
    from . import fidelity
    r, refs = _status_tools(context)
    by_ref = {ref: rid for rid, ref in refs.by_record.items() if rid in r.records}
    statements = {ref: r.records[rid]['text'] for ref, rid in by_ref.items()}
    checks, claim_record, outcomes, every = _checks(r, refs)
    rendered_all = ' '.join(r.check_sentences(every)) if every else ''
    period_ends = {}
    for f in r.facts:
        period = f.get('period') or {}
        end = (period.get('date') or '')[:7] if period.get('type') == 'point' else (period.get('end') or '')[:7]
        if not end:
            continue
        for rid in f['records']:
            if refs.by_record.get(rid):
                period_ends.setdefault(refs.by_record[rid], set()).add(end)

    def figure_status(cited, stated=()):
        # Each cited record's own figures (targets aside) and the check status each one carries; a check outcome the
        # text already states with its C ref (`stated`) is not rendered again.
        facts = []
        for ref in cited:
            facts += [f for f in r.facts if by_ref.get(ref) in f['records'] and f['kind'] != 'target' and f not in facts]
        statuses = {f['check']['status'] if f['check']['status'] in ('checked', 'unchecked') else 'not_run'
                    for f in facts}
        shown = [f for f in facts if refs.by_claim.get(f['check'].get('claim'), (None,))[0] not in stated]
        return statuses, ' '.join(r.check_sentences(shown)) if shown else ''
    supported = any(f['metric'] == 'largest_customer_share' for f in r.facts) or any(
        _CONCENTRATION.search(rec.get('text') or '') for rec in r.records.values())
    return fidelity.check_fidelity(text, statements, checks, claim_record, outcomes, rendered_all, period_ends,
                                   figure_status, supported)


# A record of how the business is spread across customers: the largest customer's share, a top-N share, a share of
# revenue, or the word itself.
_CONCENTRATION = re.compile(r'\blargest\s+customers?\b|\bconcentrat\w*|\btop\s+(?:\w+\s+)?customers?\b|'
                            r'\b\d+(?:\.\d+)?%\s+of\s+(?:revenue|ARR|MRR|sales|bookings)\b', re.I)
