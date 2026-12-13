"""Shared helpers for the 0096 PostgreSQL rehearsal. Disposable database, synthetic data only."""
import os
import sys

NAME = '0096_page_event_one_signup_per_user'
PREV = '0095_profile_reporting_currency'
INDEX = 'page_event_one_signup_completed_per_user'
TABLE = 'matchmaking_pageevent'
RESULTS = []


def setup(code_dir):
    """Import Django from the checkout in code_dir (new = PR head, old = 2c02b66)."""
    os.chdir(code_dir)
    sys.path.insert(0, code_dir)
    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
    import django
    django.setup()


def result(step, ok, detail=''):
    RESULTS.append((step, ok))
    line = f'{"PASS" if ok else "FAIL"} {step}: {detail}'
    print(line, flush=True)
    # Annotation, so the result is readable from the public check-run API too.
    print(f'::{"notice" if ok else "error"} title=PG0096 {step}::{"PASS" if ok else "FAIL"} {detail}'.replace('\n', ' '), flush=True)


def finish():
    failed = [s for s, ok in RESULTS if not ok]
    print(f'SUMMARY {len(RESULTS) - len(failed)}/{len(RESULTS)} passed' + (f'; failed: {failed}' if failed else ''), flush=True)
    sys.exit(1 if failed else 0)


def q(sql, params=None):
    from django.db import connection
    with connection.cursor() as k:
        k.execute(sql, params)
        return k.fetchall() if k.description else []


def state():
    """(recorded, index relation present, (valid, ready, unique, definition) or None)."""
    recorded = q("select count(*) from django_migrations where app='matchmaking' and name=%s", [NAME])[0][0]
    present = q("select count(*) from pg_class where relname=%s", [INDEX])[0][0]   # includes invalid leftovers
    idx = q("""select i.indisvalid, i.indisready, i.indisunique, pg_get_indexdef(i.indexrelid)
               from pg_index i join pg_class c on c.oid = i.indexrelid where c.relname=%s""", [INDEX])
    return recorded, present, (idx[0] if idx else None)


def pg_error(exc):
    cause = exc.__cause__ or exc
    return getattr(cause, 'pgcode', None), str(cause).strip().splitlines()[0]
