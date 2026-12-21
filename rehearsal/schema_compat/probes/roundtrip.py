"""Queue processing: send Celery's built-in celery.accumulate through the broker and wait for the worker's result."""
import time

from _boot import emit
from config.celery import app

t0 = time.time()
r = app.send_task('celery.accumulate', args=(7,))
try:
    value = r.get(timeout=60)
    emit({'ok': list(value) == [7] if isinstance(value, (list, tuple)) else value == 7, 'value': value,
          'task_id': r.id, 'seconds': round(time.time() - t0, 2)})
except Exception as exc:  # noqa: BLE001
    emit({'ok': False, 'error': type(exc).__name__, 'task_id': r.id})
