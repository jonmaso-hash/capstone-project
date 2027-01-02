"""Compose existing Zelda engines and outputs for an owned, paid evidence set."""
import json
import logging
import re
from django.db import transaction
from django.urls import reverse
from django.utils import timezone
from .models import ZeldaOrder

logger = logging.getLogger(__name__)


def archive_ready_order(order):
    """Save report references when space allows; a paid report always stays in Library."""
    from matchmaking.data_room_quota import try_save_report
    from zelda_api.principal import Principal, ORIGIN_TASK
    if order.status != 'ready' or not order.paid_at:
        return
    for key in order.reports:
        try:
            sections = report_sections(order, key, Principal.for_user(order.user, ORIGIN_TASK, 'report archive sizing'))
            size = len(json.dumps(sections, ensure_ascii=False).encode('utf-8'))
            try_save_report(order.user, 'order', order.id, key, size)
        except Exception:
            logger.exception('Could not save paid report %s for order %s in Data Room', key, order.pk)


def notify(order):
    from notifications.models import Notification
    Notification.objects.get_or_create(
        recipient=order.user, notification_type='ZELDA_ANALYSIS_READY' if order.status == 'ready' else 'ZELDA_ANALYSIS_FAILED',
        target_url=reverse('billing:zelda_order', args=[order.id]), defaults={
            'message': ('Your purchased Zelda reports are ready and saved in Library.' if order.status == 'ready'
                        else 'Your purchased Zelda reports could not finish. Retry from Library without another payment.'),
        },
    )


def reconcile_order(order):
    if order.status != 'processing':
        return order
    documents = [doc for doc in (order.analysis_document, order.valuation_document) if doc]
    failed = any(doc.status == 'error' or doc.verification_state == doc.FAILED for doc in documents)
    if order.entity_report and order.entity_report.status == 'failed':
        failed = True
    ready = bool(documents or order.entity_report) and all(doc.status == 'analyzed' for doc in documents)
    if order.analysis_document and not hasattr(order.analysis_document, 'memo'):
        ready = False
    if order.valuation_document and not hasattr(order.valuation_document, 'valuation_report'):
        ready = False
    if 'entity' in order.reports and (not order.entity_report or order.entity_report.status != 'complete'):
        ready = False
    if failed or ready:
        state = 'failed' if failed else 'ready'
        changed = ZeldaOrder.objects.filter(pk=order.pk, status='processing').update(status=state, finished_at=timezone.now())
        order.refresh_from_db()
        if changed:
            if state == 'ready':
                from matchmaking.product_analytics import track
                track('zelda_reports_ready', order.user_id, f'order:{order.pk}',
                      occurred_at=order.finished_at,
                      product=order.product, reports=list(order.reports))
            notify(order)
            if state == 'ready':
                archive_ready_order(order)
    return order


def clone_source(order, kind):
    from zelda_api.vector_models import DocumentSource
    source = order.source_document
    return DocumentSource.objects.create(
        uploaded_by=order.user, filename=source.filename, source_entity=source.source_entity,
        document_type=kind, raw_text_full=source.raw_text_full, raw_text_preview=source.raw_text_preview,
        total_pages=source.total_pages, is_external_subject=source.is_external_subject,
        external_cik=source.external_cik, valuation_tier='full' if kind == 'business_valuation' else 'preview',
    )


def deck_memo_sections(memo, fields):
    from zelda_api.ic_memo import MEMO_SECTIONS
    from zelda_api.memo_lists import memo_list_items, memo_text

    sections = []
    for field, label in MEMO_SECTIONS:
        if field not in fields:
            continue
        value = getattr(memo, field)
        bullets = memo_list_items(value)
        content = '\n'.join(f'• {point}' for point in bullets) if bullets else memo_text(value)
        if content.strip():
            sections.append({'title': label, 'text': content})
    return sections


_CITATION_GROUP = re.compile(r'\[([^\[\]]+)\]')
_REF = re.compile(r'^[SCP]\d+$')


def cited_refs(sections):
    """Every [S1]/[C2]/[P1] ref the sections cite, in first-cited order."""
    refs = []
    for section in sections:
        for group in _CITATION_GROUP.findall(section.get('text') or ''):
            for part in group.split(','):
                ref = part.strip()
                if _REF.match(ref) and ref not in refs:
                    refs.append(ref)
    return refs


def evidence_cited_section(document, sections, principal):
    """
    What each cited ref is, and where in the deck it came from.

    The memo cites [S3]; without this a reader cannot tell that S3 is the
    "Raising $100,000 ..." line on page 1 under "1. Cover". Rebuilt from the
    same GroundedContext the memo was generated from (its items are ordered by
    stored insight confidence and id, which analysis does not change), and the
    slide heading comes from the stored insight's attribution -- metadata, not
    the chunk text. A ref the context no longer holds is shown as such, never
    dropped, so a stale citation is visible.
    """
    from zelda_api.grounded_context import GroundedContext
    from zelda_api.vector_models import IntelligenceInsight
    refs = cited_refs(sections)
    if not refs:
        return None
    items = {item.ref: item for item in GroundedContext.build(principal, document).items}
    insight_ids = [item.insight_id for item in items.values() if item.insight_id]
    headings = {
        pk: (attribution or '').replace('Extracted from: ', '', 1).strip()
        for pk, attribution in IntelligenceInsight.objects.filter(id__in=insight_ids)
        .values_list('id', 'source_attribution')
    }
    lines = []
    for ref in refs:
        item = items.get(ref)
        if item is None:
            lines.append(f'[{ref}] is not in the current evidence set for this report.')
            continue
        if item.kind == 'profile':
            lines.append(f'[{ref}] Profile · {item.statement}')
            continue
        where = []
        pages = sorted({s.page_number for s in item.sources if s.page_number})
        if pages:
            where.append('page ' + ', '.join(map(str, pages)))
        heading = headings.get(item.insight_id, '') if item.insight_id else ''
        if heading and heading != 'document':
            where.append(f'section "{heading}"')
        lines.append(f'[{ref}] {item.category}' + (f' · {", ".join(where)}' if where else '')
                     + f' · "{item.statement}"'
                     + (f' · source stated in the deck: "{item.stated_source}"' if item.stated_source else ''))
    return {'title': 'Evidence cited', 'text': '\n'.join(lines)}


_TRUTH_REPORT_NOT_LOADED = object()


def report_sections(order, key, principal, *, truth_report=_TRUTH_REPORT_NOT_LOADED, observations=None):
    """Render the stored engine outputs and the order's public web snapshot."""
    from zelda_api.firecrawl import report_section

    sections = _report_sections(order, key, principal, truth_report=truth_report, observations=observations)
    web = report_section(getattr(order, 'public_web_context', {}))
    if web:
        sections.append(web)
    return sections


def _report_sections(order, key, principal, *, truth_report, observations):
    if key == 'intelligence_memo':
        from zelda_api.ic_memo import zelda_report_observations
        memo = order.analysis_document.memo
        if observations is None:
            observations = zelda_report_observations(memo, order.analysis_document)
        noticed = '\n'.join(f'• {point}' for point in observations['noticed'])
        investigating = '\n'.join(
            f"• {item['topic']}" for item in observations['worth_investigating']
        )
        return [
            {
                'title': 'Executive Summary',
                'text': memo.executive_summary or 'Insufficient disclosed evidence.',
            },
            {
                'title': 'What Zelda Noticed',
                'text': noticed or 'The available evidence does not support an additional observation.',
            },
            {
                'title': 'Worth Investigating',
                'text': investigating or 'No additional investigation topic was established from the available evidence.',
            },
            {
                'title': 'Information Readiness',
                'text': memo.information_readiness or 'Insufficient disclosed evidence.',
            },
        ]
    if key == 'ic_memo':
        from zelda_api.ic_memo import MEMO_SECTIONS
        sections = deck_memo_sections(order.analysis_document.memo, {field for field, _ in MEMO_SECTIONS})
        if not sections:
            return [{'title': 'Pitch-deck analysis', 'text': 'The uploaded deck did not provide enough readable evidence for an IC Memo.'}]
        legend = evidence_cited_section(order.analysis_document, sections, principal)
        return sections + ([legend] if legend else [])
    if key == 'valuation':
        report = order.valuation_document.valuation_report
        return [{'title': title, 'text': getattr(report, field) or 'Insufficient disclosed evidence.'} for field, title in (
            ('business_overview', 'Business Overview'), ('financial_summary', 'Financial Summary'),
            ('risk_report', 'Risk Report'), ('valuation_summary', 'Valuation and Assumptions'))]
    if key == 'entity':
        from zelda_api.entity_verification import display_rows, unreachable_sources
        # Purchased reports describe the selected evidence's company, so rows
        # saved before the wording fix are reworded on display as well.
        sections = [{'title': row['check_label'], 'text':
                     f"{row.get('claim', '')}\n{row.get('evidence', '')}\nResult: {row['result_label']}\nSource: {row.get('source_url') or row.get('evidence_source', '')}"}
                    for row in display_rows(order.entity_report, evidence_subject=True)]
        unreachable = unreachable_sources(order.entity_report.findings or [])
        if unreachable:
            # A partial outage keeps every completed finding; say plainly which
            # sources did not answer, and that this is not a "not found".
            sections.insert(0, {'title': 'Sources not reached', 'text': (
                f"These public sources could not be reached when this report was generated: {', '.join(unreachable)}. "
                "Checks that depended on them are marked \"Couldn't check (source unavailable)\". "
                "That is about the connection, not the company: it does not mean a record was not found.\n"
                "The other findings in this report were completed.")})
        return sections
    document = order.analysis_document
    if truth_report is _TRUTH_REPORT_NOT_LOADED:
        truth_report = document.truthdeltareport_set.order_by('-created_at', '-id').first() if document else None
    return truth_delta_sections(document, truth_report, principal)


def truth_delta_sections(document, report, principal):
    """
    A saved Truth Delta, result first: verdict counts, then each claim with
    its verdict, the basis, and the source or an explicit source limitation.

    States come from GroundedContext unchanged (one verdict); only their
    wording is presentation (billing.templatetags.report_presentation).
    """
    from billing.templatetags.report_presentation import (
        evidence_amount, evidence_category, evidence_reason, evidence_role, evidence_state,
    )
    from zelda_api.grounded_context import GroundedContext
    from zelda_api.ic_memo import coverage_counts
    if not report:
        return [{'title': 'Result', 'text':
                 'No checkable claims were extracted from this evidence. This is not a finding about the company.'}]
    counts = coverage_counts(report.claim_stats())   # claims, as the sentence says
    sections = [{'title': 'Result', 'text': (
        f"{counts['verified']} supported · {counts['contradicted']} contradicted · "
        f"{counts['not_established']} not established, of {counts['total']} checked claims.\n"
        'Supported and contradicted mean an external source was compared with the claim. '
        'Not established means no comparison could be made; it does not mean the claim is false.')}]
    if report.summary:
        sections.append({'title': 'Evidence summary', 'text': report.summary})
    filename = document.filename or 'the selected evidence'
    context = GroundedContext.build(principal, document)
    for item in context.items:
        if item.kind != 'claim':
            continue
        lines = [f'Claim: {item.statement}']
        pages = sorted({s.page_number for s in item.sources if s.page_number})
        lines.append(f"From: {filename}" + (f", page {', '.join(map(str, pages))}" if pages else ''))
        if item.external:
            for value in item.external:
                detail = ', '.join(part for part in (value.period, value.registrant) if part)
                lines.append(f"Source: {value.source} — {evidence_amount(value.value, item.category, value.currency)}"
                             + (f' ({detail})' if detail else '') + f' · {evidence_role(value.role)}')
        else:
            lines.append('Source limitation: no external record was available to compare.')
        if item.reason:
            lines.append(f'Basis: {evidence_reason(item.reason)}')
        sections.append({'title': f'{evidence_category(item.category)} — {evidence_state(item.status)}',
                         'text': '\n'.join(lines)})
    return sections
