"""
Celery worker hooks for IC Memo readiness (see zelda_api.ic_memo_readiness).

Readiness does not depend on Celery beat (the EC2 deployment runs a single worker container and, per its deploy
notes, no beat): each worker refreshes its own row from a daemon thread in its main process every
ZELDA_IC_MEMO_READINESS_REFRESH_SECONDS. The heartbeat shows the worker process is alive and what it runs, not that
its consumer is healthy: a hung consumer still waits on IC Memo jobs, which monitor_zelda_order then fails with a
retry.
If the worker stops abruptly the thread dies with it and its row goes stale after ZELDA_IC_MEMO_READINESS_TTL_SECONDS;
a clean stop marks the row stopped at once.
"""
import logging
import socket
import threading

from celery import signals

logger = logging.getLogger(__name__)

_state = {'thread': None, 'stop': None, 'hostname': None, 'consumer': None, 'consuming': False}


def _census(app):
    """Hostnames of every worker that answers a broadcast ping, one per reply (a repeated name is kept). (names, ok)."""
    try:
        replies = app.control.ping(timeout=1.0) or []
        return sorted(name for reply in replies for name in reply), True
    except Exception:
        logger.exception('IC Memo readiness: worker census failed')
        return [], False


def _sync_queue(consumer, ready):
    """Consume the IC Memo queue only while this worker is renderer-ready."""
    from .ic_memo_readiness import IC_MEMO_QUEUE
    if consumer is None or ready == _state['consuming']:
        return
    try:
        if ready:
            consumer.add_task_queue(IC_MEMO_QUEUE)
        else:
            consumer.cancel_task_queue(IC_MEMO_QUEUE)
        _state['consuming'] = ready
    except Exception:
        logger.exception('IC Memo readiness: could not %s the IC Memo queue', 'join' if ready else 'leave')


def beat_once(app, hostname, consumer=None, started=False):
    """One readiness refresh: self-test, census, row; on start (the worker's main thread) also the IC Memo queue
    subscription. Kombu consumers are not thread-safe, so the heartbeat thread never changes the subscription: a
    self-test that later fails is reported on the row (closing checkout) and require_renderer refuses the work."""
    from django.db import close_old_connections
    from .ic_memo_readiness import record_heartbeat, worker_renderer_ready
    ready = worker_renderer_ready(refresh=True)
    if started:
        _sync_queue(consumer, ready)
    census, census_ok = _census(app)
    try:
        return record_heartbeat(hostname, _state['consuming'], census, census_ok, started=started)
    finally:
        close_old_connections()


def _loop(app, hostname, consumer, stop):
    from .ic_memo_readiness import refresh_seconds
    while not stop.wait(refresh_seconds()):
        try:
            beat_once(app, hostname)
        except Exception:
            logger.exception('IC Memo readiness: heartbeat failed for %s', hostname)


@signals.worker_ready.connect(dispatch_uid='zelda_api.ic_memo_readiness.worker_ready')
def on_worker_ready(sender=None, **kwargs):
    consumer = sender
    hostname = getattr(consumer, 'hostname', None) or f'celery@{socket.gethostname()}'
    app = getattr(consumer, 'app', None)
    if app is None:
        from config.celery import app
    if _state['stop'] is not None:  # worker_ready fires once per worker; never leave two loops running
        _state['stop'].set()
    _state.update(hostname=hostname, consumer=consumer, consuming=False)
    try:
        row = beat_once(app, hostname, consumer, started=True)
        logger.info('IC Memo readiness for %s: renderer %s, self-test %s, release %s, IC Memo queue %s', hostname,
                    'on' if row.renderer_enabled else 'off', 'passed' if row.self_test_passed else 'failed',
                    row.release_sha[:7] or 'unknown', 'joined' if row.consumes_ic_memo_queue else 'not joined')
    except Exception:
        logger.exception('IC Memo readiness: first heartbeat failed for %s', hostname)
    stop = threading.Event()
    thread = threading.Thread(target=_loop, args=(app, hostname, consumer, stop), name='ic-memo-readiness',
                              daemon=True)
    _state.update(thread=thread, stop=stop)
    thread.start()


@signals.worker_shutting_down.connect(dispatch_uid='zelda_api.ic_memo_readiness.worker_shutting_down')
@signals.worker_shutdown.connect(dispatch_uid='zelda_api.ic_memo_readiness.worker_shutdown')
def on_worker_shutting_down(**kwargs):
    """A clean stop or restart stops counting at once: on TERM/INT before in-flight tasks finish
    (worker_shutting_down), and on any other orderly exit such as a remote shutdown (worker_shutdown)."""
    if _state['stop'] is not None:
        _state['stop'].set()
    if _state['hostname']:
        # Written from a short-lived thread with its own database connection: this receiver can run inside a signal
        # handler on the main thread, which may be in the middle of its own database call.
        writer = threading.Thread(target=_mark_stopped, args=(_state['hostname'],), name='ic-memo-readiness-stop')
        writer.start()
        writer.join(timeout=5)


def _mark_stopped(hostname):
    from django.db import connection
    from .ic_memo_readiness import mark_stopped
    try:
        mark_stopped(hostname)
    except Exception:
        logger.exception('IC Memo readiness: could not mark %s stopped', hostname)
    finally:
        connection.close()
