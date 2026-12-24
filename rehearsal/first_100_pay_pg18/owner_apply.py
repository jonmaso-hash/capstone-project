"""REHEARSAL ONLY. As the database owner, apply every pending migration and grant the app role DML on exactly the
tables those migrations created, in ONE transaction, the way the production admin kit does it. Writes a JSON report.

Run from the candidate tree:  python owner_apply.py <app-role> <out.json>   (DATABASE_URL = owner connection)
"""
import json
import os
import sys

sys.path.insert(0, os.getcwd())
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
import django  # noqa: E402

django.setup()
from django.core.management import call_command  # noqa: E402
from django.db import connection, transaction  # noqa: E402

APP, OUT = sys.argv[1], sys.argv[2]
DML = ['SELECT', 'INSERT', 'UPDATE', 'DELETE']


def rows(sql, params=None):
    with connection.cursor() as k:
        k.execute(sql, params)
        return k.fetchall()


def tables():
    return {r[0] for r in rows("select tablename from pg_tables where schemaname = 'public'")}


report = {'owner': rows('select current_user')[0][0]}
with transaction.atomic():
    before = tables()
    call_command('migrate', interactive=False, verbosity=1)
    new = sorted(tables() - before)
    report['new_tables'] = new
    report['tables'] = {}
    for table in new:
        owner = rows("select tableowner from pg_tables where schemaname='public' and tablename=%s", [table])[0][0]
        identity = rows("""select a.attidentity from pg_attribute a join pg_class c on c.oid = a.attrelid
                           join pg_namespace n on n.oid = c.relnamespace
                           where n.nspname = 'public' and c.relname = %s and a.attname = 'id'""", [table])
        before_grant = {p: rows('select has_table_privilege(%s, %s, %s)', [APP, f'public.{table}', p])[0][0] for p in DML}
        with connection.cursor() as k:
            k.execute(f'GRANT {", ".join(DML)} ON TABLE public.{table} TO {APP}')
        report['tables'][table] = {'owner': owner, 'id_identity': identity[0][0] if identity else None,
                                   'app_privileges_before_grant': before_grant,
                                   'grant': f'GRANT {", ".join(DML)} ON TABLE public.{table} TO {APP}'}
json.dump(report, open(OUT, 'w'), indent=2, default=str)
print(json.dumps(report, indent=2, default=str))
