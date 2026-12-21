"""Print whether new IC Memo checkout is open and why, with every worker's readiness row. Read-only."""
from django.core.management.base import BaseCommand
from django.utils import timezone

from zelda_api.ic_memo_readiness import (checkout_readiness, refresh_seconds, release_sha, renderer_self_test,
                                         ttl_seconds)
from zelda_api.readiness_models import IcMemoWorkerReadiness


class Command(BaseCommand):
    help = 'Show the IC Memo checkout gate and the worker readiness behind it (read-only).'

    def handle(self, *args, **options):
        is_open, reason = checkout_readiness()
        now = timezone.now()
        self.stdout.write(f'IC Memo checkout: {"OPEN" if is_open else "CLOSED"} ({reason})')
        self.stdout.write(f'web release: {release_sha() or "unset"}; expiry {ttl_seconds()}s, '
                          f'refresh {refresh_seconds()}s')
        passed, detail = renderer_self_test()
        self.stdout.write(f'renderer self-test in this process: {"passed" if passed else "FAILED"} ({detail})')
        for row in IcMemoWorkerReadiness.objects.order_by('hostname'):
            age = int((now - row.recorded_at).total_seconds())
            self.stdout.write(
                f'- {row.hostname}: release {row.release_sha[:7] or "unset"}, renderer '
                f'{"on" if row.renderer_enabled else "off"}, self-test {"passed" if row.self_test_passed else "failed"}, '
                f'IC Memo queue {"yes" if row.consumes_ic_memo_queue else "no"}, census '
                f'{",".join(row.census) if row.census_ok else "failed"}, {age}s old'
                + (', stopped' if row.stopped_at else '') + (' (stale)' if age > ttl_seconds() else ''))
