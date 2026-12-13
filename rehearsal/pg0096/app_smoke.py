"""Web code against the rehearsal database with 0096 applied, connected as the DML-only APP role.

usage: app_smoke.py <code_dir> old|new
  old = 2c02b66 (current production web; also the image an application rollback returns to)
  new = 4f7ec48 (PR head)
"""
import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common as C  # noqa: E402

C.setup(sys.argv[1])
MODE = sys.argv[2]

from django.contrib.auth import get_user_model  # noqa: E402
from django.contrib.sessions.backends.db import SessionStore  # noqa: E402
from django.db import connection  # noqa: E402
from django.db.migrations.loader import MigrationLoader  # noqa: E402
from django.test import Client, RequestFactory  # noqa: E402

from matchmaking.models import PageEvent, log_page_event  # noqa: E402

User = get_user_model()
tag = f'{MODE} code'

knows = ('matchmaking', C.NAME) in MigrationLoader(connection, ignore_no_migrations=True).disk_migrations
rec, present, idx = C.state()
C.result(f'{tag}: setup', connection.settings_dict['USER'] == os.environ['APP_ROLE'] and rec == 0 and present == 0
         and not knows,
         f"connected as {connection.settings_dict['USER']}; 0096 recorded={rec}, index valid={idx[0] if idx else None}; "
         f"this code has 0096 on disk={knows}")

c = Client()
landing_before = PageEvent.objects.filter(event_type='landing_view').count()
r = c.get('/?utm_source=investor_video&utm_medium=video')
C.result(f'{tag}: tagged landing', r.status_code == 200 and
         PageEvent.objects.filter(event_type='landing_view').count() == landing_before + 1, f'GET / -> {r.status_code}')
r = c.get('/accounts/signup/')
C.result(f'{tag}: signup page', r.status_code == 200, f'GET /accounts/signup/ -> {r.status_code}')

username = f'rh_{MODE}_signup'
pw = 'Rehearsal-Only-' + os.urandom(6).hex()
r = c.post('/accounts/signup/', {'role': 'investor', 'username': username, 'email': f'{username}@example.invalid',
                                 'password1': pw, 'password2': pw})
user = User.objects.filter(username=username).first()
rows = list(PageEvent.objects.filter(user=user, event_type='signup_completed').values_list('utm_source', flat=True)) if user else []
expect = ['investor_video'] if MODE == 'new' else ['']   # old code loses the source at login (the bug this PR fixes)
C.result(f'{tag}: password signup', r.status_code == 302 and user is not None and rows == expect,
         f"POST -> {r.status_code} {r.get('Location', '')}; signup_completed rows for the new user={rows}")

r = c.get('/accounts/signup/')          # signed in now; any further event logging on the new session
C.result(f'{tag}: signed-in request after signup', r.status_code in (200, 302), f'GET /accounts/signup/ -> {r.status_code}')

# A duplicate signup_completed for an existing account from another session. Old code never does this on its
# own (it writes the event only for a just-created account); force it to show the constraint does not hurt it.
records = []


class Grab(logging.Handler):
    def emit(self, record):
        records.append(record.getMessage())


logging.getLogger('matchmaking.models').addHandler(Grab())
req = RequestFactory().get('/'); req.session = SessionStore()
try:
    log_page_event(req, 'signup_completed', user=user)
    raised = None
except Exception as e:  # noqa: BLE001
    raised = repr(e)
after = PageEvent.objects.filter(user=user, event_type='signup_completed').count()
usable = User.objects.filter(pk=user.pk).exists()
# New code: the shared writer refuses it (1 row). Old code has no guard (2 rows) but never does this unprompted;
# what matters for a rollback is that it does not raise or break the connection.
C.result(f'{tag}: forced duplicate signup_completed', raised is None and usable and (after == 1 or MODE == 'old'),
         f'raised={raised}; rows still {after}; next query ok={usable}; logger warnings='
         f'{[m[:90] for m in records] or "none"}')

req = RequestFactory().get('/'); req.session = SessionStore(); req.user = user
log_page_event(req, 'dashboard_view', role='investor', user=user)
C.result(f'{tag}: ordinary event for the same user', PageEvent.objects.filter(user=user, event_type='dashboard_view').exists(),
         'dashboard_view recorded')

C.finish()
