"""Migration 0096 rehearsal as the table OWNER, with the PR-head code (4f7ec48).

usage: rehearse.py <code_dir> forward|reverse
  forward  0095 baseline + synthetic seed, app role cannot migrate, 0096 with lock_timeout 5s, index checks,
           duplicate-data and lock-timeout failure paths (each from 0095), then 0096 applied again.
  reverse  (after the 2c02b66 app check) 0096 -> 0095 -> 0096, privileges unchanged.
"""
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common as C  # noqa: E402

C.setup(sys.argv[1])
MODE = sys.argv[2]

import psycopg2  # noqa: E402
from django.conf import settings  # noqa: E402
from django.contrib.auth import get_user_model  # noqa: E402
from django.core.management import call_command  # noqa: E402
from django.db import IntegrityError, OperationalError, connection, transaction  # noqa: E402
from django.db.migrations.executor import MigrationExecutor  # noqa: E402

from matchmaking.models import PageEvent  # noqa: E402

User = get_user_model()
DB = settings.DATABASES['default']
APP_ROLE = os.environ['APP_ROLE']
APP_PW = os.environ['APP_PW']


def raw(user=None, password=None):
    c = psycopg2.connect(host=DB['HOST'], port=DB['PORT'], dbname=DB['NAME'],
                         user=user or DB['USER'], password=password or DB['PASSWORD'])
    return c


def set_timeout():
    C.q("SET lock_timeout = '5s'")
    return C.q('show lock_timeout')[0][0]


def migrate_to(name):
    t = time.monotonic()
    call_command('migrate', 'matchmaking', name, interactive=False, verbosity=0)
    return time.monotonic() - t


def check_applied(step):
    rec, present, idx = C.state()
    ok = rec == 1 and present == 1 and idx is not None and idx[0] and idx[1] and idx[2] \
        and 'WHERE' in idx[3] and "'signup_completed'" in idx[3] and 'IS NOT NULL' in idx[3]
    C.result(step, ok, f'recorded={rec} relation={present} valid/ready/unique={idx[:3] if idx else None} def={idx[3] if idx else None}')


def check_absent(step):
    rec, present, idx = C.state()
    C.result(step, rec == 0 and present == 0 and idx is None, f'recorded={rec} index relations named {C.INDEX}={present}')


def privileges(step):
    have = [p for p in ('SELECT', 'INSERT', 'UPDATE', 'DELETE', 'TRUNCATE', 'REFERENCES', 'TRIGGER')
            if C.q('select has_table_privilege(%s, %s, %s)', [APP_ROLE, f'public.{C.TABLE}', p])[0][0]]
    create = C.q("select has_schema_privilege(%s, 'public', 'CREATE')", [APP_ROLE])[0][0]
    owner = C.q('select tableowner from pg_tables where tablename=%s', [C.TABLE])[0][0]
    C.result(step, have == ['SELECT', 'INSERT', 'UPDATE', 'DELETE'] and not create and owner == DB['USER'],
             f'{APP_ROLE} table privileges={",".join(have)} CREATE on public={create} table owner={owner}')


if MODE == 'forward':
    C.result('server', C.q('show server_version')[0][0].startswith('18'),
             f"PostgreSQL {C.q('show server_version')[0][0]}, vector extension available="
             f"{bool(C.q("select 1 from pg_available_extensions where name='vector'"))}")

    # 1. Baseline: every app at its leaf except matchmaking, which stops at 0095.
    ex = MigrationExecutor(connection)
    targets = [n for n in ex.loader.graph.leaf_nodes() if n[0] != 'matchmaking'] + [('matchmaking', C.PREV)]
    ex.migrate(targets)
    # What `manage.py migrate` does afterwards: content types, permissions, the default Site row.
    from django.core.management.sql import emit_post_migrate_signal
    emit_post_migrate_signal(verbosity=0, interactive=False, db='default')
    ex = MigrationExecutor(connection)
    plan = [(m.app_label, m.name) for m, _ in ex.migration_plan(ex.loader.graph.leaf_nodes())]
    C.result('baseline at 0095', plan == [('matchmaking', C.NAME)], f'pending plan={plan}')
    check_absent('no 0096 before forward')

    # App role, DML only, as in production (created after the tables exist, then granted).
    C.q(f"CREATE ROLE {APP_ROLE} LOGIN PASSWORD %s", [APP_PW])
    C.q(f'GRANT USAGE ON SCHEMA public TO {APP_ROLE}')
    C.q(f'GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {APP_ROLE}')
    C.q(f'GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {APP_ROLE}')
    privileges('app role privileges before')

    # Synthetic seed shaped like production (~4.6k rows; one signup_completed per signed-up user).
    users = [User(username=f'rh_user_{i}', email=f'rh{i}@example.invalid') for i in range(400)]
    for u in users:
        u.set_unusable_password()
    User.objects.bulk_create(users)
    users = list(User.objects.filter(username__startswith='rh_user_').order_by('id'))
    sources = ['', '', '', 'investor_video', 'business_card', 'paid_ads']
    rows = []
    for i in range(3600):
        rows.append(PageEvent(session_key=f's{i:031d}', event_type=['landing_view', 'signup_started'][i % 2],
                              utm_source=sources[i % len(sources)]))
    for i, u in enumerate(users):
        rows.append(PageEvent(session_key=f'u{i:031d}', event_type='signup_completed', user=u,
                              role='investor', utm_source=sources[i % len(sources)]))
        rows.append(PageEvent(session_key=f'u{i:031d}', event_type='dashboard_view', user=u, role='investor'))
    rows += [PageEvent(session_key=f'n{i:031d}', event_type='signup_completed') for i in range(3)]  # user NULL
    PageEvent.objects.bulk_create(rows)
    C.result('seed', True, f'{PageEvent.objects.count()} page events, {len(users)} users, '
             f'{PageEvent.objects.filter(event_type="signup_completed").count()} signup_completed (3 with user NULL)')

    # The app role cannot build the index: production must use the owner procedure.
    ac = raw(APP_ROLE, APP_PW)
    try:
        with ac.cursor() as k:
            k.execute(f'CREATE UNIQUE INDEX "{C.INDEX}" ON "{C.TABLE}" ("user_id") '
                      f"WHERE (\"event_type\" = 'signup_completed' AND \"user_id\" IS NOT NULL)")
        C.result('app role cannot create index', False, 'CREATE INDEX succeeded as app role')
    except psycopg2.Error as e:
        C.result('app role cannot create index', e.pgcode == '42501', f'{e.pgcode} {e.pgerror.splitlines()[0]}')
    ac.rollback(); ac.close()

    # 1. Forward with the planned 5 s lock timeout.
    C.result('table is partitioned', True, 'relkind/partkey=' + str(C.q(
        "select relkind, pg_get_partkeydef(oid) from pg_class where relname=%s", [C.TABLE])))
    lt = set_timeout()
    try:
        dt = migrate_to(C.NAME)
        C.result('forward 0096', lt == '5s', f'lock_timeout={lt} duration={dt:.3f}s')
    except Exception as e:  # noqa: BLE001
        code, msg = C.pg_error(e)
        detail = str(e.__cause__ or e).strip().replace(chr(10), ' ')
        C.result('forward 0096', False, f'lock_timeout={lt}; {type(e.__cause__ or e).__name__} {code}: {detail}')
        check_absent('failed forward leaves nothing recorded and no index')
        open(os.environ.get('GITHUB_ENV', os.devnull), 'a').write('FORWARD_FAILED=1\n')
        C.finish()
    check_applied('recorded + index valid after forward')

    # 2. Constraint behaviour.
    u = users[0]
    try:
        with transaction.atomic():
            PageEvent.objects.create(session_key='x' * 32, event_type='signup_completed', user=u)
        C.result('second signup_completed rejected', False, 'insert succeeded')
    except IntegrityError as e:
        code, msg = C.pg_error(e)
        C.result('second signup_completed rejected', code == '23505' and C.INDEX in msg, f'{code} {msg}')
    before = PageEvent.objects.count()
    with transaction.atomic():
        PageEvent.objects.create(session_key='y' * 32, event_type='landing_view', user=u)
        PageEvent.objects.create(session_key='y' * 32, event_type='dashboard_view', user=u)
        PageEvent.objects.create(session_key='z' * 32, event_type='signup_completed')
        PageEvent.objects.create(session_key='z' * 32, event_type='signup_completed')
    C.result('ordinary events still allowed', PageEvent.objects.count() == before + 4,
             'same user landing_view + dashboard_view, and two user-NULL signup_completed rows inserted')

    from django.contrib.sessions.backends.db import SessionStore
    from django.test import RequestFactory
    from matchmaking.models import log_page_event
    req = RequestFactory().get('/?utm_source=paid_ads'); req.session = SessionStore()
    log_page_event(req, 'signup_completed', user=u)
    C.result('new logger ignores a duplicate', PageEvent.objects.filter(user=u, event_type='signup_completed').count() == 1
             and User.objects.filter(pk=u.pk).exists(), 'no exception, still 1 row, connection usable')

    # 2a. Duplicate-data failure path (from 0095).
    migrate_to(C.PREV)
    check_absent('reverse before duplicate test')
    dup = PageEvent.objects.create(session_key='d' * 32, event_type='signup_completed', user=users[1])
    set_timeout()
    try:
        migrate_to(C.NAME)
        C.result('duplicate data blocks 0096', False, 'migration succeeded with duplicates present')
    except IntegrityError as e:
        code, msg = C.pg_error(e)
        C.result('duplicate data blocks 0096', code == '23505', f'{code} {msg}')
    check_absent('after duplicate failure: not recorded, no index')
    dup.delete()

    # 2b. Lock-timeout failure path: an open write transaction holds ROW EXCLUSIVE on the table.
    blocker = raw(APP_ROLE, APP_PW)
    with blocker.cursor() as k:
        k.execute(f"INSERT INTO {C.TABLE} (session_key, event_type, role, utm_source, created_at) "
                  f"VALUES ('blocker', 'landing_view', '', '', now())")          # left uncommitted
    waiter_result = {}

    def late_writer():
        # A write that arrives while the migration is queued for its lock.
        time.sleep(1.0)
        w = raw(APP_ROLE, APP_PW)
        t = time.monotonic()
        with w.cursor() as k:
            k.execute(f"INSERT INTO {C.TABLE} (session_key, event_type, role, utm_source, created_at) "
                      f"VALUES ('late', 'landing_view', '', '', now())")
        w.commit(); w.close()
        waiter_result['wait'] = time.monotonic() - t

    th = threading.Thread(target=late_writer); th.start()
    set_timeout()
    t = time.monotonic()
    try:
        migrate_to(C.NAME)
        C.result('lock timeout stops 0096', False, 'migration succeeded while the table was locked')
    except OperationalError as e:
        code, msg = C.pg_error(e)
        C.result('lock timeout stops 0096', code == '55P03', f'{code} {msg} after {time.monotonic() - t:.2f}s')
    th.join(30)
    C.result('write queued behind the waiting migration', 'wait' in waiter_result,
             f"a write arriving 1 s into the wait completed after {waiter_result.get('wait', -1):.2f}s")
    check_absent('after lock-timeout failure: not recorded, no index')
    blocker.rollback(); blocker.close()

    # Clean forward again, leaving 0096 applied for the 2c02b66 app check.
    set_timeout()
    dt = migrate_to(C.NAME)
    C.result('forward 0096 again', True, f'duration={dt:.3f}s')
    check_applied('recorded + index valid before old-code check')
    privileges('app role privileges unchanged by 0096')

elif MODE == 'reverse':
    if os.environ.get('FORWARD_FAILED'):
        check_absent('0096 never applied: nothing to reverse')
        C.finish()
    check_applied('0096 still applied after old-code check')
    lt = set_timeout()
    dt = migrate_to(C.PREV)
    C.result('reverse to 0095', lt == '5s', f'duration={dt:.3f}s')
    check_absent('after reverse: not recorded, index gone')
    ex = MigrationExecutor(connection)
    plan = [(m.app_label, m.name) for m, _ in ex.migration_plan(ex.loader.graph.leaf_nodes())]
    C.result('pending plan after reverse', plan == [('matchmaking', C.NAME)], f'{plan}')
    set_timeout()
    dt = migrate_to(C.NAME)
    C.result('reapply 0096', True, f'duration={dt:.3f}s')
    check_applied('recorded + index valid after reapply')
    privileges('app role privileges unchanged at end')
    dups = C.q(f"select count(*) from (select user_id from {C.TABLE} where event_type='signup_completed' "
               f"and user_id is not null group by user_id having count(*) > 1) d")[0][0]
    C.result('no duplicate signups at end', dups == 0, f'users with >1 signup_completed={dups}')

C.finish()
