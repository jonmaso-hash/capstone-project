"""REHEARSAL probe: Celery control through the app's own broker settings; prints JSON.
  ctl.py queues                    -> {worker: [queue names]} for every worker that answers
  ctl.py ping                      -> [worker names]
  ctl.py add QUEUE WORKER [EXCHANGE ROUTING_KEY]   -> the worker's reply to add_consumer
  ctl.py cancel QUEUE WORKER       -> the worker's reply to cancel_consumer
  ctl.py shutdown WORKER           -> clean shutdown request
  ctl.py llen                      -> queue lengths in the broker"""
import json
import sys

import django

django.setup()
from config.celery import app  # noqa: E402

cmd, args = sys.argv[1], sys.argv[2:]
if cmd == 'queues':
    aq = app.control.inspect(timeout=5).active_queues() or {}
    out = {host: sorted(q['name'] for q in queues) for host, queues in aq.items()}
elif cmd == 'ping':
    out = sorted(k for r in (app.control.ping(timeout=3) or []) for k in r)
elif cmd == 'add':
    kw = dict(exchange=args[2], routing_key=args[3]) if len(args) > 3 else {}
    out = app.control.add_consumer(args[0], destination=[args[1]], reply=True, timeout=10, **kw)
elif cmd == 'cancel':
    out = app.control.cancel_consumer(args[0], destination=[args[1]], reply=True, timeout=10)
elif cmd == 'shutdown':
    app.control.shutdown(destination=[args[0]])
    out = 'sent'
elif cmd == 'llen':
    with app.connection_for_write() as conn:
        client = conn.default_channel.client
        out = {q: client.llen(q) for q in ('celery', 'ic_memo')}
else:
    raise SystemExit(f'unknown command {cmd}')
print(json.dumps(out, default=str))
