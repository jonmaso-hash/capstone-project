"""
One row per Celery worker process: what it last reported about its IC Memo evidence renderer.

Written only by the worker itself (zelda_api.worker_readiness), on start, every
ZELDA_IC_MEMO_READINESS_REFRESH_SECONDS, and on a clean stop. Read by the web
process to decide whether a new IC Memo checkout may start
(zelda_api.ic_memo_readiness.checkout_readiness). A row older than
ZELDA_IC_MEMO_READINESS_TTL_SECONDS is ignored, so a worker that stops abruptly
stops counting within that window.
"""
from django.db import models


class IcMemoWorkerReadiness(models.Model):
    hostname = models.CharField(max_length=255, unique=True)
    release_sha = models.CharField(max_length=64, blank=True, default='')
    renderer_enabled = models.BooleanField(default=False)
    self_test_passed = models.BooleanField(default=False)
    self_test_detail = models.TextField(blank=True, default='')
    # The worker consumes the IC Memo queue: only a worker whose renderer is on and whose self-test passed subscribes.
    consumes_ic_memo_queue = models.BooleanField(default=False)
    # Every worker that answered this worker's broadcast ping, so a live worker that writes no row (an older release)
    # is still seen. census_ok is False when the ping itself failed.
    census = models.JSONField(blank=True, default=list)
    census_ok = models.BooleanField(default=False)
    started_at = models.DateTimeField()
    recorded_at = models.DateTimeField(db_index=True)
    stopped_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = 'IC Memo worker readiness'
        verbose_name_plural = 'IC Memo worker readiness'

    def __str__(self):
        return f'{self.hostname} @ {self.release_sha[:7] or "unknown"}'
