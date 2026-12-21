#!/usr/bin/env python3
"""Host side: is every Celery worker on the production broker drained? Asked from the running web container, so it
sees every node on the broker (not just the one worker container). Read-only: inspect broadcasts only.

  drain_check.py <web-container> <docker-prefix...>      exit 0 = drained, 1 = not drained, 2 = could not tell

Drained means: no node consumes any queue, and no node has an active, reserved or scheduled task. A node that has
been told `cancel_consumer` still answers, with no queues; a stopped worker does not answer at all. Both are drained.
"""
import json
import subprocess
import sys

web, docker = sys.argv[1], sys.argv[2:] or ['docker']


def inspect(what):
    r = subprocess.run(docker + ['exec', web, 'celery', '-A', 'config', 'inspect', what, '--json', '--timeout', '10'],
                       capture_output=True, text=True, timeout=90)
    text = (r.stdout or '').strip()
    if r.returncode != 0 and 'No nodes replied' in (r.stdout + r.stderr):
        return {}
    for line in reversed(text.splitlines()):
        line = line.strip()
        if line.startswith('{'):
            return json.loads(line)
    raise RuntimeError(f'inspect {what}: exit {r.returncode}, no JSON reply ({(r.stderr or "").strip()[-200:]})')


try:
    queues = inspect('active_queues')
    busy = {w: inspect(w) for w in ('active', 'reserved', 'scheduled')}
except Exception as exc:  # noqa: BLE001
    print(f'DRAIN UNKNOWN: {exc}')
    sys.exit(2)
consuming = {node: sorted(q['name'] for q in qs) for node, qs in queues.items() if qs}
working = {f'{what}@{node}': len(tasks) for what, reply in busy.items() for node, tasks in reply.items() if tasks}
print(f'nodes answering: {sorted(queues) or "none"}; consuming: {consuming or "none"}; tasks: {working or "none"}')
if consuming or working:
    print('NOT DRAINED: run `celery -A config control cancel_consumer <queue> -d <node>` for each, and wait for '
          'active/reserved/scheduled to reach 0')
    sys.exit(1)
print('DRAINED')
