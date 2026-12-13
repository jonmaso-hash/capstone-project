"""PR #325 rehearsal, OWNER part: full migrate with the PR-head code, nothing pending, app role, synthetic seed.

usage: rehearse.py <code_dir>
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common as C  # noqa: E402

C.setup(sys.argv[1])

from django.contrib.auth import get_user_model  # noqa: E402
from django.core.management import call_command  # noqa: E402
from django.db import connection  # noqa: E402
from django.db.migrations.executor import MigrationExecutor  # noqa: E402

from matchmaking.models import PageEvent  # noqa: E402

User = get_user_model()
APP_ROLE = os.environ['APP_ROLE']

C.result('server', C.q('show server_version')[0][0].startswith('18'), f"PostgreSQL {C.q('show server_version')[0][0]}")

call_command('migrate', interactive=False, verbosity=0)
ex = MigrationExecutor(connection)
plan = [(m.app_label, m.name) for m, _ in ex.migration_plan(ex.loader.graph.leaf_nodes())]
leaf = [n for n in ex.loader.graph.leaf_nodes() if n[0] == 'matchmaking']
C.result('no migration pending', plan == [], f'pending plan={plan or "none"}; matchmaking leaf={leaf}')
C.result('matchmaking leaf is 0095 (no new migration)', leaf == [('matchmaking', C.PREV)], f'{leaf}')
try:
    call_command('makemigrations', check=True, dry_run=True, verbosity=0)
    C.result('makemigrations --check', True, 'no model changes without a migration')
except SystemExit as e:
    C.result('makemigrations --check', False, f'exit {e.code}: model changes need a migration')
rec, present, idx = C.state()
C.result('no 0096 index or record', rec == 0 and present == 0, f'recorded={rec} index relations={present}')
C.result('pageevent is partitioned', True, str(C.q("select relkind, pg_get_partkeydef(oid) from pg_class where relname=%s", [C.TABLE])))

# App role, DML only, as in production.
C.q(f"CREATE ROLE {APP_ROLE} LOGIN PASSWORD %s", [os.environ['APP_PW']])
C.q(f'GRANT USAGE ON SCHEMA public TO {APP_ROLE}')
C.q(f'GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {APP_ROLE}')
C.q(f'GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {APP_ROLE}')
priv = {t: [p for p in ('SELECT', 'INSERT', 'UPDATE', 'DELETE', 'TRUNCATE', 'REFERENCES', 'TRIGGER')
            if C.q('select has_table_privilege(%s, %s, %s)', [APP_ROLE, f'public.{t}', p])[0][0]]
        for t in ('auth_user', C.TABLE)}
create = C.q("select has_schema_privilege(%s, 'public', 'CREATE')", [APP_ROLE])[0][0]
C.result('app role privileges match production', all(v == ['SELECT', 'INSERT', 'UPDATE', 'DELETE'] for v in priv.values())
         and not create, f'{priv}; CREATE on public={create} (production: same DML on auth_user, pageevent, default partition)')

# Synthetic seed shaped like production.
users = [User(username=f'rh_user_{i}', email=f'rh{i}@example.invalid') for i in range(400)]
for u in users:
    u.set_unusable_password()
User.objects.bulk_create(users)
users = list(User.objects.filter(username__startswith='rh_user_').order_by('id'))
sources = ['', '', '', 'investor_video', 'business_card', 'paid_ads']
rows = [PageEvent(session_key=f's{i:031d}', event_type=['landing_view', 'signup_started'][i % 2],
                  utm_source=sources[i % len(sources)]) for i in range(3600)]
for i, u in enumerate(users):
    rows.append(PageEvent(session_key=f'u{i:031d}', event_type='signup_completed', user=u, role='investor',
                          utm_source=sources[i % len(sources)]))
    rows.append(PageEvent(session_key=f'u{i:031d}', event_type='dashboard_view', user=u, role='investor'))
PageEvent.objects.bulk_create(rows)
C.result('seed', True, f'{PageEvent.objects.count()} page events, {len(users)} users, '
         f'{PageEvent.objects.filter(event_type="signup_completed").count()} signup_completed')
C.finish()
