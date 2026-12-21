"""Read-only schema facts (raw SQL, so any image can run it)."""
from _boot import emit
from django.db import connection

APP = 'interlink_prod_app'
READINESS = 'zelda_api_icmemoworkerreadiness'
out = {}
with connection.cursor() as c:
    c.execute('select current_user')
    out['db_user'] = c.fetchone()[0]
    c.execute("select is_nullable, column_default from information_schema.columns "
              "where table_name = 'zelda_api_intelligenceinsight' and column_name = 'stated_source'")
    row = c.fetchone()
    out['stated_source'] = {'exists': bool(row), 'nullable': row and row[0], 'default': row and row[1]}
    c.execute('select to_regclass(%s) is not null', [f'public.{READINESS}'])
    out['readiness_table'] = c.fetchone()[0]
    if out['readiness_table']:
        c.execute(f"select {', '.join(f'has_table_privilege(%s, %s, {p!r})' for p in ('SELECT', 'INSERT', 'UPDATE', 'DELETE'))}",
                  [APP, READINESS] * 4)
        out['app_readiness_privileges'] = dict(zip(('SELECT', 'INSERT', 'UPDATE', 'DELETE'), c.fetchone()))
        c.execute('select tableowner from pg_tables where tablename = %s', [READINESS])
        out['readiness_owner'] = c.fetchone()[0]
    c.execute("select rolsuper, rolcreatedb, rolcreaterole from pg_roles where rolname = %s", [APP])
    out['app_role'] = c.fetchone()
    c.execute("select has_schema_privilege(%s, 'public', 'CREATE')", [APP])
    out['app_create_on_public'] = c.fetchone()[0]
    c.execute("select tableowner, count(*) from pg_tables where schemaname = 'public' group by 1")
    out['table_owners'] = c.fetchall()
    c.execute("select name from django_migrations where app = 'zelda_api' and name >= '0045' order by name")
    out['zelda_from_0045'] = [r[0] for r in c.fetchall()]
    c.execute('select count(*) from django_migrations')
    out['applied_count'] = c.fetchone()[0]
emit(out)
