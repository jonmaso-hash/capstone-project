"""This container's database connection: role and whether it is TLS (read-only)."""
from _boot import emit
from django.db import connection

with connection.cursor() as k:
    k.execute('select current_user, ssl, version from pg_stat_ssl where pid = pg_backend_pid()')
    user, ssl, version = k.fetchone()
emit({'db_user': user, 'ssl': ssl, 'tls_version': version})
