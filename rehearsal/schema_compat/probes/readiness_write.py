"""As this container's role: write one readiness row inside a transaction, then roll it back (candidate code only)."""
from _boot import emit
from django.db import transaction
from django.utils import timezone


class Rollback(Exception):
    pass


res = {}
try:
    from zelda_api.readiness_models import IcMemoWorkerReadiness
    with transaction.atomic():
        now = timezone.now()
        IcMemoWorkerReadiness.objects.create(hostname='compat-probe@nowhere', release_sha='probe', started_at=now,
                                             recorded_at=now)
        res['ok'] = True
        raise Rollback
except Rollback:
    pass
except Exception as exc:  # noqa: BLE001
    res = {'ok': False, 'error': type(exc).__name__,
           'cause': type(exc.__cause__).__name__ if exc.__cause__ else None, 'message': str(exc).splitlines()[0][:220]}
emit(res)
