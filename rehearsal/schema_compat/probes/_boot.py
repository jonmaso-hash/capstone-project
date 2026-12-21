"""Shared start for the probes: run inside a release image (cwd /app) as whatever DATABASE_URL role it was given."""
import json
import os
import sys

sys.path.insert(0, '/app')
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
import django  # noqa: E402

django.setup()


def emit(obj):
    print('COMPAT ' + json.dumps(obj, default=str))
