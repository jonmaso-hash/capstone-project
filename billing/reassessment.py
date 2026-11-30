"""Complete Bundle's optional private alignment overlay.

Payment only unlocks a preview. It contributes no signal. Original profile
alignment, hard eligibility, marketplace scores and alerts remain unchanged.
The owner's dashboard can use an explicitly applied, still-current preview.
All evidence comes from the canonical, stored Truth Delta verdicts.
"""
import hashlib
import json
import math
import re
import unicodedata
from dataclasses import replace

from django.core.exceptions import PermissionDenied
from django.core.serializers.json import DjangoJSONEncoder
from django.forms.models import model_to_dict

from zelda_api.authorization import authorize
from zelda_api.principal import require_principal

VERSION = 'bundle-alignment.2'
CONTEXT_CHARS = 100
FACT_CHARS = 90
REASONS = {
    'no_external_evidence': 'No qualifying external evidence was recorded.',
    'source_unavailable': 'The external source could not be reached.',
    'currency_unknown': 'A comparison currency was not established.',
    'currency_mismatch': 'The figures use different currencies.',
    'period_unknown': 'The reporting period was not established.',
    'period_unresolved': 'The reporting periods could not be reconciled.',
    'period_mismatch': 'The figures describe different reporting periods.',
    'corroboration_only': 'Context was recorded, but no establishing source was available.',
    'verification_failed': 'Verification could not finish.',
    'verification_not_run': 'Verification has not completed.',
    'not_checked': 'This claim was not independently checked.',
}
TOPICS = {
    'revenue': r'\brevenue\b|\bnet sales\b', 'arr': r'\barr\b|\brecurring revenue\b',
    'customers': r'\bcustomers?\b', 'user_count': r'\busers?\b',
    'employees': r'\bemployees?\b|\bheadcount\b', 'team_size': r'\bteam\b',
    'funding_raised': r'\bfunding\b|\bcapital raised\b',
    'growth_rate': r'\bgrowth\b', 'churn': r'\bchurn\b', 'usage': r'\busage\b',
}


def _name(value):
    return ' '.join(unicodedata.normalize('NFKC', value or '').casefold().split())


def subject_for_order(order):
    """Never attach an external company's findings to the purchaser's company."""
    for relation in ('match_founder_profile', 'match_seller_profile'):
        subject = getattr(order.user, relation, None)
        if subject and _name(subject.company_name) == _name(order.source_document.source_entity):
            return subject
    return None


def authorize_order(order, principal):
    principal = require_principal(principal)
    order.refresh_from_db()
    if (order.user_id != principal.user.pk or order.product != 'complete_bundle'
            or order.status != 'ready' or not order.paid_at
            or not order.analysis_document_id or 'truth_delta' not in order.reports
            or not order.user.is_active):
        raise PermissionDenied('A completed Complete Bundle belonging to you is required.')
    auth = authorize(principal)
    for document in (order.source_document, order.analysis_document):
        if document.uploaded_by_id != order.user_id or not auth.text_permitted(document):
            raise PermissionDenied('Evidence access is unavailable.')
    if _name(order.analysis_document.source_entity) != _name(order.source_document.source_entity):
        raise PermissionDenied('The report company does not match this order.')
    return principal


def validate_pair(record, principal):
    authorize_order(record.order, principal)
    subject = record.founder if record.founder_id else record.seller
    counterparty = record.investor if record.investor_id else record.buyer
    subject.refresh_from_db()
    counterparty.refresh_from_db()
    expected = subject_for_order(record.order)
    if (not expected or type(subject) is not type(expected) or subject.pk != expected.pk
            or subject.user_id != principal.user.pk):
        raise PermissionDenied('This evidence is not associated with your company profile.')
    if (not subject.user.is_active or not counterparty.user.is_active
            or counterparty.is_private or counterparty.archived_at
            or counterparty.is_internal_profile or counterparty.review_status != 'APPROVED'):
        raise PermissionDenied('This counterparty is no longer available for discovery.')
    if record.founder_id:
        from matchmaking.utils import passes_hard_filters
        if not passes_hard_filters(subject, counterparty):
            raise PermissionDenied('This pairing does not meet the existing eligibility rules.')
    return subject, counterparty


def baseline_for(record):
    from matchmaking.match_components import evaluate_deal_match, evaluate_venture_match
    return (evaluate_venture_match(record.founder, record.investor) if record.founder_id
            else evaluate_deal_match(record.seller, record.buyer))


def fingerprint(record, principal):
    """An approval is invalidated by changed reports, profiles or source content."""
    from zelda_api.truth_delta_models import TruthDeltaReport, TRUTH_DELTA_SEMANTICS
    from matchmaking.match_score import CONTRACT_VERSION
    subject, counterparty = validate_pair(record, principal)
    document = record.order.analysis_document
    report = TruthDeltaReport.objects.filter(document=document).order_by('-created_at', '-id').first()
    data = {
        'version': VERSION, 'semantics': TRUTH_DELTA_SEMANTICS,
        'match_contract': CONTRACT_VERSION,
        'subject': model_to_dict(subject), 'counterparty': model_to_dict(counterparty),
        'source': hashlib.sha256(record.order.source_document.raw_text_full.encode()).hexdigest(),
        'analysis': hashlib.sha256(document.raw_text_full.encode()).hexdigest(),
        'source_document_id': record.order.source_document_id,
        'analysis_document_id': document.pk, 'analysis_status': document.status,
        'verification_state': document.verification_state,
        'report': model_to_dict(report) if report else None,
        'claims': list(document.claimed_datapoints.order_by('pk').values()),
    }
    # FileField values are FieldFiles, not JSON values; only their saved name is
    # needed for invalidation. Never open a private file as part of matching.
    encoded = json.dumps(data, sort_keys=True, cls=DjangoJSONEncoder, default=str)
    return hashlib.sha256(encoded.encode()).hexdigest()


def evidence_for(record, principal):
    from zelda_api.grounded_context import GroundedContext
    from zelda_api.truth_delta_models import TruthDeltaReport, TRUTH_DELTA_SEMANTICS
    context = GroundedContext.build(principal, record.order.analysis_document)
    report = TruthDeltaReport.objects.filter(document=record.order.analysis_document).order_by('-created_at', '-id').first()
    current = bool(report and report.engine_version == TRUTH_DELTA_SEMANTICS
                   and record.order.analysis_document.status == 'analyzed'
                   and record.order.analysis_document.verification_state == record.order.analysis_document.COMPLETE)
    chain = report.grounding_chain() if current else {}
    evidence = []
    for item in context.items:
        if item.kind != 'claim':
            continue
        # Match only this claim's persisted comparison, never a category-level
        # success belonging to another claim or a model's summary text.
        rows = [row for row in chain.get(item.category, []) if row.get('claim_id') == item.claim_id]
        states = {row['state'] for row in rows}
        dissent = any(source.agrees is False for source in item.external)
        supported = (item.status == 'VERIFIED' and 'verified' in states and 'contradicted' not in states
                     and not dissent and any(row.get('observed_source') and row.get('observed_role') == 'can_establish'
                                             for row in rows if row['state'] == 'verified'))
        evidence.append({
            'ref': item.ref, 'category': item.category, 'statement': item.statement,
            'status': item.status, 'reason': item.reason,
            'reason_label': REASONS.get(item.reason, 'The stored evidence does not establish a comparable finding.') if item.reason else '',
            'page': next((source.page_number for source in item.sources if source.page_number), None),
            'sources': [{'name': source.source, 'value': source.value, 'currency': source.currency,
                         'period': source.period, 'role': source.role, 'agrees': source.agrees} for source in item.external],
            'eligible': supported, 'claim_id': item.claim_id,
            'contains_conflict': 'contradicted' in states or dissent,
            'rows': rows,
        })
    return evidence, list(context.gaps), current


def _finite_vector(vector):
    return (isinstance(vector, list) and len(vector) == 384
            and all(isinstance(value, (int, float)) and math.isfinite(value) for value in vector)
            and any(vector))


def proposed_result(record, baseline, evidence, semantic_comparison=None):
    """Only pair-specific support can move alignment; never count a purchase."""
    from matchmaking.match_score import Signal, INFERRED, build_result
    signals = list(baseline.signals)
    used = []
    supported = [item for item in evidence if item['eligible']]
    conflicts = any(item['status'] == 'CONTRADICTED' or item.get('contains_conflict') for item in evidence)
    if conflicts or not supported or any(signal.contradicts for signal in baseline.signals):
        return baseline, used
    if record.founder_id:
        # Replace the existing semantic component, rather than adding a second
        # correlated component or rewarding verified revenue for every investor.
        focus = record.investor.focus_vector
        relevant = _venture_evidence(record, supported)
        if relevant and isinstance(semantic_comparison, dict) and _finite_vector(focus):
            from matchmaking.services.ai_engine import calculate_similarity
            control_vector = semantic_comparison.get('control_vector')
            if not _finite_vector(control_vector):
                return baseline, used
            control = max(0.0, min(100.0, calculate_similarity(control_vector, focus) * 100))
            refs = {item['ref'] for item in relevant}
            for index, signal in enumerate(signals):
                if signal.key != 'semantic':
                    continue
                original_value = signal.value or 0.0
                best_value = original_value
                for candidate in semantic_comparison.get('candidates', []):
                    if candidate.get('ref') not in refs or not _finite_vector(candidate.get('vector')):
                        continue
                    enriched = max(0.0, min(100.0, calculate_similarity(candidate['vector'], focus) * 100))
                    # Credit only the increment above BOTH the original and
                    # the same business context without report evidence.
                    # The replacement never exceeds the enriched similarity.
                    gain = max(0.0, enriched - max(control, original_value))
                    value = min(100.0, original_value + gain)
                    if value > best_value:
                        best_value, used = value, [candidate['ref']]
                if used:
                    signals[index] = replace(signal, value=best_value,
                        derived_from=frozenset({'sector', 'stage'}),
                        detail='Supported report evidence adds semantic alignment beyond the profile-context control')
    else:
        # A seller's independently supported annual revenue can be compared to
        # THIS buyer's explicit revenue target, in the same currency. Revenue is
        # not asking price, EBITDA, ARR, a run rate, or investment quality.
        buyer = record.buyer
        currency = buyer.reporting_currency
        if currency and buyer.target_revenue_min is not None and buyer.target_revenue_max is not None:
            candidates = []
            for item in supported:
                if item['category'] != 'revenue':
                    continue
                for row in item['rows']:
                    if (row.get('state') == 'verified' and row.get('observed_currency') == currency
                            and row.get('claim_currency') == currency
                            and row.get('claim_period_kind') == 'annual'
                            and row.get('observed_period_kind') == 'annual'
                            and _annual_comparable(row)
                            and row.get('observed_value_numeric') is not None):
                        candidates.append((item['ref'], row['observed_value_numeric']))
            # Multiple inconsistent periods/figures must not be cherry-picked.
            if candidates and len({value for _, value in candidates}) == 1:
                value = candidates[0][1]
                if buyer.target_revenue_min <= value <= buyer.target_revenue_max:
                    signals.append(Signal('supported_revenue', 100.0, 'annual_revenue', INFERRED,
                        detail='Supported annual revenue meets this buyer’s stated revenue target'))
                    used = [ref for ref, _ in candidates]
    if not used:
        return baseline, used
    candidate = build_result(signals)
    if (candidate.band, max(baseline.score, candidate.score)) <= (baseline.band, baseline.score):
        return baseline, []
    # This is an optional positive overlay. The immutable original remains
    # visible, and adverse findings are disclosed, never rewritten as support.
    return replace(candidate, score=max(baseline.score, candidate.score),
                   band=max(baseline.band, candidate.band)), used


def _annual_comparable(row):
    from zelda_api.truth_delta_models import TruthDeltaReport
    return TruthDeltaReport._period_comparison(row) == 'comparable'


def _venture_evidence(record, evidence):
    focus = record.investor.investment_focus or ''
    # Free-text numeric requirements cannot be evaluated safely by embeddings
    # (e.g. $1M versus a $10M minimum). Leave them for review, not a boost.
    if re.search(r'\d', focus):
        return []
    return [item for item in evidence if item['eligible']
            and item['category'] in TOPICS and re.search(TOPICS[item['category']], focus, re.I)]


def _semantic_inputs(record, evidence):
    """Bounded, auditable context + one unambiguous supported fact at a time.

    The context is the owner's existing description, NOT verified narrative.
    The control and candidates share exactly that text and framing. Source
    names, confidence, payment and company-size scores are not embedded.
    """
    from zelda_api.financial_metrics import MONETARY_CATEGORIES
    from zelda_api.truth_delta_models import ClaimedDatapoint
    description = ' '.join((record.founder.description or '').split())
    if not description:
        return '', [], ''
    context = description[:CONTEXT_CHARS]
    if len(description) > CONTEXT_CHARS and ' ' in context:
        context = context.rsplit(' ', 1)[0]
    control = f'Profile context (self-reported): {context}\nSupported fact: '
    labels = dict(ClaimedDatapoint.CATEGORY_CHOICES)
    grouped = {}
    for item in _venture_evidence(record, evidence):
        for row in item['rows']:
            if (row.get('state') != 'verified' or row.get('observed_role') != 'can_establish'
                    or not row.get('observed_source')):
                continue
            value = row.get('observed_value_numeric')
            if not isinstance(value, (int, float)) or not math.isfinite(value):
                continue
            currency = ((row.get('observed_currency') or 'currency not stated')
                        if item['category'] in MONETARY_CATEGORIES else '')
            period = row.get('observed_period_end') or (
                f"FY{row['observed_fiscal_year']}" if row.get('observed_fiscal_year') else 'period not stated')
            kind = row.get('observed_period_kind') or ''
            fact = f"{labels.get(item['category'], item['category'])}: {currency} {value:,.15g}; {kind} {period}."
            fact = ' '.join(fact.split())
            if len(fact) <= FACT_CHARS:
                grouped.setdefault(item['category'], {}).setdefault(fact, item['ref'])
    candidates = []
    for facts in grouped.values():
        # Don't select a convenient period/value from an ambiguous category.
        if len(facts) == 1:
            fact, ref = next(iter(facts.items()))
            candidates.append({'ref': ref, 'text': control + fact})
    return control, candidates, context


def prepare(record, principal):
    """Worker-side only. No paid API, no report generation, no profile writes."""
    validate_pair(record, principal)
    before = fingerprint(record, principal)
    original = baseline_for(record)
    evidence, gaps, current = evidence_for(record, principal)
    semantic = None
    eligible = _venture_evidence(record, evidence) if record.founder_id else []
    if (record.founder_id and eligible and not any(signal.contradicts for signal in original.signals)
            and not any(item['status'] == 'CONTRADICTED' or item.get('contains_conflict') for item in evidence)):
        from matchmaking.services.ai_engine import generate_profile_embedding
        control_text, candidates, context = _semantic_inputs(record, eligible)
        if not candidates:
            gaps.append('Business context or an unambiguous supported fact is unavailable; semantic alignment is unchanged.')
        else:
            control_vector = generate_profile_embedding(control_text)
            embedded = [{**candidate, 'vector': generate_profile_embedding(candidate['text'])} for candidate in candidates]
            if _finite_vector(control_vector):
                semantic = {'context': context, 'context_source': 'owner profile description (self-reported)',
                            'control_text': control_text, 'control_vector': control_vector,
                            'candidates': [candidate for candidate in embedded if _finite_vector(candidate['vector'])]}
        if not semantic or not semantic['candidates']:
            gaps.append('The local semantic comparison is unavailable; alignment is unchanged.')
            semantic = None
    proposed, used = proposed_result(record, original, evidence, semantic)
    from .fulfillment import report_sections
    from zelda_api.truth_delta_models import TruthDeltaReport
    truth_delta = TruthDeltaReport.objects.filter(document=record.order.analysis_document).order_by('-created_at', '-id').first()
    original_sections = report_sections(record.order, 'truth_delta', principal)
    if fingerprint(record, principal) != before:
        raise ValueError('Inputs changed while preparing the preview.')
    if not current:
        gaps.append('Current, completed Truth Delta verification is unavailable; no increase is proposed.')
    if any(signal.contradicts for signal in original.signals):
        gaps.append('The original profile comparison contains a criteria mismatch; no positive overlay is proposed.')
    return before, {
        'version': VERSION, 'original': original.as_dict(), 'proposed': proposed.as_dict(),
        'original_signals': [{'name': signal.key.replace('_', ' ').title(), 'detail': signal.detail}
                             for signal in original.signals],
        'evidence': evidence, 'gaps': gaps, 'used': used, 'semantic_comparison': semantic,
        'company': record.order.source_document.source_entity,
        'counterparty': (record.investor or record.buyer).company_name,
        'report_id': (record.order.analysis_document_id),
        'truth_delta_report_id': truth_delta.pk if truth_delta else None,
        'evidence_filename': record.order.source_document.filename,
        'original_truth_delta_sections': original_sections,
    }


def private_alignment(principal, subject, counterparty, original):
    """Use only this purchaser's current, explicit approval on their dashboard."""
    from .models import BundleReassessment
    principal = require_principal(principal)
    user = principal.user
    if subject.user_id != user.pk:
        return original, None
    pair = ({'founder': subject, 'investor': counterparty} if subject._meta.model_name == 'application'
            else {'seller': subject, 'buyer': counterparty})
    best, chosen = original, None
    for record in BundleReassessment.objects.filter(
            **pair, order__user=user, status='applied').select_related(
                'order__user', 'order__source_document', 'order__analysis_document',
                'founder__user', 'investor__user', 'seller__user', 'buyer__user').order_by('-applied_at'):
        try:
            if fingerprint(record, principal) != record.input_fingerprint:
                continue
            result, used = proposed_result(record, original, record.snapshot['evidence'],
                                           record.snapshot.get('semantic_comparison'))
            if used and (result.band, result.score) > (best.band, best.score):
                best, chosen = result, record
        except (PermissionDenied, KeyError, ValueError):
            continue
    return best, chosen
