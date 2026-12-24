"""Pure tests of admin_migrate.classify (no Django, no database):  python test_classify.py <kit-dir>"""
import sys

sys.path.insert(0, sys.argv[1])
import admin_migrate as k  # noqa: E402

B, G = k.MIGRATIONS
TB, TG = set(k.TABLES[B]), set(k.TABLES[G])
cases = [
    # name, plan, recorded, present, expected (action, todo) or 'STOP'
    ('fresh: both pending', [B, G], set(), set(), ('migrate', [B, G])),
    ('fresh, executor order growth first', [G, B], set(), set(), ('migrate', [B, G])),
    ('billing done earlier', [G], {B}, TB, ('migrate', [G])),
    ('growth done earlier', [B], {G}, TG, ('migrate', [B])),
    ('both done: grant only', [], {B, G}, TB | TG, ('grant-only', [])),
    ('extra pending migration', [B, G, ('zelda_api', '0051_x')], set(), set(), 'STOP'),
    ('plan missing one', [B], set(), set(), 'STOP'),
    ('duplicate in plan', [B, B], {G}, TG, 'STOP'),
    ('recorded but a table missing', [G], {B}, TB - {'billing_stripeinvoicepayment'}, 'STOP'),
    ('unrecorded but tables exist', [B, G], set(), {'growth_launchcohort'}, 'STOP'),
    ('m2m table left behind', [B, G], set(), {'growth_launchcohort_excluded_users'}, 'STOP'),
    ('recorded, plan still lists it', [B, G], {B}, TB, 'STOP'),
    ('both recorded, growth tables gone', [], {B, G}, TB, 'STOP'),
]
failed = 0
for name, plan, rec, pres, want in cases:
    try:
        got = k.classify(plan, rec, pres)
    except k.Stop as exc:
        got = 'STOP'
        detail = str(exc)
    else:
        detail = ''
    ok = got == want
    failed += not ok
    print(f'{"ok  " if ok else "FAIL"} {name}: {got} {detail[:90]}')
assert len(k.ALL_TABLES) == 6 and len(set(k.ALL_TABLES)) == 6
print(f'{len(cases) - failed}/{len(cases)} passed')
sys.exit(1 if failed else 0)
