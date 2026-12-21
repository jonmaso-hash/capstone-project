"""
Celery worker hooks for IC Memo readiness (see zelda_api.ic_memo_readiness).

Readiness does not depend on Celery beat (the EC2 deployment runs a single worker container and, per its deploy
notes, no beat): each worker refreshes its own row from a daemon thread in its main process every
ZELDA_IC_MEMO_READINESS_REFRESH_SECONDS. The heartbeat shows the worker process is alive and what it runs, not that
its consumer is healthy: a hung consumer still waits on IC Memo jobs, which monitor_zelda_order then fails with a
retry.
If the worker stops abruptly the thread dies with it and its row goes stale after ZELDA_IC_MEMO_READINESS_TTL_SECONDS;
a clean stop marks the row stopped at once.

The row reports the IC Memo queue subscription the worker actually has, read from its task consumer, not the one
these hooks asked for: a worker started with -Q naming the queue, or re-subscribed by a broker reconnect, counts as a
consumer, so a consumer that is not renderer-ready closes checkout. Before the consumer starts, a worker that is not
renderer-ready also drops the queue from its own selection, so it does not take IC Memo work in the first place.
At runtime, joining the queue (a remote add_consumer, or anything else that calls Consumer.add_task_queue) re-runs
the self-test and is refused unless it passes; the add_consumer reply then reports the refusal. A broker reconnect
rebuilds the task consumer from the worker's queue selection without add_task_queue, so every consumer (re)start
re-runs the self-test first and drops the queue from the selection if it fails: a worker whose renderer broke after
it joined does not get the queue back. It rejoins only when restarted renderer-ready. Other queues and queue
inspection are unaffected. The heartbeat's report of the real subscription stays as the backstop.
"""
import functools
import logging
import socket
import threading

from celery import signals

logger = logging.getLogger(__name__)

_state = {'thread': None, 'stop': None, 'hostname': None, 'consumer': None}


def _census(app):
    """Hostnames of every worker that answers a broadcast ping, one per reply (a repeated name is kept). (names, ok)."""
    try:
        replies = app.control.ping(timeout=1.0) or []
        return sorted(name for reply in replies for name in reply), True
    except Exception:
        logger.exception('IC Memo readiness: worker census failed')
        return [], False


def _subscription(consumer):
    """Names of the queues this worker's task consumer consumes now, or None when they cannot be read."""
    try:
        return frozenset(q.name for q in consumer.task_consumer.queues)
    except Exception:
        return None


def _consumes_ic_memo(consumer, ready):
    """What the row reports: the actual subscription. When it cannot be read, a renderer-ready worker reports False (it
    cannot open checkout on an unread subscription) and any other worker reports True (it keeps checkout closed)."""
    from .ic_memo_readiness import IC_MEMO_QUEUE
    names = _subscription(consumer) if consumer is not None else None
    if names is None:
        return not ready
    return IC_MEMO_QUEUE in names


def names_ic_memo(queue, exchange=None, routing_key=None):
    """A queue change that would deliver IC Memo work: the queue itself, or a queue bound to its exchange or key."""
    from .ic_memo_readiness import IC_MEMO_QUEUE
    return IC_MEMO_QUEUE in (str(queue or ''), str(exchange or ''), str(routing_key or ''))


def may_join_ic_memo():
    """Re-run the self-test now: a join is allowed only while this worker is renderer-ready."""
    from .ic_memo_readiness import worker_renderer_ready
    return worker_renderer_ready(refresh=True)


def drop_ic_memo_unless_ready(app, hostname, when):
    """Before a task consumer is built from the queue selection: keep the IC Memo queue in it only if the self-test
    passes now. True when the queue was dropped."""
    from .ic_memo_readiness import IC_MEMO_QUEUE
    queues = app.amqp.queues
    if IC_MEMO_QUEUE not in queues.consume_from or may_join_ic_memo():
        return False
    queues.deselect(IC_MEMO_QUEUE)
    logger.warning('IC Memo readiness: %s is not renderer-ready at %s; it will not consume the IC Memo queue',
                   hostname, when)
    return True


def install_queue_guard():
    """Worker processes only (celeryd_after_setup). Idempotent.

    Consumer.add_task_queue is the one way a running worker joins a queue (the add_consumer control command and
    _sync_queue both call it): a join that names the IC Memo queue is refused unless the self-test passes now. The
    add_consumer command is re-registered under the same name and arguments so a refused request replies with an
    error instead of "ok"; every other queue goes through unchanged. The Tasks bootstep's start, which builds the task
    consumer from the queue selection on the first start and after every broker reconnect, first drops the IC Memo
    queue from the selection unless the self-test passes."""
    from celery.worker import control
    from celery.worker.consumer.consumer import Consumer
    from celery.worker.consumer.tasks import Tasks

    original_start = Tasks.start
    if getattr(original_start, 'ic_memo_guard', False) is not True:
        @functools.wraps(original_start)
        def start(self, c):
            try:
                drop_ic_memo_unless_ready(c.app, getattr(c, 'hostname', '?'), 'consumer start or reconnect')
            except Exception:
                # The consumer must still start for its other queues; the heartbeat reports the subscription and
                # require_renderer refuses IC Memo work on a worker that is not ready.
                logger.exception('IC Memo readiness: could not check the IC Memo queue before the consumer started')
            return original_start(self, c)

        start.ic_memo_guard = True
        Tasks.start = start

    original_add = Consumer.add_task_queue
    if getattr(original_add, 'ic_memo_guard', False) is not True:
        @functools.wraps(original_add)
        def add_task_queue(self, queue, exchange=None, exchange_type=None, routing_key=None, **options):
            if names_ic_memo(queue, exchange, routing_key) and not may_join_ic_memo():
                logger.warning('IC Memo readiness: %s is not renderer-ready; refused to consume %s',
                               getattr(self, 'hostname', '?'), queue)
                return None
            return original_add(self, queue, exchange, exchange_type, routing_key, **options)

        add_task_queue.ic_memo_guard = True
        Consumer.add_task_queue = add_task_queue

    original_command = control.Panel.data.get('add_consumer')
    if original_command is not None and getattr(original_command, 'ic_memo_guard', False) is not True:
        meta = control.Panel.meta.get('add_consumer')

        def add_consumer(state, queue, exchange=None, exchange_type=None, routing_key=None, **options):
            if names_ic_memo(queue, exchange, routing_key) and not may_join_ic_memo():
                return control.nok(f'refused: not renderer-ready, will not consume {queue}')
            return original_command(state, queue, exchange, exchange_type, routing_key, **options)

        add_consumer.__doc__ = original_command.__doc__
        add_consumer.ic_memo_guard = True
        control.control_command(
            name='add_consumer', args=getattr(meta, 'args', None), signature=getattr(meta, 'signature', None),
            default_timeout=getattr(meta, 'default_timeout', 1.0))(add_consumer)


def _sync_queue(consumer, ready):
    """Consume the IC Memo queue only while this worker is renderer-ready. Main thread only."""
    from .ic_memo_readiness import IC_MEMO_QUEUE
    if consumer is None:
        return
    try:
        if ready:
            consumer.add_task_queue(IC_MEMO_QUEUE)  # a no-op when already consuming it
            return
        names = _subscription(consumer)
        if names is None or IC_MEMO_QUEUE in names:
            consumer.cancel_task_queue(IC_MEMO_QUEUE)
            logger.warning('IC Memo readiness: %s is not renderer-ready; left the IC Memo queue',
                           getattr(consumer, 'hostname', '?'))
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
    consumes = _consumes_ic_memo(consumer if consumer is not None else _state['consumer'], ready)
    census, census_ok = _census(app)
    try:
        return record_heartbeat(hostname, consumes, census, census_ok, started=started)
    finally:
        close_old_connections()


def _loop(app, hostname, consumer, stop):
    from .ic_memo_readiness import refresh_seconds
    while not stop.wait(refresh_seconds()):
        try:
            beat_once(app, hostname)
        except Exception:
            logger.exception('IC Memo readiness: heartbeat failed for %s', hostname)


@signals.celeryd_after_setup.connect(dispatch_uid='zelda_api.ic_memo_readiness.after_setup')
def on_after_setup(sender=None, instance=None, **kwargs):
    """After -Q is applied and before the consumer starts. A worker that is not renderer-ready drops the IC Memo queue
    from its selection, so it never consumes it, even when -Q names it; a reconnect re-subscribes from this selection,
    so it stays dropped. The row is rewritten at once (not consuming), so a fresh row left by an abruptly stopped
    worker of the same name stops speaking for this process before it takes any work."""
    from django.db import close_old_connections
    from .ic_memo_readiness import record_heartbeat
    hostname = str(sender or getattr(instance, 'hostname', '') or f'celery@{socket.gethostname()}')
    try:
        install_queue_guard()
    except Exception:
        logger.exception('IC Memo readiness: could not install the IC Memo queue guard on %s', hostname)
    app = getattr(instance, 'app', None)
    if app is not None:
        try:
            drop_ic_memo_unless_ready(app, hostname, 'startup (its -Q selection)')
        except Exception:
            logger.exception('IC Memo readiness: could not drop the IC Memo queue for %s', hostname)
    try:
        record_heartbeat(hostname, False, [], False, started=True)
    except Exception:
        logger.exception('IC Memo readiness: starting row failed for %s', hostname)
    finally:
        close_old_connections()


@signals.worker_ready.connect(dispatch_uid='zelda_api.ic_memo_readiness.worker_ready')
def on_worker_ready(sender=None, **kwargs):
    consumer = sender
    hostname = getattr(consumer, 'hostname', None) or f'celery@{socket.gethostname()}'
    app = getattr(consumer, 'app', None)
    if app is None:
        from config.celery import app
    if _state['stop'] is not None:  # worker_ready fires once per worker; never leave two loops running
        _state['stop'].set()
    _state.update(hostname=hostname, consumer=consumer)
    try:
        row = beat_once(app, hostname, consumer, started=True)
        logger.info('IC Memo readiness for %s: renderer %s, self-test %s, release %s, IC Memo queue %s', hostname,
                    'on' if row.renderer_enabled else 'off', 'passed' if row.self_test_passed else 'failed',
                    row.release_sha[:7] or 'unknown', 'consumed' if row.consumes_ic_memo_queue else 'not consumed')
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
