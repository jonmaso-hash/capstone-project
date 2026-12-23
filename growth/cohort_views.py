import json
from uuid import UUID

from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.http import HttpResponse, HttpResponseBadRequest
from django.views.decorators.http import require_POST

from .cohort_tracking import record
from .models import LaunchMember


@login_required
@require_POST
def browser_event(request):
    """Only UI observations are client writable; payments and roles never are."""
    if len(request.body) > 2048:
        return HttpResponseBadRequest()
    try:
        payload = json.loads(request.body)
        if not isinstance(payload, dict) or set(payload) - {'kind', 'key', 'session', 'page', 'seconds'}:
            raise ValueError()
        kind = payload['kind']
        if kind not in ('zelda_icon_click', 'zelda_panel_open', 'zelda_panel_close', 'zelda_panel_heartbeat'):
            raise ValueError()
        if not isinstance(payload['key'], str) or not isinstance(payload['session'], str):
            raise ValueError()
        key, session = str(UUID(payload['key'])), str(UUID(payload['session']))
        page = payload['page']
        if page not in ('dashboard', 'profile', 'deal_room', 'pricing', 'other'):
            raise ValueError()
        properties = {'session': session, 'page': page}
        if kind == 'zelda_panel_heartbeat':
            seconds = payload['seconds']
            if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not 0 <= seconds <= 60:
                raise ValueError()
            properties['seconds'] = round(seconds, 2)
        elif 'seconds' in payload:
            raise ValueError()
    except (ValueError, TypeError, KeyError, UnicodeDecodeError):
        return HttpResponseBadRequest()
    if not LaunchMember.objects.filter(user=request.user, cohort__enabled=True).exists():
        return HttpResponse(status=204)
    try:
        bucket = f'launch-events:{request.user.pk}'
        if cache.add(bucket, 1, timeout=60):
            count = 1
        else:
            try:
                count = cache.incr(bucket)
            except ValueError:
                cache.add(bucket, 1, timeout=60)
                count = 1
        if count > 120:
            return HttpResponse(status=429)
    except Exception:
        return HttpResponse(status=503)
    record(request.user.pk, kind, key, source='browser', **properties)
    return HttpResponse(status=204)
