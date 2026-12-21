"""REHEARSAL probe: a test founder (unusable password, no staff/investor/buyer role) and a signed-in session.
The session key is written to argv[1] (rehearsal state dir, never printed)."""
import json
import sys

import django

django.setup()
from django.conf import settings  # noqa: E402
from django.contrib.auth import BACKEND_SESSION_KEY, HASH_SESSION_KEY, SESSION_KEY, get_user_model  # noqa: E402
from importlib import import_module  # noqa: E402

User = get_user_model()
user, created = User.objects.get_or_create(username='rehearsal_founder',
                                           defaults={'email': 'rehearsal-founder@example.test'})
user.set_unusable_password()
user.save()
try:
    from allauth.account.models import EmailAddress
    EmailAddress.objects.update_or_create(user=user, email=user.email, defaults={'verified': True, 'primary': True})
except Exception as exc:  # noqa: BLE001
    print('email address not marked verified:', type(exc).__name__, file=sys.stderr)
assert not user.is_staff and not user.is_superuser
store = import_module(settings.SESSION_ENGINE).SessionStore()
store[SESSION_KEY] = str(user.pk)
store[BACKEND_SESSION_KEY] = settings.AUTHENTICATION_BACKENDS[0]
store[HASH_SESSION_KEY] = user.get_session_auth_hash()
store.create()
with open(sys.argv[1], 'w') as f:
    f.write(store.session_key)
print(json.dumps({'user_id': user.pk, 'created': created, 'session_engine': settings.SESSION_ENGINE}))
