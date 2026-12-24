# Admin kit: billing 0010 + growth 0002 and the app-role grants (FOR REVIEW; not uploaded, not run)

For the owner, run on the EC2 host inside tmux. It changes the database schema and six grants; it never changes
containers. Release: main e0b14896eba8e2a30d0cd08260a1db3434852fcb (PR #335). Production is on e0b4389.

## What it does

Production's pending plan from e0b4389 to e0b1489 is exactly:

- `billing.0010_launch_payment_ledger`: creates `billing_stripecheckoutrecord`, `billing_stripeinvoicepayment`
- `growth.0002_launchcohort_launchmember_launchevent_and_more`: creates `growth_launchcohort`,
  `growth_launchcohort_excluded_users`, `growth_launchmember`, `growth_launchevent` (plus 3 unique constraints, 1 check
  constraint, 1 index)

Nothing existing is altered. The running e0b4389 web and worker do not read these tables, so no drain is needed
(the PostgreSQL 18 rehearsal ran the old release 10/10 on the upgraded schema and after reversal).
The app role `interlink_prod_app` has no CREATE on public, so the owner (`postgres`) applies them and then grants:

    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.<each of the 6 tables> TO interlink_prod_app

All ids are identity columns (BigAutoField), so no sequence grant is needed; the kit refuses if one is not.

## Files

- `admin_db.sh`: host wrapper (same design as the 2026-12-21 zelda kit 855768f). Refuses if a previous kit container
  exists *before* sweeping leftover settings files (fixes the 12-12 concurrency gotcha); checks the image revision
  label, the web container and the CA; copies the web container's own settings into a 0600 file removed on every
  exit path; runs `admin_migrate.py` in a one-off `--rm`, `--log-driver none` container of the release image.
- `admin_migrate.py`: `preflight` / `apply` / `verify`.
- `env_from_container.py`: unchanged from 855768f.
- `test_classify.py`: 13 pure state-classification cases (fresh, either one already recorded, both recorded,
  extra/missing plan entries, recorded-without-tables, tables-without-record, leftover M2M table).

## Order (each step needs separate approval)

0. Preconditions: a fresh manual RDS snapshot is Available; automated backups confirmed; production healthy.
   Build and stage `interlink-foundry:e0b1489` (label = full SHA) on the host - the kit runs in that image.
1. `bash admin_db.sh preflight e0b14896eba8e2a30d0cd08260a1db3434852fcb` -> `PREFLIGHT PASS` and the plan.
2. `bash admin_db.sh apply e0b14896eba8e2a30d0cd08260a1db3434852fcb` -> type `APPLY`. One transaction:
   both migrations, a check that all six tables exist, are owned by `postgres` with identity ids, and the six
   grants. `lock_timeout` 10 s; the server drops the transaction if the client dies. Any failure rolls all of it back;
   a rerun resumes from whatever is recorded.
3. `bash admin_db.sh verify e0b14896eba8e2a30d0cd08260a1db3434852fcb` (app role, no password): both recorded, plan
   empty, per table owner `postgres` / identity id / exactly S,I,U,D / no TRUNCATE,REFERENCES,TRIGGER, CREATE on
   public still false, then insert/update/delete on every table through the release's models, rolled back.
4. Only then, separately: deploy worker, then web, on e0b1489.

**Rollback of services** to e0b4389 needs no schema change. **Schema reversal** (only if ever wanted, owner):
`migrate billing 0009` and `migrate growth 0001` drop exactly these tables and their data; re-applying later needs
the grants again (rehearsal-proven).

## Tested so far

Syntax checks, 13/13 classifier cases, kit table list == the release models' tables (6/6). NOT yet run against
PostgreSQL: the rehearsal's `owner_apply.py` (same migrate + grant approach) passed on PG 18 in run 51543567514, but
this kit file itself has not. A disposable PG 18 run of preflight/apply/verify is the next step before use.
