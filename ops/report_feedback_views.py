"""Staff review of report-use intent and optional comments."""
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from billing.models import ReportFeedback
from .views import _staff_required


@never_cache
@login_required
@require_safe
def report_feedback(request):
    guard = _staff_required(request)
    if guard:
        return guard

    report_choices = ReportFeedback._meta.get_field('report_key').choices
    selected_report = request.GET.get('report', '')
    selected_answer = request.GET.get('answer', '')
    query = request.GET.get('q', '').strip()[:200]
    comments_only = request.GET.get('comments') == '1'
    feedback = ReportFeedback.objects.all()
    if selected_report in dict(report_choices):
        feedback = feedback.filter(report_key=selected_report)
    else:
        selected_report = ''
    if selected_answer in ('yes', 'no'):
        feedback = feedback.filter(will_use=selected_answer == 'yes')
    else:
        selected_answer = ''
    if comments_only:
        feedback = feedback.exclude(comment='')
    if query:
        feedback = feedback.filter(
            Q(comment__icontains=query) | Q(user__username__icontains=query)
            | Q(user__email__icontains=query)
        )

    totals = feedback.aggregate(
        total=Count('pk'), yes=Count('pk', filter=Q(will_use=True)),
        no=Count('pk', filter=Q(will_use=False)),
    )
    totals['yes_percent'] = round(totals['yes'] * 100 / totals['total'], 1) if totals['total'] else None
    summaries = []
    for row in feedback.order_by().values('report_key').annotate(
        total=Count('pk'), yes=Count('pk', filter=Q(will_use=True)),
        no=Count('pk', filter=Q(will_use=False)),
    ).order_by('report_key'):
        row['label'] = dict(report_choices).get(row['report_key'], row['report_key'])
        row['yes_percent'] = round(row['yes'] * 100 / row['total'], 1)
        summaries.append(row)

    rows = feedback.select_related('user', 'order__source_document', 'document').order_by('-updated_at', '-pk')
    page = Paginator(rows, 25).get_page(request.GET.get('page'))
    filters = request.GET.copy()
    filters.pop('page', None)
    return render(request, 'ops/report_feedback.html', {
        'ops_section': 'report_feedback', 'totals': totals, 'summaries': summaries,
        'feedback_page': page, 'filter_query': filters.urlencode(),
        'report_choices': report_choices, 'selected_report': selected_report,
        'selected_answer': selected_answer, 'query': query, 'comments_only': comments_only,
    })
