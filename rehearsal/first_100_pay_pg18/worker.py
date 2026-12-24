"""REHEARSAL ONLY. A real Celery worker for the candidate, as the app role, with Stripe's API base pointed at the
probe's local stub and every non-local Python socket refused. Run: python worker.py <tag>  (cwd = candidate tree)
"""
import os
import socket
import sys

sys.path.insert(0, os.getcwd())
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
_connect = socket.create_connection


def _local_only(address, *args, **kwargs):
    if address[0] not in ('localhost', '127.0.0.1', '::1'):
        raise OSError(f'rehearsal: outbound network blocked ({address[0]})')
    return _connect(address, *args, **kwargs)


socket.create_connection = _local_only
import stripe._stripe_client as stripe_client  # noqa: E402

stripe_client.DEFAULT_API_BASE = os.environ['REHEARSAL_STRIPE_STUB']
import django  # noqa: E402

django.setup()
from config.celery import app  # noqa: E402

app.worker_main(['worker', '-P', 'solo', '-l', 'info', '--without-gossip', '--without-mingle', '--without-heartbeat',
                 '-n', f'rehearsal-{sys.argv[1]}@%h'])
