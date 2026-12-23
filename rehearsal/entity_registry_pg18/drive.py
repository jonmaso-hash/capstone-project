#!/usr/bin/env python3
"""REHEARSAL ONLY (GitHub runner, disposable PostgreSQL 18 service; every password is a dummy for this database).

Roles as in production: the owner `postgres` runs migrations and owns every table; the app role
`interlink_prod_app` (what web and worker connect as) has USAGE on public, no CREATE, and table DML only.
It is granted once, before the upgrade, and never again: the release must need no new grant.

For each candidate (the combined commit, upgraded from each old tree: c6af883 as deployed, and current main):
  F  fresh install: migrate twice, plan order (zelda_api 0047-0050 before billing 0010), no missing migrations,
     the column as created, sqlmigrate
  U  upgrade from c6af883's full migration state:
     U1 old code migrates, app role granted, old code seeds a paid+ready Entity order with a stored report,
        and (positive controls) renders it and opens a checkout before the upgrade
     U2 the candidate's plan: exactly billing.0010 pending; owner applies it
     U3 candidate code (app role): opens the old report, Library, and a checkout with registration
     U4 old c6af883 code (app role; rollout window and service rollback): opens the old report and the
        Library (now holding candidate-written rows), opens a checkout, and inserts a bare ZeldaOrder"""
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import psycopg2

HERE = Path(__file__).resolve().parent
PROBE = HERE / 'probe.py'
CANDIDATES = json.loads(os.environ['CANDIDATES'])
OUT = Path(os.environ.get('REHEARSAL_OUT', 'rehearsal-out')).resolve()
OWNER, OWNER_PW = 'postgres', 'owner-rehearsal-dummy'
APP, APP_PW = 'interlink_prod_app', 'app-rehearsal-dummy'
MIGRATION = 'billing.0010_zeldaorder_entity_registration'
RELEASE_FIRST = ['zelda_api.0047', 'zelda_api.0048', 'zelda_api.0049', 'zelda_api.0050']
T0 = time.time()
RESULTS = []


def log(*parts):
    print(f'[{time.time() - T0:7.1f}s]', *parts, flush=True)


def check(cid, name, ok, detail=''):
    status = 'PASS' if ok is True else ('INFO' if ok is None else 'FAIL')
    RESULTS.append(dict(id=cid, name=name, status=status, detail=detail))
    log(f'{status:4} {cid} {name}' + (f' -- {detail}' if detail else ''))
    return ok


def admin(sql, db='postgres', fetch=False):
    conn = psycopg2.connect(host='127.0.0.1', port=5432, dbname=db, user=OWNER, password=OWNER_PW)
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute(sql)
            return cur.fetchall() if fetch else None
    finally:
        conn.close()


def url(role, db):
    return f'postgres://{role}:{OWNER_PW if role == OWNER else APP_PW}@127.0.0.1:5432/{db}'


def env_for(tree, db, role, extra=None):
    env = dict(os.environ, PYTHONPATH=str(tree), DATABASE_URL=url(role, db), DJANGO_SETTINGS_MODULE='config.settings')
    env.pop('ZELDA_ENTITY_PURCHASES_ENABLED', None)
    env.update(extra or {})
    return env


def manage(tree, db, role, *args):
    r = subprocess.run([sys.executable, 'manage.py', *args], cwd=tree, env=env_for(tree, db, role),
                       capture_output=True, text=True, timeout=1500)
    if r.returncode != 0:
        log(f'manage.py {" ".join(args)} ({tree.name}, {role}) exited {r.returncode}: {r.stderr.strip()[-1500:]}')
    return r.returncode, r.stdout, r.stderr


def probe(tree, db, role, *args, extra=None):
    r = subprocess.run([sys.executable, str(PROBE), *args], cwd=tree, env=env_for(tree, db, role, extra),
                       capture_output=True, text=True, timeout=600)
    lines = [ln[len('RESULT '):] for ln in r.stdout.splitlines() if ln.startswith('RESULT ')]
    if not lines:
        log(f'probe {args} ({tree.name}, {role}) gave no result ({r.returncode}): {r.stderr.strip()[-1500:]}')
        return {'ok': False, 'error': 'no result', 'stderr': r.stderr.strip()[-600:]}
    return json.loads(lines[-1])


def plan(tree, db):
    code, out, _ = manage(tree, db, OWNER, 'showmigrations', '--plan')
    rows = re.findall(r'^\[( |X)\]\s+(\S+)', out, re.M)
    return code, [(mark == 'X', name) for mark, name in rows]


def column(db):
    rows = admin("select data_type, is_nullable, column_default from information_schema.columns "
                 "where table_name = 'billing_zeldaorder' and column_name = 'entity_registration'", db, fetch=True)
    return rows[0] if rows else None


def createdb(db):
    admin(f'drop database if exists {db}')
    admin(f'create database {db} owner {OWNER}')


def grant_app(db):
    for sql in (f'grant connect on database {db} to {APP}', 'revoke create on schema public from public',
                f'grant usage on schema public to {APP}',
                f'grant select, insert, update, delete on all tables in schema public to {APP}',
                f'grant usage, select on all sequences in schema public to {APP}'):
        admin(sql, db)


def short(res, keys=('ok', 'status', 'error', 'stored_entity_registration', 'db_user', 'orders_for_evidence',
                       'stripe_calls', 'order_status', 'report_status', 'switch')):
    return json.dumps({k: res[k] for k in keys if k in res})


def order_check(cid, label, names):
    idx = {n: i for i, n in enumerate(names)}
    first = [next((i for n, i in idx.items() if n.startswith(p)), None) for p in RELEASE_FIRST]
    mig = idx.get(MIGRATION)
    ok = None not in first and mig is not None and max(first) < mig
    check(cid, f'{label}: zelda_api 0047-0050 come before billing.0010 in the plan', ok,
          f'positions {first} vs {mig}')


def fresh(c):
    label, tree, db = c['label'], Path(c['tree']).resolve(), f"fresh_{c['label']}"
    createdb(db)
    code, out, _ = manage(tree, db, OWNER, 'migrate', '--noinput')
    check(f'F1-{label}', f'{label}: fresh migrate as owner exits 0', code == 0)
    code, rows = plan(tree, db)
    check(f'F2-{label}', f'{label}: every migration applied', code == 0 and rows and all(a for a, _ in rows),
          f'{sum(a for a, _ in rows)}/{len(rows)} applied')
    order_check(f'F3-{label}', label, [n for _, n in rows])
    code, out, _ = manage(tree, db, OWNER, 'migrate', '--noinput')
    check(f'F4-{label}', f'{label}: second migrate is a no-op', code == 0 and 'No migrations to apply' in out)
    code, out, _ = manage(tree, db, OWNER, 'makemigrations', '--check', '--dry-run')
    check(f'F5-{label}', f'{label}: no missing migrations', code == 0 and 'No changes detected' in out)
    col = column(db)
    check(f'F6-{label}', f'{label}: column as created (type, nullable, default)', None, str(col))
    has_default = bool(col and col[2])
    check(f'F7-{label}', f"{label}: database default present == expected ({c['expect_db_default']})",
          has_default == c['expect_db_default'], str(col and col[2]))
    code, out, _ = manage(tree, db, OWNER, 'sqlmigrate', 'billing', '0010')
    check(f'F8-{label}', f'{label}: sqlmigrate billing 0010 (PostgreSQL)', None if code == 0 else False,
          ' '.join(out.split())[:600])


def upgrade(c):
    label, tree, db = c['label'], Path(c['tree']).resolve(), f"upgrade_{c['label']}"
    expect_old = c['expect_old_writes']
    OLD, old = Path(c['old_tree']).resolve(), c['old_label']
    createdb(db)
    code, _, _ = manage(OLD, db, OWNER, 'migrate', '--noinput')
    check(f'U1a-{label}', f'{label}: {old} migrates to its full state', code == 0)
    code, rows = plan(OLD, db)
    check(f'U1b-{label}', f'{label}: {old} has nothing pending', code == 0 and rows and all(a for a, _ in rows),
          f'{sum(a for a, _ in rows)}/{len(rows)} applied')
    check(f'U1c-{label}', f'{label}: entity_registration absent before upgrade', column(db) is None)
    grant_app(db)
    can_create = admin(f"select has_schema_privilege('{APP}', 'public', 'CREATE')", db, fetch=True)[0][0]
    check(f'U1d-{label}', f'{label}: app role has no CREATE on public', can_create is False)
    seed = probe(OLD, db, APP, 'seed')
    check(f'U1e-{label}', f'{label}: old code (app role) seeds a paid, ready Entity order + report', seed.get('ok'),
          short(seed, ('ok', 'order', 'error', 'db_user')))
    order = seed.get('order', '00000000-0000-0000-0000-000000000000')
    base = probe(OLD, db, APP, 'render', order)
    check(f'U1f-{label}', f'{label}: positive control: old code renders report, order page, Library before upgrade',
          base.get('ok'), json.dumps(base.get('pages') or base.get('error')))
    base = probe(OLD, db, APP, 'checkout')
    check(f'U1g-{label}', f'{label}: positive control: old code opens an Entity checkout before upgrade',
          base.get('ok'), short(base))

    code, rows = plan(tree, db)
    pending = [n for applied, n in rows if not applied]
    check(f'U2a-{label}', f'{label}: candidate plan: only billing.0010 pending', code == 0 and pending == [MIGRATION],
          str(pending))
    code, out, _ = manage(tree, db, OWNER, 'migrate', '--noinput')
    check(f'U2b-{label}', f'{label}: owner applies it', code == 0 and f'Applying {MIGRATION}... OK' in out,
          ' '.join(out.split())[-200:])
    col = column(db)
    check(f'U2c-{label}', f'{label}: column after upgrade (type, nullable, default)', None, str(col))
    code, out, _ = manage(tree, db, OWNER, 'migrate', '--noinput')
    check(f'U2d-{label}', f'{label}: second migrate is a no-op', code == 0 and 'No migrations to apply' in out)

    res = probe(tree, db, APP, 'render', order)
    check(f'U3a-{label}', f'{label}: candidate (app role) opens the {old} report, order page, Library',
          res.get('ok'), json.dumps(res.get('pages') or res.get('error')))
    res = probe(tree, db, APP, 'checkout')
    stored = res.get('stored_entity_registration') or ''
    check(f'U3b-{label}', f'{label}: candidate (app role) opens a checkout and stores the registration',
          bool(res.get('ok')) and '"FL"' in stored, short(res))

    res = probe(OLD, db, APP, 'render', order)
    check(f'U4a-{label}', f'{label}: old {old} (app role) opens the report, order page, Library after upgrade',
          res.get('ok'), json.dumps(res.get('pages') or res.get('error')))
    for cid, cmd, what in (('U4b', 'checkout', 'opens an Entity checkout'), ('U4c', 'insert', 'inserts a bare ZeldaOrder')):
        res = probe(OLD, db, APP, cmd)
        got = bool(res.get('ok'))
        check(f'{cid}-{label}', f"{label}: old {old} (app role) {what} after upgrade: "
              f"{'succeeds' if got else 'fails'} (expected {'success' if expect_old else 'failure'})",
              got == expect_old, short(res))

    # U5: the Entity purchase switch off on the upgraded database (candidate code, app role).
    off = {'ZELDA_ENTITY_PURCHASES_ENABLED': 'False'}
    res = probe(tree, db, APP, 'paused_checkout', extra=off)
    check(f'U5a-{label}', f'{label}: switch off: Entity checkout refused as paused, no order row, no Stripe call',
          res.get('ok'), short(res))
    res = probe(tree, db, APP, 'finish', extra=off)
    check(f'U5b-{label}', f'{label}: switch off: a paid Entity order finishes (ready) and its report opens',
          res.get('ok'), short(res))
    res = probe(tree, db, APP, 'render', order, extra=off)
    check(f'U5c-{label}', f'{label}: switch off: the {old} saved report, order page and Library (every page) still open',
          res.get('ok'), json.dumps(res.get('pages') or res.get('error')))
    on = probe(tree, db, APP, 'render', order)
    check(f'U5e-{label}', f'{label}: paired control: switch unset gives the same Library placement as switch off',
          bool(on.get('ok')) and (on.get('pages') or {}).get('library') == (res.get('pages') or {}).get('library'),
          json.dumps({'off': (res.get('pages') or {}).get('library'), 'on': (on.get('pages') or {}).get('library')}))
    res = probe(tree, db, APP, 'checkout')
    check(f'U5d-{label}', f'{label}: positive control: switch unset (default on) opens the checkout again',
          res.get('ok'), short(res))


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    version = admin('select version()', fetch=True)[0][0]
    check('P0', 'PostgreSQL server', None if version.startswith('PostgreSQL 18') else False, version[:80])
    admin(f"do $$ begin if not exists (select from pg_roles where rolname = '{APP}') then "
          f"create role {APP} login password '{APP_PW}' nosuperuser nocreatedb nocreaterole; end if; end $$")
    for c in CANDIDATES:
        log(f"=== candidate {c['label']} {c['sha']} upgraded from {c['old_label']} {c['old_sha']}")
        check(f"P1-{c['label']}", f"{c['label']}: candidate {c['sha'][:7]}, old tree {c['old_label']}", None, c['old_sha'])
        if c.get('fresh', True):
            fresh(c)
        upgrade(c)
    fails = [r for r in RESULTS if r['status'] == 'FAIL']
    (OUT / 'results.json').write_text(json.dumps(RESULTS, indent=2), encoding='utf-8')
    lines = ['| id | status | check | detail |', '|---|---|---|---|'] + [
        f"| {r['id']} | {r['status']} | {r['name']} | {r['detail'][:300].replace('|', '/')} |" for r in RESULTS]
    summary = '\n'.join([f'## Entity registry PostgreSQL 18 rehearsal: {"FAIL" if fails else "PASS"}', '',
                         f'{len(RESULTS)} checks, {len(fails)} failed', ''] + lines) + '\n'
    (OUT / 'summary.md').write_text(summary, encoding='utf-8')
    if os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8') as f:
            f.write(summary)
    log(f'{len(RESULTS)} checks, {len(fails)} failed')
    return 1 if fails else 0


if __name__ == '__main__':
    sys.exit(main())
