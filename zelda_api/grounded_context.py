"""
What Zelda is allowed to know when it writes (Phase 1 Task 5).

GroundedContext is the one boundary between Zelda's evidence system and a
generative product. The Intelligence Memo is its first consumer: the memo
generator receives a GroundedContext and nothing else -- no raw text, no
chunks, no free-floating insights, no profile row.

    document -> chunks -> insights -> claims -> verification -> GroundedContext -> memo

Every item carries where it came from (document, page, chunk) and what is
known about it:

    SELF_REPORTED  the company says so; nothing checked it (narrative, or a
                   category no source covers)
    VERIFIED       Truth Delta reconciled it against stored external evidence
    CONTRADICTED   Truth Delta found stored external evidence that diverges
    INSUFFICIENT   checked, but nothing could be concluded -- the reason says
                   why (period_unknown, source_unavailable, ...). The external
                   value, when one was fetched, travels with it.

The state is read from TruthDeltaReport.category_states() and
grounding_chain(), never re-derived here: there is one verdict, and the memo
receives it.

Profile values enter only when anyone could see them. The memo is read by
people the founder never connected with, so a CONNECTED or PRIVATE field
must not reach a prompt whose output they read. The rule is the existing
authority asked about an anonymous viewer.
"""
from dataclasses import dataclass, field
from typing import Optional, Tuple

from django.contrib.auth.models import AnonymousUser

from .authorization import authorize
from .principal import require_principal
from .retrieval import RetrievalRefused

SELF_REPORTED = 'SELF_REPORTED'
VERIFIED = 'VERIFIED'
CONTRADICTED = 'CONTRADICTED'
INSUFFICIENT = 'INSUFFICIENT'
STATES = (SELF_REPORTED, VERIFIED, CONTRADICTED, INSUFFICIENT)

_CANONICAL_TO_STATE = {'verified': VERIFIED, 'contradicted': CONTRADICTED, 'no_data': INSUFFICIENT}

MAX_STATEMENTS = 25
EXCERPT_CHARS = 300

# Profile fields a memo may reason over, when the founder has made them PUBLIC.
PROFILE_FIELDS = {
    'current_revenue': 'Current revenue (profile)',
    'raising_amount': 'Raising (profile)',
    'prior_amount_raised': 'Previously raised (profile)',
    'monthly_burn_rate': 'Monthly burn rate (profile)',
    'team_size': 'Team size (profile)',
    'stage': 'Stage (profile)',
    'sector': 'Sector (profile)',
    'geography': 'Geography (profile)',
}


@dataclass(frozen=True)
class SourceRef:
    """Where an item came from. Positional only -- never the source text."""
    document_id: Optional[int]
    page_number: Optional[int] = None
    chunk_index: Optional[int] = None
    chunk_hash: str = ''
    profile_field: str = ''

    def __post_init__(self):
        if self.document_id is None and not self.profile_field:
            raise ValueError('A source needs a document or a profile field.')


ESTABLISHES = 'establishes'
CORROBORATES = 'corroborates'
CONTEXT = 'context'


@dataclass(frozen=True)
class External:
    """
    A stored external observation, exactly as Truth Delta recorded it, with
    what it is allowed to do. Only an 'establishes' value stands behind the
    item's status; 'corroborates' values agree or dissent without deciding
    anything; 'context' values are labelled background.
    """
    value: object
    source: str
    role: str = ESTABLISHES
    origin: str = ''
    period: str = ''
    registrant: str = ''
    discrepancy_pct: Optional[float] = None
    agrees: Optional[bool] = None
    independent: Optional[bool] = None
    currency: str = ''
    comparison_reason: str = ''


@dataclass(frozen=True)
class GroundedItem:
    """One thing the memo may state, with its provenance and its status."""
    ref: str                       # stable id the memo cites: C1, S1, P1
    kind: str                      # 'claim' | 'statement' | 'profile'
    category: str
    statement: str                 # bounded excerpt, never a whole chunk
    status: str
    sources: Tuple[SourceRef, ...]
    confidence: Optional[float] = None
    value: Optional[float] = None
    reason: str = ''               # why INSUFFICIENT, when it is
    external: Tuple[External, ...] = ()
    insight_id: Optional[int] = None
    claim_id: Optional[int] = None
    currency: str = ''
    # Claim context (zelda_api/claim_context.py), never the claim's period:
    # derived phrases only -- the source sentence itself never crosses here.
    dated: bool = False                        # backed by a claim; dating rules apply
    narrator: str = ''                         # who reports the figure, when not the company
    source_context: str = ''                   # dated heading over it, e.g. "Traction by Apr-16"
    as_of: str = ''                            # the figure's own period end, or 'not stated'
    dates_not_as_of: Tuple[str, ...] = ()      # dates in its sentence that are not its as-of date
    # "as of August 31, 2026" written in the figure's own sentence: how the deck dates it. Wording
    # only -- never a structured as_of (funding_fidelity reads as_of alone).
    stated_date: str = ''
    time_wording_allowed: Tuple[str, ...] = () # "to date" etc., only if its own source says so
    stated_source: str = ''                    # the source the deck gives for the figure ("Source: ..." under it)

    def __post_init__(self):
        if self.status not in STATES:
            raise ValueError(f'Unknown evidence status {self.status!r}.')
        if not self.sources:
            raise ValueError(f'{self.ref}: an item without provenance may not reach generation.')


@dataclass(frozen=True)
class GroundedContext:
    document_id: int
    company: str
    built_for: str                 # the principal's label, for the record
    items: Tuple[GroundedItem, ...]
    gaps: Tuple[str, ...]
    verification: str              # 'complete' | 'failed' | 'no_claims' | 'not_run'
    analysis_confidence: float
    insight_ids: Tuple[int, ...] = field(default=())
    # Internal clarification findings between the document's own admitted
    # claims (RA-109: "500M messages" vs "500M messages/month"). Each is
    # (kind, refs, note) built from claim values, units and pages -- never
    # source text -- and is not a verification state.
    consistency_notes: Tuple[Tuple[str, Tuple[str, ...], str], ...] = field(default=())
    # The records the evidence renderer reads (QA flag ZELDA_IC_MEMO_EVIDENCE_RENDERER): claims, the latest Truth
    # Delta report's check outcomes and the deck's text layer, read here, where the context is authorized. None
    # unless build() was asked for them; never part of the prompt payload.
    evidence: Optional[dict] = field(default=None, compare=False, hash=False, repr=False)

    @property
    def citations_count(self):
        return sum(len(item.sources) for item in self.items if item.kind == 'statement')

    def by_status(self, status):
        return [item for item in self.items if item.status == status]

    # -- construction -----------------------------------------------------------

    @classmethod
    def build(cls, principal, document, evidence_records=False):
        """
        The context for generating from `document`, for `principal`. Refuses
        without a principal, and refuses a principal who may not read the
        document's text -- generation is not a route around retrieval.
        With evidence_records, the context also carries the records the
        evidence renderer reads (see `evidence`).
        """
        auth = authorize(require_principal(principal))
        if not auth.text_permitted(document):
            raise RetrievalRefused('This principal may not generate from this document.')

        from .confidence_breakdown import compute_overall_confidence
        from .truth_delta_models import ClaimedDatapoint, TruthDeltaReport
        from .vector_models import IntelligenceInsight

        insights = list(IntelligenceInsight.objects.filter(document=document).order_by('-confidence_score', 'id'))
        report = TruthDeltaReport.objects.filter(document=document).order_by('-created_at', '-id').first()
        claims = list(ClaimedDatapoint.objects.filter(document=document).order_by('id'))

        items = []
        items.extend(_claim_items(document, claims, report))
        items.extend(_statement_items(document, insights, claims))
        items.extend(_profile_items(document))

        # A run that found nothing to check is finished, not "not run" -- and
        # it says nothing about public data, because no claim reached a source.
        # Read from the one authority so a stale timestamp cannot win.
        if document.verification_state == document.NO_CLAIMS:
            verification = 'no_claims'
        elif report is not None:
            verification = 'complete'
        elif document.verification_failed_at:
            verification = 'failed'
        else:
            verification = 'not_run'

        return cls(
            document_id=document.id,
            company=document.source_entity or '',
            built_for=principal.label or principal.origin,
            items=tuple(items),
            gaps=tuple(_gaps(document, insights)),
            verification=verification,
            analysis_confidence=compute_overall_confidence(insights),
            insight_ids=tuple(i.id for i in insights[:MAX_STATEMENTS]),
            consistency_notes=_consistency_notes(claims, items),
            evidence=_evidence_records(document, claims, report) if evidence_records else None,
        )

    # -- what the model receives ------------------------------------------------

    def to_prompt_payload(self):
        """A JSON-safe rendering: every item with its ref, status and provenance."""
        def source(ref):
            if ref.profile_field:
                return {'profile_field': ref.profile_field}
            return {k: v for k, v in (('document_id', ref.document_id), ('page', ref.page_number),
                                      ('chunk', ref.chunk_index)) if v is not None}

        return {
            'company': self.company,
            'verification': self.verification,
            'items': [
                {
                    'ref': item.ref,
                    'kind': item.kind,
                    'category': item.category,
                    'statement': item.statement,
                    'status': item.status,
                    **({'reason': item.reason} if item.reason else {}),
                    **({'confidence': round(item.confidence)} if item.confidence is not None else {}),
                    **({'as_of': item.as_of} if item.dated else {}),
                    **({'narrator': item.narrator} if item.narrator else {}),
                    **({'source_context': item.source_context} if item.source_context else {}),
                    **({'dates_not_as_of': list(item.dates_not_as_of)} if item.dates_not_as_of else {}),
                    **({'stated_date': item.stated_date} if item.stated_date else {}),
                    **({'stated_source': item.stated_source} if item.stated_source else {}),
                    **({'external': [
                        {k: v for k, v in (('role', e.role), ('value', e.value), ('source', e.source),
                                           ('origin', e.origin), ('period', e.period),
                                           ('discrepancy_pct', e.discrepancy_pct), ('agrees', e.agrees),
                                           ('independent', e.independent)) if v not in (None, '')}
                        for e in item.external]} if item.external else {}),
                    'sources': [source(s) for s in item.sources],
                }
                for item in self.items
            ],
            'gaps': list(self.gaps),
            # Only when there is one, so a document without a basis question
            # sends exactly the payload it sent before RA-109.
            **({'consistency_notes': [{'kind': kind, 'refs': list(refs), 'note': note}
                                      for kind, refs, note in self.consistency_notes]}
               if self.consistency_notes else {}),
        }


def _consistency_notes(claims, items):
    """Basis notes between admitted usage claims, cited by the refs the memo already uses."""
    from .usage_basis import basis_notes
    refs = {item.claim_id: item.ref for item in items if item.kind == 'claim'}
    return tuple((note.kind, tuple(refs[i] for i in note.claim_ids), note.text)
                 for note in basis_notes(claims) if all(i in refs for i in note.claim_ids))


def _excerpt(text):
    text = ' '.join((text or '').split())
    return text if len(text) <= EXCERPT_CHARS else text[:EXCERPT_CHARS - 1] + '…'


def _claim_items(document, claims, report):
    states = report.category_states() if report is not None else {}
    reasons = report.grounding_reasons() if report is not None else {}
    chain = report.grounding_chain() if report is not None else {}
    items = []
    for n, claim in enumerate(claims, 1):
        category_rows = chain.get(claim.category, [])
        own_rows = [r for r in category_rows if r.get('claim_id') == claim.pk]
        rows = own_rows or category_rows
        canonical = states.get(claim.category)
        own_reason = None
        if own_rows:
            canonical, own_reason = own_rows[0]['state'], own_rows[0]['reason']
        if report is None:
            status, reason = INSUFFICIENT, ('verification_failed' if document.verification_failed_at
                                            else 'verification_not_run')
        elif canonical is None:
            status, reason = SELF_REPORTED, 'not_checked'
        else:
            status = _CANONICAL_TO_STATE[canonical]
            reason = (own_reason or reasons.get(claim.category, '')) if status == INSUFFICIENT else ''
        external = []
        for row in rows:
            if row.get('observed_value') is not None:
                external.append(External(
                    value=row.get('observed_value_numeric', row.get('observed_value')),
                    source=row.get('observed_source') or '', role=ESTABLISHES,
                    origin=row.get('observed_origin') or '',
                    period=row.get('observed_time_period') or '',
                    registrant=row.get('observed_registrant') or '',
                    discrepancy_pct=row.get('discrepancy_pct'),
                    currency=row.get('observed_currency') or '',
                ))
            for entry in row.get('corroboration') or []:
                external.append(External(
                    value=entry.get('value_numeric', entry.get('value')), source=entry.get('source') or '',
                    role=CORROBORATES, origin=entry.get('origin') or '', period=entry.get('period') or '',
                    discrepancy_pct=entry.get('discrepancy_pct'), agrees=entry.get('agrees'),
                    independent=entry.get('independent'),
                    currency=entry.get('currency') or '',
                    comparison_reason=entry.get('comparison_reason') or '',
                ))
            for entry in row.get('context') or []:
                external.append(External(
                    value=entry.get('value'), source=entry.get('source') or '', role=CONTEXT,
                    origin=entry.get('origin') or '', period=entry.get('period') or '',
                    currency=entry.get('currency') or '',
                ))
        external = tuple(external)
        items.append(GroundedItem(
            ref=f'C{n}', kind='claim', category=claim.category,
            statement=_excerpt(claim.claimed_value), status=status, reason=reason,
            sources=(SourceRef(document_id=document.id, page_number=claim.page_number,
                               chunk_hash=claim.chunk_hash or ''),),
            confidence=claim.confidence_in_extraction, value=claim.claimed_value_numeric,
            currency=claim.currency,
            external=external, claim_id=claim.id,
            **claim_dating(claim),
        ))
    return items


def claim_dating(claim):
    """
    A claim's dating context for the memo (RA-102 / RA-106). `as_of` comes from
    the claim's own structured period and nothing else: a deck's year or a
    slide heading is context, not the date a figure was counted.
    """
    from .claim_context import stated_date, time_wording_in, unbound_dates

    if claim.period_end:
        as_of = claim.period_end.isoformat()
    elif claim.period_fiscal_year:
        as_of = f'FY{claim.period_fiscal_year}'
    else:
        as_of = 'not stated'
    sentence = claim.source_sentence or ''
    stated = stated_date(sentence)
    return {
        'dated': True, 'narrator': claim.narrator or '', 'source_context': claim.source_context or '',
        'as_of': as_of, 'stated_date': stated,
        'dates_not_as_of': tuple(d for d in unbound_dates(sentence, claim.time_period) if d != stated),
        'time_wording_allowed': time_wording_in(sentence),
    }


def _statement_items(document, insights, claims=()):
    by_figure = {}
    for claim in claims:
        by_figure.setdefault((' '.join((claim.claimed_value or '').split()), claim.page_number), claim)
    items = []
    for n, insight in enumerate(insights[:MAX_STATEMENTS], 1):
        # Positional metadata only: the chunk boundary forbids reading text here.
        locations = list(insight.source_chunks.values_list('page_number', 'chunk_index'))
        sources = tuple(SourceRef(document_id=document.id, page_number=page, chunk_index=index)
                        for page, index in locations) or (SourceRef(document_id=document.id),)
        items.append(GroundedItem(
            ref=f'S{n}', kind='statement', category=insight.category,
            statement=_excerpt(insight.insight_text), status=SELF_REPORTED,
            sources=sources, confidence=insight.confidence_score, insight_id=insight.id,
            stated_source=getattr(insight, 'stated_source', '') or '',
            **_statement_dating(insight, locations, by_figure),
        ))
    return items


def _evidence_records(document, claims, report):
    """Claims, check outcomes and the deck's text layer, as the evidence renderer reads them (zelda_api/evidence_memo)."""
    from .vector_models import DocumentSource

    details = (report.details or {}) if report is not None else {}
    checks = sorted((dict(claim_id=row.get('claim_id'), state=row.get('zelda_state'), reason=row.get('zelda_reason'))
                     for row in details.get('comparison') or []),
                    key=lambda c: (c['claim_id'] is None, c['claim_id'] or 0))
    # Read from the row: the memo task defers the text field.
    deck_text = DocumentSource.objects.filter(pk=document.pk).values_list('raw_text_full', flat=True).first()
    return dict(
        claims=[dict(id=c.id, category=c.category or '', value=c.claimed_value_numeric, period_kind=c.period_kind or '',
                     page=c.page_number, sentence=c.source_sentence or '') for c in claims],
        checks=checks, check_engine=report.engine_version if report is not None else None, deck_text=deck_text or '')


def _statement_dating(insight, locations, by_figure):
    """A statement that is a claim's own figure carries that claim's dating context."""
    figure = ' '.join((insight.insight_text or '').split())
    for page, _ in locations or [(None, None)]:
        claim = by_figure.get((figure, page))
        if claim is not None:
            return claim_dating(claim)
    return {}


def profile_for_document(document):
    """
    The uploader's profile, when it describes the company this document is
    about -- same owner, and one company name contains the other. Otherwise
    None. The one association between a profile and a document: the memo
    context and profile/deck reconciliation both read it, so the two can never
    disagree about which profile a deck belongs to.
    """
    if document.is_external_subject:
        return None
    from matchmaking.models import Application, _normalize_company_string

    app = Application.objects.filter(user=document.uploaded_by).first()
    if app is None:
        return None
    doc_company = _normalize_company_string(document.source_entity)
    app_company = _normalize_company_string(app.company_name)
    if not (doc_company and app_company and (doc_company in app_company or app_company in doc_company)):
        return None
    return app


def _profile_items(document):
    from matchmaking.models import can_view_profile_field
    from matchmaking.currencies import MONEY_FIELDS, profile_currency

    app = profile_for_document(document)
    if app is None:
        return []
    audience = AnonymousUser()
    items = []
    for field_name, label in PROFILE_FIELDS.items():
        value = getattr(app, field_name, None)
        if value in (None, '') or not can_view_profile_field(audience, app, field_name):
            continue
        if field_name in MONEY_FIELDS:
            value = f'{value} {profile_currency(app) or "(currency unknown)"}'
        items.append(GroundedItem(
            ref=f'P{len(items) + 1}', kind='profile', category=label, statement=_excerpt(f'{label}: {value}'),
            status=SELF_REPORTED, sources=(SourceRef(document_id=None, profile_field=field_name),),
        ))
    return items


def _gaps(document, insights):
    """What the extracted statements do not cover -- absent from extraction, not proven absent."""
    covered = {i.category for i in insights}
    expected = ('Problem', 'Market', 'Revenue', 'Team', 'Product', 'Traction', 'Funding', 'Risk')
    return [f'No {category.lower()} statement was extracted from the document.'
            for category in expected if category not in covered]
