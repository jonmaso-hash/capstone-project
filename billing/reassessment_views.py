"""Owner-only Complete Bundle reassessment, with explicit CSRF-protected approval."""
import uuid

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from zelda_api.principal import Principal

from .models import BundleReassessment, ZeldaOrder
from .reassessment import authorize_order, fingerprint, subject_for_order, validate_pair


def _order(request, order_id):
    order = get_object_or_404(ZeldaOrder.objects.select_related(
        'user', 'source_document', 'analysis_document'), pk=order_id, user=request.user)
    principal = Principal.from_request(request, 'bundle reassessment')
    authorize_order(order, principal)
    return order, principal


@login_required
@never_cache
def index(request, order_id):
    order, principal = _order(request, order_id)
    subject = subject_for_order(order)
    counterparties = []
    if subject:
        from matchmaking.models import BuyerApplication, InvestorApplication
        model = InvestorApplication if subject._meta.model_name == 'application' else BuyerApplication
        for counterparty in model.objects.discoverable().filter(review_status='APPROVED', user__is_active=True):
            pair = ({'founder': subject, 'investor': counterparty} if model is InvestorApplication
                    else {'seller': subject, 'buyer': counterparty})
            try:
                validate_pair(BundleReassessment(order=order, **pair), principal)
                counterparties.append(counterparty)
            except PermissionDenied:
                continue
    previews = []
    for record in order.reassessments.select_related('founder__user', 'investor__user', 'seller__user', 'buyer__user').order_by('-created_at'):
        try:
            validate_pair(record, principal)
            previews.append(record)
        except PermissionDenied:
            continue
    return render(request, 'billing/reassessment_index.html', {
        'order': order, 'subject': subject, 'counterparties': counterparties,
        'previews': previews,
    })


@login_required
@require_POST
@never_cache
def create(request, order_id):
    from .tasks import prepare_bundle_reassessment
    order, principal = _order(request, order_id)
    if principal.read_only:
        raise PermissionDenied('Read-only session.')
    subject = subject_for_order(order)
    if not subject or request.POST.get('confirm_subject') != 'yes':
        raise PermissionDenied('Confirm that the evidence describes your company profile.')
    from matchmaking.models import BuyerApplication, InvestorApplication
    venture = subject._meta.model_name == 'application'
    model = InvestorApplication if venture else BuyerApplication
    try:
        counterparty_id = int(request.POST.get('counterparty', ''))
    except (TypeError, ValueError):
        raise Http404()
    counterparty = get_object_or_404(model, pk=counterparty_id)
    pair = ({'founder': subject, 'investor': counterparty} if venture else {'seller': subject, 'buyer': counterparty})
    validate_pair(BundleReassessment(order=order, **pair), principal)
    with transaction.atomic():
        # Serialize requests for this order, including first-creation races.
        ZeldaOrder.objects.select_for_update().get(pk=order.pk)
        record, created = BundleReassessment.objects.get_or_create(order=order, **pair)
        if created or record.status == 'failed' or (
                record.status != 'queued' and fingerprint(record, principal) != record.input_fingerprint):
            if record.snapshot:
                record.history = [*record.history, {
                    'snapshot': record.snapshot, 'fingerprint': record.input_fingerprint,
                    'status': record.status, 'saved_at': record.updated_at.isoformat(),
                }]
            record.generation = uuid.uuid4()
            record.status, record.snapshot, record.applied_at = 'queued', {}, None
            record.save(update_fields=['generation', 'status', 'snapshot', 'history', 'applied_at', 'updated_at'])
            def queue():
                try:
                    prepare_bundle_reassessment.delay(record.pk, str(record.generation))
                except Exception:
                    BundleReassessment.objects.filter(pk=record.pk, generation=record.generation, status='queued').update(status='failed')
            transaction.on_commit(queue)
    return redirect('billing:bundle_reassessment_detail', order_id=order.pk, pk=record.pk)


@login_required
@never_cache
def detail(request, order_id, pk):
    order, principal = _order(request, order_id)
    record = get_object_or_404(order.reassessments.select_related('founder__user', 'investor__user', 'seller__user', 'buyer__user'), pk=pk)
    validate_pair(record, principal)
    stale = bool(record.input_fingerprint and fingerprint(record, principal) != record.input_fingerprint)
    data = record.snapshot
    # The internal continuous score is never a public percentage promise.
    from matchmaking.match_score import Band
    original = Band[data['original']['band']].label if data else None
    proposed = Band[data['proposed']['band']].label if data else None
    # Presentation only: the saved comparison input remains byte-for-byte
    # unchanged. An old, stale snapshot cannot establish its former full text.
    context = (data.get('semantic_comparison') or {}).get('context', '')
    description = ' '.join((record.founder.description or '').split()) if record.founder_id else ''
    context_truncated = bool(context and not stale and len(description) > len(context)
                             and description.startswith(context))
    response = render(request, 'billing/reassessment_detail.html', {
        'order': order, 'record': record, 'data': data, 'stale': stale,
        'original_band': original, 'proposed_band': proposed,
        'context_truncated': context_truncated,
        'improved': bool(data and (data['proposed']['band'] != data['original']['band']
                                 or data['proposed']['score'] > data['original']['score'])),
        'download': request.GET.get('download') == '1',
    })
    if request.GET.get('download') == '1':
        response['Content-Disposition'] = f'attachment; filename="zelda-reassessment-{record.pk}.html"'
    return response


@login_required
@never_cache
def original_report(request, order_id, pk):
    """The exact Truth Delta document captured for this comparison."""
    order, principal = _order(request, order_id)
    record = get_object_or_404(order.reassessments, pk=pk)
    sections = record.snapshot.get('original_truth_delta_sections')
    if sections is None:
        raise Http404()
    download = request.GET.get('download') == '1'
    response = render(request, 'billing/zelda_report.html', {
        'order': order, 'report_name': 'Truth Delta Report — reassessment source version',
        'sections': sections, 'printable_bundle_report': True, 'download': download,
        'source_version': record.snapshot.get('truth_delta_report_id'),
        'evidence_filename': record.snapshot.get('evidence_filename'),
    })
    if download:
        response['Content-Disposition'] = f'attachment; filename="zelda-truth-delta-reassessment-{record.pk}.html"'
    return response


@login_required
@require_POST
@never_cache
def decide(request, order_id, pk):
    order, principal = _order(request, order_id)
    if principal.read_only:
        raise PermissionDenied('Read-only session.')
    decision = request.POST.get('decision')
    if decision not in ('apply', 'keep'):
        return HttpResponse('Choose Apply update or keep the original alignment.', status=400)
    with transaction.atomic():
        record = get_object_or_404(order.reassessments.select_for_update().select_related(
            'founder__user', 'investor__user', 'seller__user', 'buyer__user'), pk=pk)
        validate_pair(record, principal)
        if record.status not in ('preview', 'applied', 'kept') or not record.snapshot:
            return HttpResponse('The preview is not ready.', status=409)
        if fingerprint(record, principal) != record.input_fingerprint:
            return HttpResponse('Evidence or profiles changed. Prepare a fresh preview before deciding.', status=409)
        # Exact preview/version being approved; a stale browser form cannot
        # approve a replacement preview made in a different tab.
        if request.POST.get('fingerprint') != record.input_fingerprint:
            return HttpResponse('The preview changed. Reload it before deciding.', status=409)
        new_status = 'applied' if decision == 'apply' else 'kept'
        if record.status != new_status:
            record.history = [*record.history, {
                'snapshot': record.snapshot, 'fingerprint': record.input_fingerprint,
                'status': record.status, 'saved_at': record.updated_at.isoformat(),
            }]
        record.status = new_status
        record.applied_at = (record.applied_at or timezone.now()) if decision == 'apply' else None
        record.save(update_fields=['status', 'history', 'applied_at', 'updated_at'])
    messages.success(request, 'Your private comparison was updated.' if decision == 'apply' else 'Your original alignment was kept.')
    return redirect('billing:bundle_reassessment_detail', order_id=order.pk, pk=record.pk)
