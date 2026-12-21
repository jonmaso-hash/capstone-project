# Admin kit: zelda_api 0047-0050 and the readiness-table grant

This is for the owner, run on the EC2 host. It is not a deploy script: it changes the database schema and one grant.
It never changes containers.

## Files

- `admin_db.sh`: host wrapper. It checks the release image's revision label, the web container and the drain state.
  It copies the web container's own settings into a 0600 file, which is removed on every exit path. Then it runs
  `admin_migrate.py` in a one-off `--rm`, `--log-driver none` container of the release image.
- `admin_migrate.py`: `preflight`, `apply` and `verify`.
- `drain_check.py`: asks every Celery node on the production broker, through the web container, which queues it
  consumes and what tasks it holds. Read-only.
- `env_from_container.py`: copies a container's own settings without printing any value.

The admin password is typed at a hidden prompt inside the container. It never appears in argv, a file, a log or the
shell history.

## Order

`<sha>` is the full SHA of the merged fix, and its image `interlink-foundry:<sha7>` is already built and checked.

0. **Preconditions:**
   - a fresh manual RDS snapshot is *Available*;
   - automated backups are confirmed;
   - production is healthy.
1. **Drain the worker:**
   `sudo docker exec interlink-worker-prod celery -A config control cancel_consumer celery -d production@ec2`.
   Then wait until `active`, `reserved` and `scheduled` are empty. Tell staff not to add or edit Intelligence
   insights in the Django admin.
2. **Preflight:** `bash admin_db.sh preflight <sha>`.
   - It prints `PREFLIGHT PASS` and the plan.
   - If it prints `INTERRUPTED STATE`, an earlier run left 0048 applied without 0050. Old-code insight inserts fail
     until step 3 finishes.
3. **Apply:** `bash admin_db.sh apply <sha>`.
   - It refuses unless the drain check says `DRAINED` and you type `PAUSED`.
   - Then it runs, in **one transaction**, every pending migration of 0047-0050, a state check and
     `GRANT SELECT, INSERT, UPDATE, DELETE ON zelda_api_icmemoworkerreadiness TO interlink_prod_app`.
   - It uses `lock_timeout` 10 s, and the server drops the transaction if the client dies.
   - Any failure, Ctrl-C, dropped SSH session or lock timeout rolls all of it back, so 0048 is never left without its
     default by this kit.
   - It re-checks the drain afterwards and prints `APPLY PASS`.
4. **Verify:** `bash admin_db.sh verify <sha>`, which runs as the app role:
   - 0047-0050 recorded;
   - `stated_source` NOT NULL with DEFAULT `''`;
   - the readiness table owned by `postgres`, with DML for the app role;
   - CREATE on public still false;
   - a heartbeat insert, update and `mark_stopped` through the worker's own `record_heartbeat` code, rolled back.

   It re-checks the drain, then prints `RESUME`.
5. **Only after `RESUME`:** deploy the worker on the release image (it starts consuming), then the web, with the IC
   Memo flags off. Staff insight edits may resume.

**If it stops:** the message says what was found. A rerun of `apply` continues from whatever is recorded.
**Rollback** of the services (the old web and worker images) needs no schema change: 0050's default keeps old-code
inserts working.

**Assumption to confirm on the host:** the web container sets `PGSSLROOTCERT=/run/rds-ca.pem` and uses
`PGSSLMODE=verify-full`. The kit stops if either differs.
