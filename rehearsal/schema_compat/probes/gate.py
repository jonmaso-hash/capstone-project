"""IC Memo flags and gate as this image sees them; works on images that predate the readiness module."""
from _boot import emit
from billing.zelda_catalog import is_coming_soon
from django.conf import settings

out = {k: getattr(settings, k, '<absent>') for k in ('ZELDA_IC_MEMO_ENABLED', 'ZELDA_IC_MEMO_EVIDENCE_RENDERER',
                                                      'RELEASE_SHA')}
out['ic_memo_coming_soon'] = is_coming_soon('ic_memo')
try:
    from zelda_api.ic_memo_readiness import checkout_readiness
    out['gate_open'], out['gate_reason'] = checkout_readiness()
    from zelda_api.readiness_models import IcMemoWorkerReadiness
    out['rows'] = [dict(hostname=r.hostname, release=r.release_sha, renderer=r.renderer_enabled,
                        self_test=r.self_test_passed, consumes_ic_memo=r.consumes_ic_memo_queue,
                        age_s=round((__import__('django.utils.timezone', fromlist=['now']).now() - r.recorded_at)
                                    .total_seconds(), 1), stopped=r.stopped_at is not None)
                   for r in IcMemoWorkerReadiness.objects.order_by('hostname')]
except ImportError:
    out['gate_open'], out['gate_reason'] = None, 'readiness module absent (release before 31b09f6)'
emit(out)
