# Standalone: run with the tree as the working directory (python path/to/probe.py).
import os, sys
sys.path.insert(0, os.getcwd())
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
import django
django.setup()

# Runs with the CANDIDATE tree after the upgrade, as a standalone script.
# Concurrent signups, the cohort cap, exclusions, database constraints, revenue
# filtering, the 23 measured metrics and staff-only access, on the real database.
import json
import logging
import os
import random
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.db import IntegrityError, connection, transaction
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from billing.models import TruthDeltaCreditPurchase, ZeldaOrder
from growth.cohort_metrics import build_dashboard
from growth.cohort_tracking import enroll
from growth.models import LaunchCohort, LaunchMember
from matchmaking.models import Application
from zelda_api.vector_models import DocumentSource

User = get_user_model()
WORKERS = int(os.environ.get('PROBE_WORKERS', '40'))
OUT = os.environ.get('PROBE_OUT', 'probe.json')
EXPECTED_MEASURED = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 14, 15, 16, 29, 34, 36, 39, 40, 42, 43, 47]
checks, info = [], {'vendor': connection.vendor, 'workers': WORKERS}


def check(name, ok, detail=''):
    checks.append({'name': name, 'ok': bool(ok), 'detail': str(detail)[:600]})
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:200]}", flush=True)


class EnrollmentWarnings(logging.Handler):
    count = 0

    def emit(self, record):
        if 'enrollment unavailable' in record.getMessage():
            EnrollmentWarnings.count += 1


logging.getLogger('growth.cohort_tracking').addHandler(EnrollmentWarnings())


def burst(tasks, fn):
    """Release every pooled worker at once so the cohort lock is contended."""
    start = threading.Event()

    def run(task):
        start.wait()
        try:
            return fn(task)
        except Exception as exc:  # recorded, never swallowed
            return ('error', task, repr(exc))
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        futures = [pool.submit(run, t) for t in tasks]
        threading.Timer(0.5, start.set).start()
        return [f.result() for f in futures]


# ── Scenario A: real signup path (post_save -> on_commit enrollment) under contention ──
prelaunch = set(User.objects.values_list('pk', flat=True))  # seeded by the base tree before launch
starts = timezone.now()
cohort = LaunchCohort.objects.create(starts_at=starts, enabled=False)
qa = [User.objects.create_user(f'qa_{i}') for i in range(2)]  # provisioned after launch, before enabling
cohort.excluded_users.add(*qa)
cohort.enabled = True
cohort.save()


def signup(task):
    kind, i = task
    with transaction.atomic():
        if kind == 'public':
            user = User.objects.create_user(f'pub_{i:03d}')
        elif kind == 'staff':
            user = User.objects.create_user(f'staff_{i}', is_staff=True)
        elif kind == 'superuser':
            user = User.objects.create_user(f'super_{i}', is_superuser=True)
        else:  # an internal/demo account created with its profile in one transaction
            user = User.objects.create_user(f'internal_{i}')
            Application.objects.bulk_create([Application(user=user, is_internal_profile=True)])
    return (kind, user.pk, None)


tasks = [('public', i) for i in range(130)] + [('staff', i) for i in range(10)] \
    + [('superuser', i) for i in range(5)] + [('internal', i) for i in range(5)]
random.Random(7).shuffle(tasks)
results = burst(tasks, signup)
errors = [r for r in results if r[0] == 'error']
check('A all 150 concurrent signups committed', not errors, errors[:3])
check('A no enrollment failures were swallowed', EnrollmentWarnings.count == 0, EnrollmentWarnings.count)
by_kind = {}
for kind, pk, _ in results:
    by_kind.setdefault(kind, set()).add(pk)
members = list(cohort.members.order_by('position'))
member_users = [m.user_id for m in members]
check('A exactly 100 members', len(members) == 100, len(members))
check('A positions are exactly 1..100', [m.position for m in members] == list(range(1, 101)))
check('A each user holds one position', len(set(member_users)) == len(member_users))
check('A members are all public post-launch signups', set(member_users) <= by_kind.get('public', set()))
for label, ids in (('prelaunch', prelaunch), ('designated QA', {u.pk for u in qa}), ('staff', by_kind.get('staff', set())),
                   ('superuser', by_kind.get('superuser', set())), ('internal profile', by_kind.get('internal', set()))):
    check(f'A {label} accounts excluded', not (set(member_users) & ids), len(set(member_users) & ids))
check('A every member joined at or after launch', all(m.joined_at >= starts for m in members))
check('A 30 public signups wait outside the full cohort', len(by_kind.get('public', set()) - set(member_users)) == 30)
check('A admin recovery adds nobody', enroll(cohort.pk) == 0)
again = burst(range(16), lambda _: enroll(cohort.pk))
check('A 16 concurrent recovery runs add nobody', again == [0] * 16, again)
order = sorted(members, key=lambda m: (m.joined_at, m.user_id))
info['A_position_order_matches_signup_order'] = sum(a.pk == b.pk for a, b in zip(members, order))

# Deleted accounts keep their slot; the slot is never refilled.
victim = members[4]
User.objects.filter(pk=victim.user_id).delete()
victim.refresh_from_db()
late = User.objects.create_user('pub_late')
check('A deleted account keeps position 5 with no user', victim.user_id is None and victim.position == 5)
check('A a later signup does not refill the slot', cohort.members.count() == 100
      and not cohort.members.filter(user=late).exists())

# ── Database constraints on this engine ──
outsider = User.objects.filter(username__startswith='pub_').exclude(launch_memberships__cohort=cohort).exclude(pk=late.pk).first()
for label, kwargs in (('position 101', {'position': 101}), ('position 0', {'position': 0}),
                      ('duplicate position', {'position': 1})):
    try:
        with transaction.atomic():
            LaunchMember.objects.create(cohort=cohort, user=outsider, joined_at=timezone.now(), **kwargs)
        check(f'DB rejects {label}', False, 'inserted')
    except IntegrityError as exc:
        check(f'DB rejects {label}', True, type(exc).__name__)
spare = LaunchCohort.objects.create(starts_at=timezone.now(), enabled=False)
LaunchMember.objects.create(cohort=spare, user=outsider, joined_at=timezone.now(), position=1)
try:
    with transaction.atomic():
        LaunchMember.objects.create(cohort=spare, user=outsider, joined_at=timezone.now(), position=2)
    check('DB rejects the same user twice', False, 'inserted')
except IntegrityError as exc:
    check('DB rejects the same user twice', True, type(exc).__name__)

# ── Revenue: only live, paid Stripe cash counts ──
m = [mm.user for mm in members[10:16]]
source = DocumentSource.objects.bulk_create([DocumentSource(uploaded_by=m[0], filename='r.pdf', source_entity='R')])[0]
now = timezone.now()
ZeldaOrder.objects.create(user=m[0], source_document=source, product='ic_memo', amount=499, paid_at=now, stripe_session_id='cs_live_rehearsal_a', status='paid')
ZeldaOrder.objects.create(user=m[1], source_document=source, product='entity', amount=999, paid_at=now, stripe_session_id='cs_test_rehearsal_b', status='paid')
ZeldaOrder.objects.create(user=m[2], source_document=source, product='entity', amount=999, paid_at=None, stripe_session_id='cs_live_rehearsal_c', status='pending')
ZeldaOrder.objects.create(user=m[3], source_document=source, product='ic_memo', amount=499, paid_at=now, stripe_session_id=None, status='paid')
TruthDeltaCreditPurchase.objects.create(user=m[4], amount=1999, paid_at=now, stripe_session_id='cs_test_rehearsal_d')
TruthDeltaCreditPurchase.objects.create(user=m[5], amount=2500, paid_at=now, stripe_session_id='cs_live_rehearsal_e')
dash = build_dashboard(cohort)
cards = {c['id']: c for g in dash['groups'] for c in g['cards']}
check('R gross counts only live paid cash (4.99 + 25.00)', dash['gross_revenue'] == 'USD 29.99', dash['gross_revenue'])
check('R buyers exclude Sandbox, unpaid and credit redemption', cards[2]['value'] == '2', cards[2]['value'])
check('R buyer share uses the real member count', cards[1]['value'] == '2/100 (2.0%)', cards[1]['value'])
check('R most purchased counts live SKUs only', cards[3]['value'] == 'ic_memo: 1, truth_delta_credit_pack: 1', cards[3]['value'])

# ── The 23 measured metrics on this engine ──
measured = sorted(i for i, c in cards.items() if c['status'] == 'Measured')
check('M exactly the 23 documented metrics are measured', measured == EXPECTED_MEASURED and dash['measured_count'] == 23, measured)
check('M every other card says Needs tracking', all(c['value'] == 'Needs tracking' for i, c in cards.items() if i not in EXPECTED_MEASURED))
check('M roster lists 100 permanent slots', len(dash['roster']) == 100 and dash['roster'][4]['user'] is None)
info['metrics'] = {i: cards[i]['value'] for i in EXPECTED_MEASURED}

# ── Staff-only access ──
url = reverse('admin:growth_launch_dashboard', args=[cohort.pk])
client = Client()
r = client.get(url)
check('S anonymous is sent to the admin login', r.status_code == 302 and '/login' in r['Location'], r.status_code)
client.force_login(members[0].user)
check('S signed-in non-staff member is refused', client.get(url).status_code == 302)
from accounts.mfa_test_support import grant_staff_mfa  # what the suite's runner does on force_login


def staff_client(user, mfa=True):
    c = Client()
    c.force_login(user)
    if mfa:
        grant_staff_mfa(c, user)
    return c


staff = User.objects.get(username='staff_0')
staff.user_permissions.add(Permission.objects.get(codename='view_launchcohort'))
r = staff_client(User.objects.get(pk=staff.pk), mfa=False).get(url)
check('S permitted staff without a verified MFA session is turned away', r.status_code == 302 and 'mfa' in r['Location'], r.get('Location'))
plain = User.objects.get(username='staff_1')
check('S staff without Launch cohort permission gets 403', staff_client(plain).get(url).status_code == 403)
check('S staff without permission cannot open the roster',
      staff_client(plain).get(reverse('admin:growth_launchmember_changelist')).status_code == 403)
r = staff_client(User.objects.get(pk=staff.pk)).get(url)
check('S staff with view permission sees the dashboard, not cached', r.status_code == 200 and 'no-store' in r['Cache-Control']
      and '23 of 50 questions' in r.content.decode(), (r.status_code, r.get('Cache-Control')))
admin_user = User.objects.create_user('admin_probe', is_staff=True, is_superuser=True)
check('S staff superuser sees the dashboard', staff_client(admin_user).get(url).status_code == 200)
r = staff_client(User.objects.get(username='super_0')).get(url)
check('S superuser flag without staff status is sent to the admin login', r.status_code == 302 and '/login' in r['Location'])
# The view itself must never write: enrollment stays the same after every GET.
check('S dashboard GETs did not enroll anyone', cohort.members.count() == 100)

# ── Scenario B: direct lock race, then a control with the lock removed ──
LaunchCohort.objects.filter(pk=cohort.pk).update(enabled=False)
starts_b = timezone.now()
cohort_b = LaunchCohort.objects.create(starts_at=starts_b, enabled=True)
pool_b = User.objects.bulk_create([User(username=f'b_{i:03d}', date_joined=starts_b + timedelta(seconds=i + 1)) for i in range(150)])
counts = burst(range(24), lambda _: enroll(cohort_b.pk))
members_b = list(cohort_b.members.order_by('position'))
check('B 24 simultaneous enroll() calls add exactly 100 in total', all(isinstance(c, int) for c in counts) and sum(c for c in counts if isinstance(c, int)) == 100, counts)
check('B positions 1..100, unique users', [mm.position for mm in members_b] == list(range(1, 101)) and len({mm.user_id for mm in members_b}) == 100)
check('B order is signup time then id', [mm.user_id for mm in members_b] == [u.pk for u in pool_b[:100]])

LaunchCohort.objects.filter(pk=cohort_b.pk).update(enabled=False)
starts_c = timezone.now()
cohort_c = LaunchCohort.objects.create(starts_at=starts_c, enabled=True)
User.objects.bulk_create([User(username=f'c_{i:03d}', date_joined=starts_c + timedelta(seconds=i + 1)) for i in range(150)])
manager = LaunchCohort.objects
manager.select_for_update = lambda *a, **k: LaunchCohort.objects.all()  # control: remove the row lock
try:
    control = burst(range(24), lambda _: enroll(cohort_c.pk))
finally:
    del manager.select_for_update
collisions = sum(1 for c in control if isinstance(c, tuple) and 'IntegrityError' in c[2])
members_c = list(cohort_c.members.order_by('position'))
info['control_no_lock'] = {'integrity_errors': collisions, 'members': len(members_c)}
check('C without the lock the constraints still cap at 100 unique positions',
      len(members_c) <= 100 and [mm.position for mm in members_c] == list(range(1, len(members_c) + 1)), info['control_no_lock'])
print(f"INFO control without the lock: {collisions} of 24 enroll() calls hit IntegrityError "
      f"({'race reproduced' if collisions else 'race not reproduced on this run'})", flush=True)

failed = [c for c in checks if not c['ok']]
with open(OUT, 'w') as fh:
    json.dump({'checks': checks, 'info': info, 'passed': len(checks) - len(failed), 'total': len(checks)}, fh, indent=2, default=str)
print(f'PROBE {len(checks) - len(failed)}/{len(checks)} passed', flush=True)
if failed:
    raise SystemExit(1)
