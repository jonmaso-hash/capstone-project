"""Private feedback on completed reports; never changes analysis or scoring."""
from django.contrib.auth.decorators import login_required
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from .models import ReportFeedback, ZeldaOrder
from .zelda_catalog import REPORTS


def feedback_url(*, order=None, document=None, report_key):
    if order is not None:
        return reverse('billing:zelda_report_feedback', args=[order.pk, report_key])
    return reverse('billing:document_report_feedback', args=[document.pk, report_key])


def document_report_ready(user, document, report_key):
    """Match the report's viewing gate before disclosing readiness or a vote."""
    from zelda_api.document_access import document_is_visible_to
    from zelda_api.ic_memo import can_view_ic_memo
    from zelda_api.truth_delta_models import TruthDeltaReport

    # Paid external subjects are read and rated through their private order.
    if document.is_external_subject:
        raise Http404()
    if report_key == 'valuation':
        if document.document_type != 'business_valuation' or not (user == document.uploaded_by or user.is_staff):
            raise Http404()
        return document.valuation_tier == 'full' and hasattr(document, 'valuation_report')
    if report_key == 'ic_memo':
        from matchmaking.models import Application
        application = Application.objects.filter(user=document.uploaded_by).first()
        if document.document_type != 'pitch_deck' or not application or not can_view_ic_memo(user, application):
            raise Http404()
        return document.status == 'analyzed' and hasattr(document, 'memo')
    if report_key == 'truth_delta':
        if not document_is_visible_to(user, document):
            raise Http404()
        if document.is_hidden_by_staff and not (user == document.uploaded_by or user.is_staff):
            raise Http404()
        return document.verification_state == document.COMPLETE and TruthDeltaReport.objects.filter(document=document).exists()
    if report_key == 'intelligence_memo':
        if not document_is_visible_to(user, document):
            raise Http404()
        if not (user.is_staff or getattr(user, 'match_investor_profile', None)):
            raise Http404()
        return document.status == 'analyzed' and hasattr(document, 'memo')
    raise Http404()


def _response(request, *, ready, report_key, order=None, document=None):
    target = {'user': request.user, 'report_key': report_key, 'order': order, 'document': document}
    if request.method == 'POST':
        if not ready:
            return JsonResponse({'error': 'This report is not ready for feedback yet.'}, status=409)
        vote = request.POST.get('will_use')
        comment = request.POST.get('comment', '')
        if vote not in ('yes', 'no') or len(comment) > 2000:
            return JsonResponse({'error': 'Choose Yes or No and keep comments within 2,000 characters.'}, status=400)
        feedback, _ = ReportFeedback.objects.update_or_create(
            **target, defaults={'will_use': vote == 'yes', 'comment': comment.strip()},
        )
    else:
        feedback = ReportFeedback.objects.filter(**target).first() if ready else None
    return JsonResponse({
        'ready': ready,
        'will_use': ('yes' if feedback.will_use else 'no') if feedback else None,
        'comment': feedback.comment if feedback else '',
    })


@never_cache
@login_required
@require_http_methods(['GET', 'POST'])
def order_feedback(request, order_id, report_key):
    order = get_object_or_404(ZeldaOrder, pk=order_id, user=request.user)
    if report_key not in REPORTS or report_key not in order.reports:
        raise Http404()
    ready = order.status == 'ready' and order.paid_at is not None
    return _response(request, ready=ready, report_key=report_key, order=order)


@never_cache
@login_required
@require_http_methods(['GET', 'POST'])
def document_feedback(request, document_id, report_key):
    from zelda_api.vector_models import DocumentSource
    document = get_object_or_404(DocumentSource, pk=document_id)
    ready = document_report_ready(request.user, document, report_key)
    return _response(request, ready=ready, report_key=report_key, document=document)
