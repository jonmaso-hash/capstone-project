"""REHEARSAL probe (run in the web container): the IC Memo checkout gate as web sees it, and every readiness row."""
import json

import django

django.setup()
from django.conf import settings  # noqa: E402
from django.utils import timezone  # noqa: E402

from billing.zelda_catalog import is_coming_soon  # noqa: E402
from zelda_api.ic_memo_readiness import checkout_readiness, ttl_seconds  # noqa: E402
from zelda_api.readiness_models import IcMemoWorkerReadiness  # noqa: E402

now = timezone.now()
is_open, reason = checkout_readiness()
rows = []
for r in IcMemoWorkerReadiness.objects.order_by('hostname'):
    age = (now - r.recorded_at).total_seconds()
    rows.append(dict(hostname=r.hostname, release=r.release_sha, renderer=r.renderer_enabled,
                     self_test=r.self_test_passed, consumes_ic_memo=r.consumes_ic_memo_queue,
                     census_ok=r.census_ok, census=r.census, age_s=round(age, 1),
                     fresh=age <= ttl_seconds() and r.stopped_at is None, stopped=r.stopped_at is not None,
                     detail=(r.self_test_detail or '')[:120]))
print(json.dumps(dict(at=now.strftime('%H:%M:%SZ'), gate_open=is_open, reason=reason,
                      web_release=settings.RELEASE_SHA, web_flag=settings.ZELDA_IC_MEMO_ENABLED,
                      coming_soon=is_coming_soon('ic_memo'), rows=rows)))
