"""IC Memo worker readiness: the gate, the worker hooks, routing and the no-legacy-fallback guard."""
from datetime import timedelta
from types import SimpleNamespace
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from zelda_api import ic_memo_readiness as readiness
from zelda_api import worker_readiness
from zelda_api.readiness_models import IcMemoWorkerReadiness

SHA = 'b' * 40
OTHER = 'c' * 40
GATE = dict(ZELDA_IC_MEMO_ENABLED=True, RELEASE_SHA=SHA, ZELDA_IC_MEMO_READINESS_TTL_SECONDS=60,
            ZELDA_IC_MEMO_READINESS_REFRESH_SECONDS=20)


def row(hostname='celery@a', age=0, **fields):
    at = timezone.now() - timedelta(seconds=age)
    values = dict(release_sha=SHA, renderer_enabled=True, self_test_passed=True, consumes_ic_memo_queue=True,
                  census=[hostname], census_ok=True, started_at=at, recorded_at=at)
    values.update(fields)
    return IcMemoWorkerReadiness.objects.create(hostname=hostname, **values)


@override_settings(**GATE)
class CheckoutGateTests(TestCase):
    def assertClosed(self, fragment):
        is_open, reason = readiness.checkout_readiness()
        self.assertFalse(is_open, reason)
        self.assertIn(fragment, reason)

    def test_fresh_passing_readiness_for_this_release_opens_checkout(self):
        row()
        self.assertEqual(readiness.checkout_readiness(), (True, '1 IC Memo worker(s) ready on bbbbbbb'))

    def test_missing_readiness_keeps_checkout_closed(self):
        self.assertClosed('no worker readiness in the last 60s')

    def test_expired_readiness_keeps_checkout_closed(self):
        row(age=61)
        self.assertClosed('no worker readiness in the last 60s')

    def test_failed_self_test_keeps_checkout_closed(self):
        row(self_test_passed=False)
        self.assertClosed('not renderer-ready: celery@a')

    def test_renderer_off_keeps_checkout_closed(self):
        row(renderer_enabled=False)
        self.assertClosed('not renderer-ready: celery@a')

    def test_a_worker_that_does_not_consume_the_queue_cannot_open_checkout(self):
        row(renderer_enabled=False, self_test_passed=False, consumes_ic_memo_queue=False)
        self.assertClosed('no live worker consumes the IC Memo queue')

    def test_mismatched_release_keeps_checkout_closed(self):
        row(release_sha=OTHER)
        self.assertClosed('another release: celery@a')

    def test_one_worker_on_another_release_closes_it_even_beside_a_ready_one(self):
        row('celery@new', census=['celery@new', 'celery@old'])
        row('celery@old', release_sha=OTHER, consumes_ic_memo_queue=False, census=['celery@new', 'celery@old'])
        self.assertClosed('another release: celery@old')

    def test_a_live_worker_without_readiness_closes_it(self):
        # An older worker writes no row, but it answers the ping, so it is still seen.
        row(census=['celery@a', 'production@ec2'])
        self.assertClosed('without fresh readiness: production@ec2')

    def test_two_live_workers_under_one_name_keep_checkout_closed(self):
        row('production@ec2', census=['production@ec2', 'production@ec2'])
        self.assertClosed('more than one live worker named production@ec2')

    def test_no_successful_census_keeps_checkout_closed(self):
        row(census=[], census_ok=False)
        self.assertClosed('no worker could list the live workers')

    def test_a_cleanly_stopped_worker_no_longer_counts(self):
        row(stopped_at=timezone.now())
        self.assertClosed('no worker readiness')

    def test_web_flag_off_or_release_unset_keeps_checkout_closed(self):
        row()
        with self.settings(ZELDA_IC_MEMO_ENABLED=False):
            self.assertClosed('ZELDA_IC_MEMO_ENABLED is off')
        with self.settings(RELEASE_SHA=''):
            self.assertClosed('RELEASE_SHA is not set')
        # The worker row matches nothing when its release is empty too.
        IcMemoWorkerReadiness.objects.update(release_sha='')
        with self.settings(RELEASE_SHA=''):
            self.assertClosed('RELEASE_SHA is not set')

    def test_a_refresh_interval_that_cannot_keep_rows_fresh_keeps_it_closed(self):
        row()
        with self.settings(ZELDA_IC_MEMO_READINESS_REFRESH_SECONDS=31):
            self.assertClosed('at most half the expiry')
        with self.settings(ZELDA_IC_MEMO_READINESS_REFRESH_SECONDS=0):
            self.assertClosed('must be positive')

    def test_unreadable_readiness_keeps_checkout_closed(self):
        row()
        with mock.patch.object(IcMemoWorkerReadiness.objects, 'filter', side_effect=RuntimeError('db down')):
            self.assertClosed('readiness unreadable: RuntimeError')

    def test_catalog_follows_the_gate(self):
        from billing.zelda_catalog import is_coming_soon
        self.assertTrue(is_coming_soon('ic_memo'))
        row()
        self.assertFalse(is_coming_soon('ic_memo'))
        self.assertTrue(is_coming_soon('truth_delta'))  # the gate opens IC Memo only


@override_settings(**GATE)
class AbruptStopWindowTests(TestCase):
    """After an abrupt stop the row is never updated again: checkout stays open until it is TTL seconds old."""

    def test_checkout_closes_once_the_last_heartbeat_is_older_than_the_ttl(self):
        last = row()
        at = last.recorded_at
        self.assertTrue(readiness.checkout_readiness(now=at + timedelta(seconds=59))[0])
        self.assertTrue(readiness.checkout_readiness(now=at + timedelta(seconds=60))[0])
        self.assertFalse(readiness.checkout_readiness(now=at + timedelta(seconds=61))[0])

    def test_the_window_follows_the_configured_ttl(self):
        at = row().recorded_at
        with self.settings(ZELDA_IC_MEMO_READINESS_TTL_SECONDS=40):
            self.assertTrue(readiness.checkout_readiness(now=at + timedelta(seconds=40))[0])
            self.assertFalse(readiness.checkout_readiness(now=at + timedelta(seconds=41))[0])


class RendererSelfTestTests(TestCase):
    def test_the_real_renderer_passes(self):
        self.assertEqual(readiness.renderer_self_test(), (True, '9 sections rendered'))

    def test_a_renderer_that_raises_fails_without_raising(self):
        with mock.patch('zelda_api.evidence_memo.evidence_sections', side_effect=ValueError('broken')):
            self.assertEqual(readiness.renderer_self_test(), (False, 'self-test raised ValueError: broken'))

    def test_a_missing_section_fails(self):
        from zelda_api import evidence_memo
        real = evidence_memo.evidence_sections

        def without_base(context):
            return {**real(context), 'base_scenario': ''}
        with mock.patch('zelda_api.evidence_memo.evidence_sections', side_effect=without_base):
            passed, detail = readiness.renderer_self_test()
        self.assertFalse(passed)
        self.assertIn('base_scenario', detail)

    def test_output_that_drops_the_citation_fails(self):
        from zelda_api import evidence_memo
        real = evidence_memo.evidence_sections

        def uncited(context):
            out = real(context)
            return {**out, 'financial_analysis': out['financial_analysis'].replace('[S1]', '')}
        with mock.patch('zelda_api.evidence_memo.evidence_sections', side_effect=uncited):
            self.assertFalse(readiness.renderer_self_test()[0])


# WorkerHookMixin patches _loop so on_worker_ready starts a stand-in; the loop tests call the real one.
REAL_LOOP = worker_readiness._loop


class FakeConsumer:
    """A worker's consumer with a real subscription: task_consumer.queues, changed by add/cancel_task_queue."""

    def __init__(self, hostname, queues=('celery',)):
        self.hostname = hostname
        self.app = SimpleNamespace(control=SimpleNamespace(ping=mock.Mock(return_value=[{hostname: {'ok': 'pong'}}])))
        self.task_consumer = SimpleNamespace(queues=[SimpleNamespace(name=q) for q in queues])
        self.add_task_queue = mock.Mock(side_effect=self._add)
        self.cancel_task_queue = mock.Mock(side_effect=self._cancel)

    def _add(self, name):
        if name not in self.queue_names():
            self.task_consumer.queues.append(SimpleNamespace(name=name))

    def _cancel(self, name):
        self.task_consumer.queues[:] = [q for q in self.task_consumer.queues if q.name != name]

    def queue_names(self):
        return {q.name for q in self.task_consumer.queues}


class WorkerHookMixin:
    def setUp(self):
        super().setUp()
        readiness._worker_state.clear()
        self.addCleanup(readiness._worker_state.clear)
        worker_readiness._state.update(thread=None, stop=None, hostname=None, consumer=None)
        # The heartbeat thread starts for real but runs a stand-in loop; the loop itself is tested directly.
        loop = mock.patch('zelda_api.worker_readiness._loop')
        self.loop = loop.start()
        self.addCleanup(loop.stop)

    def start(self, hostname='celery@w1', renderer=True, queues=('celery',), consumer=None):
        consumer = consumer or FakeConsumer(hostname, queues)
        with self.settings(ZELDA_IC_MEMO_EVIDENCE_RENDERER=renderer):
            worker_readiness.on_worker_ready(sender=consumer)
        return consumer

    def setup_worker(self, hostname, renderer, queues):
        """celeryd_after_setup on a real Celery queue selection (-Q queues); returns the queues it will consume."""
        from celery import Celery
        app = Celery('readiness-test', set_as_current=False)
        app.amqp.queues.select(list(queues))
        with self.settings(ZELDA_IC_MEMO_EVIDENCE_RENDERER=renderer):
            worker_readiness.on_after_setup(sender=hostname, instance=SimpleNamespace(app=app, hostname=hostname))
        return tuple(app.amqp.queues.consume_from)


@override_settings(**GATE)
class WorkerHookTests(WorkerHookMixin, TestCase):
    def test_a_ready_worker_records_release_renderer_and_time_and_joins_the_queue(self):
        before = timezone.now()
        consumer = self.start()
        r = IcMemoWorkerReadiness.objects.get(hostname='celery@w1')
        self.assertEqual((r.release_sha, r.renderer_enabled, r.self_test_passed, r.consumes_ic_memo_queue),
                         (SHA, True, True, True))
        self.assertEqual((r.census, r.census_ok), (['celery@w1'], True))
        self.assertGreaterEqual(r.recorded_at, before)
        consumer.add_task_queue.assert_called_once_with('ic_memo')
        worker_readiness._state['thread'].join(timeout=5)
        self.loop.assert_called_once()
        self.assertEqual(self.loop.call_args.args[1], 'celery@w1')
        self.assertTrue(readiness.checkout_readiness()[0])

    def test_a_renderer_off_worker_records_it_and_never_joins_the_queue(self):
        consumer = self.start(renderer=False)
        r = IcMemoWorkerReadiness.objects.get()
        self.assertEqual((r.renderer_enabled, r.self_test_passed, r.consumes_ic_memo_queue), (False, True, False))
        consumer.add_task_queue.assert_not_called()
        self.assertFalse(readiness.checkout_readiness()[0])

    def test_a_failing_self_test_records_it_and_never_joins_the_queue(self):
        with mock.patch('zelda_api.ic_memo_readiness.renderer_self_test', return_value=(False, 'broken')):
            consumer = self.start()
        r = IcMemoWorkerReadiness.objects.get()
        self.assertEqual((r.self_test_passed, r.self_test_detail, r.consumes_ic_memo_queue), (False, 'broken', False))
        consumer.add_task_queue.assert_not_called()
        self.assertFalse(readiness.checkout_readiness()[0])

    def test_heartbeat_refreshes_the_row_and_self_test_without_touching_the_subscription(self):
        consumer = self.start()
        IcMemoWorkerReadiness.objects.update(recorded_at=timezone.now() - timedelta(seconds=55))
        with mock.patch('zelda_api.ic_memo_readiness.renderer_self_test', return_value=(False, 'went bad')):
            worker_readiness.beat_once(consumer.app, 'celery@w1')
        r = IcMemoWorkerReadiness.objects.get()
        self.assertLess((timezone.now() - r.recorded_at).total_seconds(), 5)
        self.assertEqual((r.self_test_passed, r.consumes_ic_memo_queue), (False, True))
        consumer.cancel_task_queue.assert_not_called()  # only the main thread changes the subscription
        self.assertFalse(readiness.checkout_readiness()[0])  # the failure closes checkout
        self.assertFalse(readiness.worker_renderer_ready())  # and require_renderer refuses the work

    def test_the_loop_waits_the_refresh_interval_between_heartbeats(self):
        stop = mock.Mock()
        stop.wait.side_effect = [False, False, True]
        with mock.patch('zelda_api.worker_readiness.beat_once') as beat:
            REAL_LOOP('app', 'celery@w1', None, stop)
        self.assertEqual(beat.call_count, 2)
        self.assertEqual(stop.wait.call_args_list, [mock.call(20)] * 3)

    def test_a_failed_heartbeat_does_not_end_the_loop(self):
        stop = mock.Mock()
        stop.wait.side_effect = [False, False, True]
        with mock.patch('zelda_api.worker_readiness.beat_once', side_effect=[RuntimeError('db'), None]) as beat:
            REAL_LOOP('app', 'celery@w1', None, stop)
        self.assertEqual(beat.call_count, 2)

    def test_every_ping_reply_is_kept_in_the_census(self):
        consumer = FakeConsumer('production@ec2')
        consumer.app.control.ping.return_value = [{'production@ec2': {'ok': 'pong'}}, {'production@ec2': {'ok': 'pong'}}]
        with self.settings(ZELDA_IC_MEMO_EVIDENCE_RENDERER=True):
            worker_readiness.on_worker_ready(sender=consumer)
        self.assertEqual(IcMemoWorkerReadiness.objects.get().census, ['production@ec2', 'production@ec2'])
        self.assertFalse(readiness.checkout_readiness()[0])

    def test_a_failed_census_is_recorded(self):
        consumer = FakeConsumer('celery@w1')
        consumer.app.control.ping.side_effect = OSError('broker')
        with self.settings(ZELDA_IC_MEMO_EVIDENCE_RENDERER=True):
            worker_readiness.on_worker_ready(sender=consumer)
        r = IcMemoWorkerReadiness.objects.get()
        self.assertEqual((r.census, r.census_ok), ([], False))
        self.assertFalse(readiness.checkout_readiness()[0])


@override_settings(**GATE)
class WorkerRestartTests(WorkerHookMixin, TransactionTestCase):
    """Committed rows: the stop is written from its own thread and database connection, as in a real worker."""

    def test_restart_closes_checkout_at_stop_and_reopens_after_the_new_start(self):
        self.start()
        self.assertTrue(readiness.checkout_readiness()[0])
        worker_readiness.on_worker_shutting_down(sig='TERM', how='Warm', exitcode=0)
        r = IcMemoWorkerReadiness.objects.get()
        self.assertIsNotNone(r.stopped_at)
        self.assertFalse(r.consumes_ic_memo_queue)
        self.assertFalse(readiness.checkout_readiness()[0])
        self.assertTrue(worker_readiness._state['stop'].is_set())  # the old heartbeat loop ends
        readiness._worker_state.clear()
        self.start()
        r.refresh_from_db()
        self.assertIsNone(r.stopped_at)
        self.assertEqual(IcMemoWorkerReadiness.objects.count(), 1)
        self.assertTrue(readiness.checkout_readiness()[0])


@override_settings(**GATE)
class ActualConsumerTests(WorkerHookMixin, TestCase):
    """A worker reports the IC Memo subscription it actually has, however it got it."""

    def test_a_renderer_off_worker_given_the_queue_leaves_it_beside_a_ready_worker(self):
        self.start('celery@ready')
        off = self.start('celery@off', renderer=False, queues=('celery', 'ic_memo'))
        off.cancel_task_queue.assert_called_once_with('ic_memo')
        self.assertEqual(off.queue_names(), {'celery'})
        self.assertFalse(IcMemoWorkerReadiness.objects.get(hostname='celery@off').consumes_ic_memo_queue)
        is_open, reason = readiness.checkout_readiness()
        self.assertTrue(is_open, reason)  # only renderer-ready workers consume the queue
        self.assertIn('1 IC Memo worker(s) ready', reason)

    def test_an_actual_consumer_that_is_not_renderer_ready_closes_checkout_beside_a_ready_worker(self):
        self.start('celery@ready')
        off = FakeConsumer('celery@off', queues=('celery', 'ic_memo'))
        off.cancel_task_queue.side_effect = OSError('broker')  # it could not leave the queue it was started with
        self.start('celery@off', renderer=False, consumer=off)
        self.assertIn('ic_memo', off.queue_names())
        self.assertTrue(IcMemoWorkerReadiness.objects.get(hostname='celery@off').consumes_ic_memo_queue)
        is_open, reason = readiness.checkout_readiness()
        self.assertFalse(is_open)
        self.assertEqual(reason, 'IC Memo worker(s) not renderer-ready: celery@off')

    def test_a_heartbeat_reports_a_subscription_gained_after_start(self):
        self.start('celery@ready')
        off = self.start('celery@off', renderer=False)
        self.assertTrue(readiness.checkout_readiness()[0])
        off._add('ic_memo')  # e.g. a remote add_consumer; a reconnect re-subscribes from the worker's selection
        with self.settings(ZELDA_IC_MEMO_EVIDENCE_RENDERER=False):
            worker_readiness.beat_once(off.app, 'celery@off')  # as the heartbeat loop calls it
        off.cancel_task_queue.assert_not_called()  # the heartbeat thread reports; it does not change the subscription
        self.assertTrue(IcMemoWorkerReadiness.objects.get(hostname='celery@off').consumes_ic_memo_queue)
        self.assertEqual(readiness.checkout_readiness(),
                         (False, 'IC Memo worker(s) not renderer-ready: celery@off'))

    def test_a_ready_worker_that_left_the_queue_stops_counting(self):
        ready = self.start('celery@ready')
        ready._cancel('ic_memo')
        with self.settings(ZELDA_IC_MEMO_EVIDENCE_RENDERER=True):
            worker_readiness.beat_once(ready.app, 'celery@ready')
        self.assertEqual(readiness.checkout_readiness(), (False, 'no live worker consumes the IC Memo queue'))

    def test_an_unreadable_subscription_fails_closed_both_ways(self):
        self.start('celery@ready')
        blind = SimpleNamespace(hostname='celery@blind', app=FakeConsumer('celery@blind').app,
                                add_task_queue=mock.Mock(), cancel_task_queue=mock.Mock())
        self.start('celery@blind', renderer=False, consumer=blind)
        self.assertTrue(IcMemoWorkerReadiness.objects.get(hostname='celery@blind').consumes_ic_memo_queue)
        self.assertFalse(readiness.checkout_readiness()[0])
        IcMemoWorkerReadiness.objects.all().delete()
        blind_ready = SimpleNamespace(hostname='celery@blind', app=blind.app, add_task_queue=mock.Mock(),
                                      cancel_task_queue=mock.Mock())
        self.start('celery@blind', consumer=blind_ready)
        self.assertFalse(IcMemoWorkerReadiness.objects.get().consumes_ic_memo_queue)
        self.assertEqual(readiness.checkout_readiness(), (False, 'no live worker consumes the IC Memo queue'))

    def test_startup_drops_the_queue_from_a_not_ready_workers_selection(self):
        self.assertEqual(self.setup_worker('celery@off', False, ('celery', 'ic_memo')), ('celery',))
        self.assertEqual(self.setup_worker('celery@only', False, ('ic_memo',)), ())
        with mock.patch('zelda_api.ic_memo_readiness.renderer_self_test', return_value=(False, 'broken')):
            self.assertEqual(self.setup_worker('celery@broken', True, ('celery', 'ic_memo')), ('celery',))
        self.assertEqual(self.setup_worker('celery@ready', True, ('celery', 'ic_memo')), ('celery', 'ic_memo'))
        rows = {r.hostname: r for r in IcMemoWorkerReadiness.objects.all()}
        self.assertEqual(set(rows), {'celery@off', 'celery@only', 'celery@broken', 'celery@ready'})
        self.assertFalse(any(r.consumes_ic_memo_queue for r in rows.values()))  # nobody consumes before it starts
        self.assertFalse(readiness.checkout_readiness()[0])


class QueueGuardTests(TestCase):
    """A running worker cannot join the IC Memo queue unless its renderer self-test passes at that moment."""

    def setUp(self):
        from celery.worker import control
        from celery.worker.consumer.consumer import Consumer
        from celery.worker.consumer.tasks import Tasks
        super().setUp()
        readiness._worker_state.clear()
        self.addCleanup(readiness._worker_state.clear)
        saved = (Consumer.add_task_queue, control.Panel.data['add_consumer'], control.Panel.meta['add_consumer'],
                 Tasks.start)

        def restore():
            Consumer.add_task_queue = saved[0]
            control.Panel.data['add_consumer'], control.Panel.meta['add_consumer'] = saved[1], saved[2]
            Tasks.start = saved[3]
        self.addCleanup(restore)
        worker_readiness.install_queue_guard()
        self.Consumer, self.control, self.Tasks = Consumer, control, Tasks

    def reconnect(self, app, renderer, failing=False):
        """The consumer (re)start step, as after a broker reconnect, through the installed guard; returns the queues
        the rebuilt task consumer is given (Celery builds it from the selection)."""
        built = []
        original = mock.Mock(side_effect=lambda step, c: built.append(tuple(c.app.amqp.queues.consume_from)))
        self.Tasks.start = original
        worker_readiness.install_queue_guard()  # wraps the stand-in for Celery's start
        result = (False, 'broken') if failing else readiness.renderer_self_test()
        with self.settings(ZELDA_IC_MEMO_EVIDENCE_RENDERER=renderer), \
                mock.patch('zelda_api.ic_memo_readiness.renderer_self_test', return_value=result):
            self.Tasks.start(object(), SimpleNamespace(app=app, hostname='celery@w'))
        original.assert_called_once()
        return built[0]

    def consumer(self):
        """The real Consumer.add_task_queue on a real queue selection; only the broker-side consumer is a stand-in."""
        from celery import Celery
        app = Celery('readiness-guard-test', set_as_current=False)
        app.amqp.queues.select(['celery'])
        joined = []
        task_consumer = SimpleNamespace(consuming_from=lambda name: name in joined or name == 'celery',
                                        add_queue=lambda q: joined.append(q.name), consume=mock.Mock())
        return SimpleNamespace(hostname='celery@w', app=app, task_consumer=task_consumer), joined

    def join(self, renderer, *args, **kwargs):
        c, joined = self.consumer()
        with self.settings(ZELDA_IC_MEMO_EVIDENCE_RENDERER=renderer):
            self.Consumer.add_task_queue(c, *args, **kwargs)
        return joined, tuple(c.app.amqp.queues.consume_from)

    def test_a_not_ready_worker_cannot_join_the_ic_memo_queue_at_runtime(self):
        self.assertEqual(self.join(False, 'ic_memo'), ([], ('celery',)))
        with mock.patch('zelda_api.ic_memo_readiness.renderer_self_test', return_value=(False, 'broken')):
            self.assertEqual(self.join(True, 'ic_memo'), ([], ('celery',)))

    def test_nor_through_another_queue_bound_to_its_exchange_or_key(self):
        self.assertEqual(self.join(False, 'side', 'ic_memo', 'direct', 'ic_memo'), ([], ('celery',)))
        self.assertEqual(self.join(False, 'side', None, 'direct', 'ic_memo'), ([], ('celery',)))

    def test_other_queues_and_a_ready_worker_join_normally(self):
        self.assertEqual(self.join(False, 'reports'), (['reports'], ('celery', 'reports')))
        self.assertEqual(self.join(True, 'ic_memo'), (['ic_memo'], ('celery', 'ic_memo')))

    def joined_app(self, *extra):
        from celery import Celery
        app = Celery('readiness-reconnect-test', set_as_current=False)
        app.amqp.queues.select(['celery'])
        for name in extra:
            app.amqp.queues.select_add(name)  # what add_task_queue leaves in the selection
        return app

    def test_a_reconnect_after_the_self_test_fails_does_not_restore_the_queue(self):
        app = self.joined_app('ic_memo', 'reports')
        self.assertEqual(self.reconnect(app, renderer=True, failing=True), ('celery', 'reports'))
        self.assertEqual(self.reconnect(app, renderer=True), ('celery', 'reports'))  # rejoins only on a restart

    def test_a_reconnect_keeps_every_queue_of_a_ready_worker(self):
        self.assertEqual(self.reconnect(self.joined_app('ic_memo', 'reports'), renderer=True),
                         ('celery', 'ic_memo', 'reports'))
        self.assertEqual(self.reconnect(self.joined_app('reports'), renderer=False), ('celery', 'reports'))

    def test_a_failing_check_still_starts_the_consumer(self):
        app = self.joined_app('ic_memo')
        with mock.patch('zelda_api.worker_readiness.drop_ic_memo_unless_ready', side_effect=RuntimeError('db')):
            self.assertEqual(self.reconnect(app, renderer=True), ('celery', 'ic_memo'))

    def test_the_add_consumer_command_reports_the_refusal(self):
        command = self.control.Panel.data['add_consumer']
        state = SimpleNamespace(consumer=SimpleNamespace(call_soon=mock.Mock(), add_task_queue=mock.Mock()))
        with self.settings(ZELDA_IC_MEMO_EVIDENCE_RENDERER=False):
            self.assertEqual(command(state, 'ic_memo'), {'error': 'refused: not renderer-ready, will not consume ic_memo'})
            state.consumer.call_soon.assert_not_called()
            self.assertEqual(command(state, 'reports'), {'ok': 'add consumer reports'})
        with self.settings(ZELDA_IC_MEMO_EVIDENCE_RENDERER=True):
            self.assertEqual(command(state, 'ic_memo'), {'ok': 'add consumer ic_memo'})
        self.assertEqual(state.consumer.call_soon.call_count, 2)
        self.assertEqual(self.control.Panel.meta['add_consumer'].signature, '<queue> [exchange [type [routing_key]]]')

    def test_installing_twice_wraps_once(self):
        guarded, command = self.Consumer.add_task_queue, self.control.Panel.data['add_consumer']
        worker_readiness.install_queue_guard()
        self.assertIs(self.Consumer.add_task_queue, guarded)
        self.assertIs(self.control.Panel.data['add_consumer'], command)

    def test_startup_installs_the_guard(self):
        from celery import Celery
        self.Consumer.add_task_queue = self.Consumer.add_task_queue.__wrapped__  # as before any worker set up
        app = Celery('readiness-guard-test', set_as_current=False)
        with self.settings(ZELDA_IC_MEMO_EVIDENCE_RENDERER=False):
            worker_readiness.on_after_setup(sender='celery@w', instance=SimpleNamespace(app=app, hostname='celery@w'))
        self.assertTrue(getattr(self.Consumer.add_task_queue, 'ic_memo_guard', False))


@override_settings(**GATE)
class ReconnectSequenceTests(WorkerHookMixin, TestCase):
    """Joined while ready, self-test then fails, broker reconnect: the rebuilt consumer has no IC Memo queue."""

    def test_join_then_failing_self_test_then_reconnect(self):
        from celery import Celery
        from celery.worker.consumer.tasks import Tasks
        saved = Tasks.start
        self.addCleanup(setattr, Tasks, 'start', saved)
        app = Celery('readiness-sequence-test', set_as_current=False)
        app.amqp.queues.select(['celery'])
        flaky = FakeConsumer('celery@flaky')
        flaky.add_task_queue.side_effect = lambda name: (flaky._add(name), app.amqp.queues.select_add(name))
        self.start('celery@flaky', consumer=flaky)  # self-test passes: joins
        self.assertEqual(tuple(app.amqp.queues.consume_from), ('celery', 'ic_memo'))
        self.assertTrue(readiness.checkout_readiness()[0])
        broken = mock.patch('zelda_api.ic_memo_readiness.renderer_self_test', return_value=(False, 'broken'))
        with self.settings(ZELDA_IC_MEMO_EVIDENCE_RENDERER=True), broken:
            worker_readiness.beat_once(flaky.app, 'celery@flaky')  # the heartbeat sees it: checkout closes
            self.assertEqual(readiness.checkout_readiness(),
                             (False, 'IC Memo worker(s) not renderer-ready: celery@flaky'))
            # broker connection lost: Celery restarts the Tasks step, which builds a new task consumer
            Tasks.start = mock.Mock(side_effect=lambda step, c: setattr(
                flaky.task_consumer, 'queues', [SimpleNamespace(name=n) for n in c.app.amqp.queues.consume_from]))
            worker_readiness.install_queue_guard()
            Tasks.start(object(), SimpleNamespace(app=app, hostname='celery@flaky'))
            self.assertEqual(flaky.queue_names(), {'celery'})
            worker_readiness.beat_once(flaky.app, 'celery@flaky')
        self.assertFalse(IcMemoWorkerReadiness.objects.get(hostname='celery@flaky').consumes_ic_memo_queue)
        self.assertEqual(readiness.checkout_readiness(), (False, 'no live worker consumes the IC Memo queue'))
        self.start('celery@ready')  # an eligible worker opens it again
        self.assertTrue(readiness.checkout_readiness()[0])


@override_settings(**GATE)
class MixedWorkerRestartTests(WorkerHookMixin, TransactionTestCase):
    """Startup and restart with two workers, through the real setup selection, committed rows and a real stop."""

    def boot(self, hostname, renderer, queues):
        selected = self.setup_worker(hostname, renderer, queues)  # celeryd_after_setup, then the consumer starts
        return self.start(hostname, renderer=renderer, queues=selected)

    def test_an_abrupt_restart_as_a_not_ready_worker_stops_counting_before_it_consumes(self):
        self.boot('celery@w1', True, ('celery',))
        self.assertTrue(readiness.checkout_readiness()[0])
        # killed without a shutdown signal: its row is still fresh and says ready and consuming
        self.setup_worker('celery@w1', False, ('celery', 'ic_memo'))
        r = IcMemoWorkerReadiness.objects.get()
        self.assertEqual((r.renderer_enabled, r.consumes_ic_memo_queue, r.stopped_at), (False, False, None))
        self.assertEqual(readiness.checkout_readiness(), (False, 'no live worker consumes the IC Memo queue'))
        w1 = self.start('celery@w1', renderer=False, queues=('celery',))
        self.assertEqual(w1.queue_names(), {'celery'})
        self.assertFalse(readiness.checkout_readiness()[0])
        readiness._worker_state.clear()
        self.boot('celery@w1', True, ('celery', 'ic_memo'))  # restarted renderer-ready
        self.assertTrue(readiness.checkout_readiness()[0])

    def test_mixed_workers_stay_closed_until_only_eligible_workers_consume(self):
        self.boot('celery@ready', True, ('celery',))
        stuck = FakeConsumer('celery@off', queues=('celery', 'ic_memo'))
        stuck.cancel_task_queue.side_effect = OSError('broker')
        self.start('celery@off', renderer=False, consumer=stuck)
        self.assertFalse(readiness.checkout_readiness()[0])
        worker_readiness.on_worker_shutting_down(sig='TERM', how='Warm', exitcode=0)  # the misconfigured one stops
        self.assertIsNotNone(IcMemoWorkerReadiness.objects.get(hostname='celery@off').stopped_at)
        is_open, reason = readiness.checkout_readiness()
        self.assertTrue(is_open, reason)
        readiness._worker_state.clear()
        self.boot('celery@off', False, ('celery', 'ic_memo'))  # back with the same -Q, renderer still off
        self.assertFalse(IcMemoWorkerReadiness.objects.get(hostname='celery@off').consumes_ic_memo_queue)
        is_open, reason = readiness.checkout_readiness()
        self.assertTrue(is_open, reason)


def paid_order(reports, paid=True):
    from billing.models import ZeldaOrder
    from zelda_api.vector_models import DocumentSource
    user = get_user_model().objects.create_user(f'r_{"_".join(reports)}_{paid}', password='x')
    doc = DocumentSource.objects.create(uploaded_by=user, source_entity='Readiness Example Inc', filename='d.pdf',
                                        raw_text_full='Deck text.', is_external_subject=True, is_product_input=True)
    analysis = DocumentSource.objects.create(uploaded_by=user, source_entity='Readiness Example Inc',
                                             filename='d.pdf', raw_text_full='Deck text.', status='processing')
    ZeldaOrder.objects.create(user=user, source_document=doc, analysis_document=analysis, product=reports[0],
                              reports=reports, amount=100, status='processing',
                              paid_at=timezone.now() if paid else None)
    return analysis


class RoutingTests(TestCase):
    def test_a_paid_ic_memo_memo_stage_goes_to_the_ic_memo_queue(self):
        doc = paid_order(['ic_memo'])
        self.assertEqual(readiness.route_task(readiness.MEMO_TASK, [doc.id], {}, {}), {'queue': 'ic_memo'})
        self.assertEqual(readiness.route_task(readiness.MEMO_TASK, [], {'document_id': doc.id}, {}),
                         {'queue': 'ic_memo'})

    def test_a_bundle_that_includes_the_ic_memo_is_routed_too(self):
        doc = paid_order(['complete_bundle', 'ic_memo', 'truth_delta'])
        self.assertEqual(readiness.route_task(readiness.MEMO_TASK, [doc.id], {}, {}), {'queue': 'ic_memo'})

    def test_other_memos_and_other_tasks_keep_the_default_queue(self):
        memo_only = paid_order(['intelligence_memo'])
        unpaid = paid_order(['ic_memo'], paid=False)
        self.assertIsNone(readiness.route_task(readiness.MEMO_TASK, [memo_only.id], {}, {}))
        self.assertIsNone(readiness.route_task(readiness.MEMO_TASK, [unpaid.id], {}, {}))
        self.assertIsNone(readiness.route_task('billing.tasks.fulfill_zelda_order', ['x'], {}, {}))

    def test_settings_install_the_router(self):
        from django.conf import settings
        self.assertEqual(settings.CELERY_TASK_ROUTES, ('zelda_api.ic_memo_readiness.route_task',))
        from config.celery import app
        doc = paid_order(['ic_memo'])
        route = app.amqp.router.route({}, readiness.MEMO_TASK, args=[doc.id], kwargs={})
        self.assertEqual(route['queue'].name, 'ic_memo')
        other = app.amqp.router.route({}, readiness.MEMO_TASK, args=[paid_order(['intelligence_memo']).id], kwargs={})
        self.assertEqual(other['queue'].name, 'celery')


class NoLegacyFallbackTests(TestCase):
    """A paid IC Memo is written by the evidence renderer or not at all."""

    def setUp(self):
        readiness._worker_state.clear()
        self.addCleanup(readiness._worker_state.clear)

    def run_memo_stage(self, doc, renderer):
        from zelda_api import tasks
        with self.settings(ZELDA_IC_MEMO_EVIDENCE_RENDERER=renderer), \
                mock.patch.object(tasks.intelligence_pipeline, '_generate_memo',
                                  return_value={'memo_id': 1, 'completeness_score': 0.5}) as generate, \
                mock.patch('zelda_api.grounded_context.GroundedContext.build') as build, \
                mock.patch('zelda_api.tasks.notify_document_processed.delay'):
            result = tasks.generate_intelligence_memo(doc.id)
        return result, generate, build

    def test_renderer_off_worker_writes_no_memo_for_a_paid_ic_memo(self):
        doc = paid_order(['ic_memo'])
        result, generate, build = self.run_memo_stage(doc, renderer=False)
        generate.assert_not_called(); build.assert_not_called()
        self.assertEqual(result['status'], 'error')
        self.assertIn('IC Memo renderer is not available on this worker (renderer off', result['error'])
        doc.refresh_from_db()
        self.assertEqual(doc.status, 'error')  # the order fails and offers a retry; it is not handed legacy text

    def test_failing_self_test_writes_no_memo_for_a_paid_ic_memo(self):
        doc = paid_order(['ic_memo'])
        with mock.patch('zelda_api.ic_memo_readiness.renderer_self_test', return_value=(False, 'broken')):
            result, generate, _ = self.run_memo_stage(doc, renderer=True)
        generate.assert_not_called()
        self.assertIn('self-test failed', result['error'])

    def test_the_guard_reruns_the_self_test_rather_than_trust_the_last_heartbeat(self):
        doc = paid_order(['ic_memo'])
        readiness._worker_state.update(enabled=True, passed=True, detail='9 sections rendered', ready=True)
        with mock.patch('zelda_api.ic_memo_readiness.renderer_self_test', return_value=(False, 'broken')) as test:
            result, generate, _ = self.run_memo_stage(doc, renderer=True)
        test.assert_called_once()
        generate.assert_not_called()
        self.assertIn('self-test failed', result['error'])

    def test_ready_worker_writes_the_memo_with_evidence_records(self):
        doc = paid_order(['ic_memo'])
        result, generate, build = self.run_memo_stage(doc, renderer=True)
        self.assertEqual(result, {'status': 'success', 'memo_id': 1})
        generate.assert_called_once()
        self.assertIs(build.call_args.kwargs['evidence_records'], True)

    def test_other_memos_are_unaffected_by_renderer_readiness(self):
        doc = paid_order(['intelligence_memo'])
        result, generate, _ = self.run_memo_stage(doc, renderer=False)
        self.assertEqual(result['status'], 'success')
        generate.assert_called_once()

    def test_a_failed_regeneration_keeps_the_earlier_memo(self):
        doc = paid_order(['ic_memo'])
        from zelda_api.vector_models import IntelligenceMemo
        with mock.patch.object(IntelligenceMemo.objects, 'filter') as memos:
            memos.return_value.exists.return_value = True
            result, generate, _ = self.run_memo_stage(doc, renderer=False)
        generate.assert_not_called()
        self.assertTrue(result['kept_previous_memo'])


@override_settings(**GATE)
class StatusCommandTests(TestCase):
    def test_the_command_reports_the_gate_and_each_worker(self):
        from io import StringIO
        from django.core.management import call_command
        row('celery@a')
        row('celery@b', age=90, release_sha=OTHER)
        out = StringIO()
        call_command('ic_memo_readiness', stdout=out)
        text = out.getvalue()
        self.assertIn('IC Memo checkout: OPEN (1 IC Memo worker(s) ready on bbbbbbb)', text)
        self.assertIn('expiry 60s, refresh 20s', text)
        self.assertIn('- celery@a: release bbbbbbb, renderer on, self-test passed, IC Memo queue yes', text)
        self.assertIn('- celery@b: release ccccccc', text)
        self.assertIn('(stale)', text)
