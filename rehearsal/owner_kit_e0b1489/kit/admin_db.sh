#!/bin/bash
# billing 0010 + growth 0002 and their app-role grants: the owner's admin migration kit. Run ON the EC2 host, from this
# directory, inside tmux (a dropped SSH session then cannot orphan the prompt):
#
#   bash admin_db.sh preflight <release-sha>   admin login; reports the plan and state; changes nothing
#   bash admin_db.sh apply     <release-sha>   typed APPLY; both migrations + six grants in ONE transaction
#   bash admin_db.sh verify    <release-sha>   as the app role; a write on every new table, rolled back
#
# <release-sha> is the full commit to deploy (e0b14896eba8e2a30d0cd08260a1db3434852fcb or later); its image
# interlink-foundry:<sha7> must already be built with that revision label. The admin password is typed at the prompt
# inside the container: it never appears in argv, the env file, docker logs or shell history. Settings come from the
# running web container. No drain is needed: the migrations only create new tables.
set -euo pipefail
cd "$(dirname "$0")"
MODE=${1:-}; FULL=${2:-}
case "$MODE" in preflight|apply|verify) ;; *) echo "usage: admin_db.sh preflight|apply|verify <full-release-sha>"; exit 2;; esac
[[ "$FULL" =~ ^[0-9a-f]{40}$ ]] || { echo "STOP: give the full 40-character release SHA"; exit 2; }
IMG=interlink-foundry:${FULL:0:7}
WEB=${KIT_WEB:-interlink-web-prod}
CA=${KIT_CA:-/home/ubuntu/interlink-production/rds-ca.pem}
read -r -a D <<< "${KIT_DOCKER:-sudo -n docker}"
NAME=launch-ledger-admin-kit

# Refuse a concurrent run BEFORE touching any settings file: the 2026-12-12 kit's leftover sweep ran first and deleted
# a live run's env file.
"${D[@]}" container inspect "$NAME" >/dev/null 2>&1 && { echo "STOP: a $NAME container exists; is another run active?"; exit 1; }

ENVF=""
cleanup(){ if [ -n "$ENVF" ]; then rm -f "$ENVF"; fi; }   # must return 0: set -e applies inside the EXIT trap
trap cleanup EXIT
trap 'exit 130' INT; trap 'exit 143' TERM; trap 'exit 129' HUP
for f in admin.*.env; do [ -e "$f" ] && { rm -f "$f"; echo "removed leftover settings file $f"; }; done

[ "$("${D[@]}" image inspect -f '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$IMG")" = "$FULL" ] \
  || { echo "STOP: $IMG is missing or its revision label is not $FULL"; exit 1; }
[ "$("${D[@]}" inspect -f '{{.State.Running}}' "$WEB" 2>/dev/null)" = true ] || { echo "STOP: $WEB is not running"; exit 1; }
[ -r "$CA" ] || { echo "STOP: CA bundle $CA not readable"; exit 1; }
[ "$MODE" = verify ] || [ -t 0 ] || { echo "STOP: run from an interactive terminal (ssh -t, inside tmux) so the prompts work"; exit 1; }

umask 077
ENVF=$(mktemp -p "$PWD" admin.XXXXXX.env)
python3 env_from_container.py "$WEB" "$ENVF" "${D[@]}" >/dev/null || { echo "STOP: could not read $WEB settings"; exit 1; }
grep -qx 'PGSSLROOTCERT=/run/rds-ca.pem' "$ENVF" || { echo "STOP: $WEB does not use PGSSLROOTCERT=/run/rds-ca.pem"; exit 1; }
NET=$("${D[@]}" inspect -f '{{.HostConfig.NetworkMode}}' "$WEB")
TTY=-i; [ -t 0 ] && TTY=-it
RC=0
"${D[@]}" run --rm $TTY --name "$NAME" --log-driver none --env-file "$ENVF" --network "$NET" \
   -v "$CA":/run/rds-ca.pem:ro -v "$PWD/admin_migrate.py":/run/admin_migrate.py:ro \
   --entrypoint python "$IMG" /run/admin_migrate.py "$MODE" || RC=$?
rm -f "$ENVF"; ENVF=""
[ "$RC" = 0 ] || { echo "admin_migrate.py $MODE exited $RC"; exit "$RC"; }

if [ "$MODE" = apply ]; then
  echo "APPLY PASS. Next: bash admin_db.sh verify $FULL"
elif [ "$MODE" = verify ]; then
  echo "VERIFIED: the app role can read and write all six new tables and still cannot CREATE in public."
  echo "          The schema is ready for $IMG. Deploying the worker and then the web is a separate, approved step."
fi
exit 0
