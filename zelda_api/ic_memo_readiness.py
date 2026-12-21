"""
IC Memo worker readiness: new IC Memo checkout opens only when the workers that can run IC Memo work are verified.

A paid IC Memo's memo stage is written by a Celery worker with the evidence renderer
(ZELDA_IC_MEMO_EVIDENCE_RENDERER, zelda_api.evidence_memo). A setting on the web process cannot establish what the
workers run, so the workers report it themselves:

* Each worker runs an offline renderer self-test (`renderer_self_test`: a fixed in-memory deck through the real
  renderer; no database, no model call, no network) on start and every ZELDA_IC_MEMO_READINESS_REFRESH_SECONDS, and
  writes one IcMemoWorkerReadiness row: its hostname, RELEASE_SHA, renderer flag, self-test result, whether it consumes
  the IC Memo queue, and which workers answered its broadcast ping (zelda_api.worker_readiness).
* A worker subscribes to the IC Memo queue (IC_MEMO_QUEUE) only when its renderer is on and its self-test passed.
  The memo stage of a paid IC Memo order is routed to that queue (`route_task`), and refuses to run on a worker that
  is not renderer-ready (`require_renderer`) rather than writing a memo without the renderer.
* `checkout_readiness` (web) opens new checkout only with ZELDA_IC_MEMO_ENABLED, a RELEASE_SHA, and fresh readiness
  (younger than ZELDA_IC_MEMO_READINESS_TTL_SECONDS) in which every live worker -- every fresh row and every worker any
  fresh row saw answer its ping -- reports this release, at least one worker consumes the IC Memo queue, and every
  worker that consumes it passed. Anything missing, stale, failed, mismatched or unreadable keeps IC Memo Coming Soon.

Closing checkout never touches an existing order: payment confirmation, fulfillment, retry, Library and print do not
read this module's gate.
"""
import logging
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

logger = logging.getLogger(__name__)

IC_MEMO_QUEUE = 'ic_memo'
MEMO_TASK = 'zelda_api.tasks.generate_intelligence_memo'


# ---- settings ---------------------------------------------------------------------------------------------------
def release_sha():
    return (getattr(settings, 'RELEASE_SHA', '') or '').strip()


def ttl_seconds():
    return int(getattr(settings, 'ZELDA_IC_MEMO_READINESS_TTL_SECONDS', 60))


def refresh_seconds():
    return int(getattr(settings, 'ZELDA_IC_MEMO_READINESS_REFRESH_SECONDS', 20))


def intervals_problem():
    """A refresh interval that cannot keep a row fresh is a configuration error, and the gate stays closed."""
    ttl, refresh = ttl_seconds(), refresh_seconds()
    if refresh <= 0 or ttl <= 0:
        return 'readiness intervals must be positive'
    if refresh * 2 > ttl:
        return f'refresh interval {refresh}s must be at most half the expiry {ttl}s'
    return ''


# ---- offline renderer self-test ---------------------------------------------------------------------------------
_SELF_TEST_STATEMENT = 'Annual recurring revenue (ARR): $840,000 as of September 30, 2026'


def _self_test_context():
    from types import SimpleNamespace
    from .grounded_context import GroundedItem, SourceRef, SELF_REPORTED
    items = (
        GroundedItem(ref='C1', kind='claim', category='revenue', statement=_SELF_TEST_STATEMENT, status=SELF_REPORTED,
                     sources=(SourceRef(document_id=0, page_number=4),), value=840000.0, claim_id=1),
        GroundedItem(ref='S1', kind='statement', category='Revenue', statement=_SELF_TEST_STATEMENT,
                     status=SELF_REPORTED, sources=(SourceRef(document_id=0, page_number=4),), insight_id=1),
        GroundedItem(ref='S2', kind='statement', category='Customers', statement='11 paying customers',
                     status=SELF_REPORTED, sources=(SourceRef(document_id=0, page_number=4),), insight_id=2),
    )
    evidence = dict(
        claims=[dict(id=1, category='revenue', value=840000.0, period_kind='point_in_time', page=4,
                     sentence=_SELF_TEST_STATEMENT)],
        checks=[dict(claim_id=1, state='unverified', reason='no_external_evidence')],
        check_engine='self-test', deck_text=f'[[zelda:page 4]]\n{_SELF_TEST_STATEMENT}\n11 paying customers\n')
    return SimpleNamespace(document_id=0, items=items, evidence=evidence)


def renderer_self_test():
    """(passed, detail): the evidence renderer writes every section from a fixed deck, and the revenue figure is cited
    to its record with its recorded check outcome. Pure: no database, model call or network."""
    try:
        from .evidence_memo import SECTION_FIELDS, evidence_sections
        sections = evidence_sections(_self_test_context())
        missing = [field for _, field in SECTION_FIELDS if not (sections.get(field) or '').strip()]
        if missing:
            return False, f'renderer wrote no text for {", ".join(missing)}'
        financial = sections['financial_analysis']
        if '$840,000' not in financial or '[S1]' not in financial or '[C1]' not in ' '.join(sections.values()):
            return False, 'renderer output does not cite the self-test figure to its record and check'
        return True, f'{len(sections)} sections rendered'
    except Exception as exc:  # a broken renderer is a failed self-test, never a crash of the worker
        return False, f'self-test raised {type(exc).__name__}: {exc}'


_worker_state = {}


def worker_renderer_ready(refresh=False):
    """This process may write IC Memos: renderer on and self-test passed. Cached per process; the heartbeat refreshes it.
    The release is not part of it: the gate compares each worker's reported release with the web's."""
    if refresh or 'ready' not in _worker_state:
        passed, detail = renderer_self_test()
        enabled = bool(getattr(settings, 'ZELDA_IC_MEMO_EVIDENCE_RENDERER', False))
        _worker_state.update(enabled=enabled, passed=passed, detail=detail,
                             ready=enabled and passed)
    return _worker_state['ready']


def worker_state():
    worker_renderer_ready()
    return dict(_worker_state)


# ---- which work needs the renderer ------------------------------------------------------------------------------
def requires_renderer(document_id):
    """The document is the analysis of a paid IC Memo order: its memo must come from the evidence renderer."""
    from billing.models import ZeldaOrder
    reports = ZeldaOrder.objects.filter(analysis_document_id=document_id, paid_at__isnull=False).values_list(
        'reports', flat=True)
    return any('ic_memo' in (r or ()) for r in reports)


class RendererUnavailable(RuntimeError):
    """A paid IC Memo reached a worker that is not renderer-ready. No memo is written."""


def require_renderer(document_id):
    # Re-run the self-test for each paid memo (about 2 ms) rather than trust the heartbeat's cached result: a renderer
    # that broke since the last heartbeat refuses here, and the answer never depends on what this process did before.
    if requires_renderer(document_id) and not worker_renderer_ready(refresh=True):
        state = worker_state()
        raise RendererUnavailable(
            'IC Memo renderer is not available on this worker (renderer '
            f'{"on" if state["enabled"] else "off"}, self-test {"passed" if state["passed"] else "failed"}, '
            f'release {release_sha()[:7] or "unknown"}); no memo was written.')


def route_task(name, args, kwargs, options, task=None, **kw):
    """Celery router (CELERY_TASK_ROUTES): a paid IC Memo's memo stage goes to the IC Memo queue, which only
    renderer-ready workers consume. Everything else keeps its default queue."""
    if name != MEMO_TASK:
        return None
    document_id = (args or [None])[0] if args else (kwargs or {}).get('document_id')
    try:
        if document_id is not None and requires_renderer(document_id):
            return {'queue': IC_MEMO_QUEUE}
    except Exception:
        # Unroutable here: the default queue, where require_renderer still refuses a worker that is not ready.
        logger.exception('Could not route the memo stage for document %s', document_id)
    return None


# ---- what workers report ----------------------------------------------------------------------------------------
def record_heartbeat(hostname, consumes_queue, census, census_ok, started=False):
    from .readiness_models import IcMemoWorkerReadiness
    state = worker_state()
    now = timezone.now()
    defaults = dict(release_sha=release_sha(), renderer_enabled=state['enabled'], self_test_passed=state['passed'],
                    self_test_detail=state['detail'][:1000], consumes_ic_memo_queue=consumes_queue,
                    census=sorted(census or ()), census_ok=census_ok, recorded_at=now, stopped_at=None)
    if started:
        defaults['started_at'] = now
    row, created = IcMemoWorkerReadiness.objects.update_or_create(
        hostname=hostname, defaults=defaults, create_defaults={**defaults, 'started_at': now})
    return row


def mark_stopped(hostname):
    from .readiness_models import IcMemoWorkerReadiness
    IcMemoWorkerReadiness.objects.filter(hostname=hostname).update(stopped_at=timezone.now(),
                                                                   consumes_ic_memo_queue=False)


# ---- the gate (web) ---------------------------------------------------------------------------------------------
def checkout_readiness(now=None):
    """(open, reason). Fail closed: any doubt keeps IC Memo Coming Soon."""
    if not getattr(settings, 'ZELDA_IC_MEMO_ENABLED', False):
        return False, 'ZELDA_IC_MEMO_ENABLED is off'
    sha = release_sha()
    if not sha:
        return False, 'RELEASE_SHA is not set on web'
    problem = intervals_problem()
    if problem:
        return False, problem
    try:
        from .readiness_models import IcMemoWorkerReadiness
        now = now or timezone.now()
        fresh = list(IcMemoWorkerReadiness.objects.filter(
            recorded_at__gte=now - timedelta(seconds=ttl_seconds()), stopped_at__isnull=True))
    except Exception as exc:
        logger.exception('IC Memo readiness could not be read')
        return False, f'readiness unreadable: {type(exc).__name__}'
    if not fresh:
        return False, f'no worker readiness in the last {ttl_seconds()}s'
    other = sorted(r.hostname for r in fresh if r.release_sha != sha)
    if other:
        return False, f'worker(s) on another release: {", ".join(other)}'
    consumers = [r for r in fresh if r.consumes_ic_memo_queue]
    if not consumers:
        return False, 'no live worker consumes the IC Memo queue'
    failing = sorted(r.hostname for r in consumers if not (r.renderer_enabled and r.self_test_passed))
    if failing:
        return False, f'IC Memo worker(s) not renderer-ready: {", ".join(failing)}'
    if not any(r.census_ok for r in fresh):
        return False, 'no worker could list the live workers'
    # Two live workers answering under one name (EC2 reuses --hostname across releases) would hide the second
    # behind the first's row: the census keeps every reply, and a repeated name closes the gate.
    repeated = sorted({h for r in fresh if r.census_ok for h in (r.census or ()) if r.census.count(h) > 1})
    if repeated:
        return False, f'more than one live worker named {", ".join(repeated)}'
    known = {r.hostname for r in fresh}
    unknown = sorted({h for r in fresh if r.census_ok for h in (r.census or ())} - known)
    if unknown:
        return False, f'live worker(s) without fresh readiness: {", ".join(unknown)}'
    return True, f'{len(consumers)} IC Memo worker(s) ready on {sha[:7]}'


def ic_memo_checkout_open():
    return checkout_readiness()[0]
