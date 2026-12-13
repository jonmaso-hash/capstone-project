"""PR #325 rehearsal, APP ROLE: two concurrent signup_completed attempts for the same account.

usage: race.py <code_dir>     (DATABASE_URL = the DML-only app role)
Each round: a fresh account, two threads released together by a barrier, each with its own DB connection
and session. PageEvent.objects.create is slowed by 0.5 s to hold the check-then-create window open.
Control: the same race with select_for_update() made a no-op must produce two rows, proving the window is real.
"""
import os
import sys
import threading
import time
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common as C  # noqa: E402

C.setup(sys.argv[1])

from django.contrib.auth import get_user_model  # noqa: E402
from django.contrib.sessions.backends.db import SessionStore  # noqa: E402
from django.db import connection, connections  # noqa: E402
from django.db.models.query import QuerySet  # noqa: E402
from django.test import RequestFactory  # noqa: E402

from matchmaking.models import PageEvent, record_signup_completed  # noqa: E402

User = get_user_model()
C.result('race: connected as app role', connection.settings_dict['USER'] == os.environ['APP_ROLE'],
         f"user={connection.settings_dict['USER']}")
original_create = PageEvent.objects.create


def slow_create(**kw):
    time.sleep(0.5)
    return original_create(**kw)


def race(user, sources, capture=False):
    barrier, results, sql = threading.Barrier(len(sources)), [], []

    def attempt(source):
        try:
            request = RequestFactory().get(f'/?utm_source={source}')
            request.session = SessionStore()
            barrier.wait()
            t = time.monotonic()
            if capture:
                def grab(execute, s, params, many, context):
                    sql.append(s)
                    return execute(s, params, many, context)
                with connection.execute_wrapper(grab):
                    wrote = record_signup_completed(request, user)
            else:
                wrote = record_signup_completed(request, user)
            results.append((wrote, round(time.monotonic() - t, 3), source))
        finally:
            connections.close_all()

    threads = [threading.Thread(target=attempt, args=(s,)) for s in sources]
    [t.start() for t in threads]
    [t.join(60) for t in threads]
    return sorted(results), sql


def stored(user):
    return list(PageEvent.objects.filter(user=user, event_type='signup_completed').values_list('utm_source', flat=True))


with mock.patch.object(PageEvent.objects, 'create', side_effect=slow_create):
    for n in range(5):
        user = User.objects.create_user(f'rh_race_{n}', email=f'rh_race_{n}@example.invalid')
        results, sql = race(user, ['paid_ads', 'paid_ads'], capture=(n == 0))
        wrote = [w for w, _, _ in results]
        loser_wait = results[0][1]
        ok = wrote == [False, True] and stored(user) == ['paid_ads'] and loser_wait > 0.4
        C.result(f'race round {n + 1}: exactly one event', ok,
                 f'results (wrote, seconds, source)={results}; stored sources={stored(user)}; loser waited {loser_wait}s on the lock')
        if n == 0:
            locks = [s for s in sql if 'FOR UPDATE' in s]
            C.result('lock statement', any('"auth_user"' in s for s in locks) and all('JOIN' not in s for s in locks),
                     f'{len(locks)} FOR UPDATE statements; first: {locks[0][:160] if locks else None}')

    # Two different first-touch sources racing (e.g. two tabs): still one row, and it is one of the two.
    user = User.objects.create_user('rh_race_mixed', email='rh_race_mixed@example.invalid')
    results, _ = race(user, ['paid_ads', 'business_card'])
    winner = [s for w, _, s in results if w]
    C.result('race with two sources: one row, winner\'s source', stored(user) == winner and len(winner) == 1,
             f'results={results}; stored={stored(user)}')

    # Control: no row lock -> both attempts pass the existence check and write.
    user = User.objects.create_user('rh_race_control', email='rh_race_control@example.invalid')
    with mock.patch.object(QuerySet, 'select_for_update', lambda self, *a, **k: self):
        results, _ = race(user, ['paid_ads', 'paid_ads'])
    C.result('control without the lock duplicates (test can fail)', len(stored(user)) == 2,
             f'results={results}; stored={stored(user)}')
    PageEvent.objects.filter(user=user).delete()

C.finish()
