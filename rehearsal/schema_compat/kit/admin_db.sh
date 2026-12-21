#!/bin/bash
# Zelda 0047-0050 + readiness-table grant: the owner's admin migration kit. Run ON the EC2 host, from this directory:
#
#   bash admin_db.sh preflight <release-sha>   admin login; reports state and drain; changes nothing
#   bash admin_db.sh apply     <release-sha>   requires DRAINED + typed PAUSED; migrations + grant in ONE transaction
#   bash admin_db.sh verify    <release-sha>   as the app role; heartbeat write rolled back; prints RESUME on PASS
#
# <release-sha> is the full commit of the merged fix; its image interlink-foundry:<sha7> must already be built with
# that revision label. The admin password is typed at the prompt inside the container: it never appears in argv,
# the env file, docker logs or shell history. Settings come from the running web container.
set -euo pipefail
cd "$(dirname "$0")"
MODE=${1:-}; FULL=${2:-}
case "$MODE" in preflight|apply|verify) ;; *) echo "usage: admin_db.sh preflight|apply|verify <full-release-sha>"; exit 2;; esac
[[ "$FULL" =~ ^[0-9a-f]{40}$ ]] || { echo "STOP: give the full 40-character release SHA"; exit 2; }
IMG=interlink-foundry:${FULL:0:7}
WEB=${KIT_WEB:-interlink-web-prod}
CA=${KIT_CA:-/home/ubuntu/interlink-production/rds-ca.pem}
read -r -a D <<< "${KIT_DOCKER:-sudo -n docker}"
NAME=zelda-admin-kit

ENVF=""
cleanup(){ if [ -n "$ENVF" ]; then rm -f "$ENVF"; fi; }   # must return 0: set -e applies inside the EXIT trap
trap cleanup EXIT
trap 'exit 130' INT; trap 'exit 143' TERM; trap 'exit 129' HUP
for f in admin.*.env; do [ -e "$f" ] && { rm -f "$f"; echo "removed leftover settings file $f"; }; done

[ "$("${D[@]}" image inspect -f '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$IMG")" = "$FULL" ] \
  || { echo "STOP: $IMG is missing or its revision label is not $FULL"; exit 1; }
[ "$("${D[@]}" inspect -f '{{.State.Running}}' "$WEB" 2>/dev/null)" = true ] || { echo "STOP: $WEB is not running"; exit 1; }
"${D[@]}" container inspect "$NAME" >/dev/null 2>&1 && { echo "STOP: a $NAME container exists; is another run active?"; exit 1; }
[ -r "$CA" ] || { echo "STOP: CA bundle $CA not readable"; exit 1; }

drain(){ python3 drain_check.py "$WEB" "${D[@]}"; }
DRAIN=0; drain || DRAIN=$?
if [ "$MODE" = apply ] && [ "$DRAIN" != 0 ]; then
  echo "STOP: apply needs every worker drained (see above). Nothing was changed."; exit 1
fi
[ "$MODE" = preflight ] && [ "$DRAIN" != 0 ] && echo "NOTE: not drained yet; apply will refuse until it is."
[ "$MODE" = verify ] || [ -t 0 ] || { echo "STOP: run from an interactive terminal (ssh -t) so the prompts work"; exit 1; }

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

if [ "$MODE" != preflight ]; then
  DRAIN=0; drain || DRAIN=$?
  if [ "$DRAIN" != 0 ]; then
    echo "FAIL: the workers did not stay drained. Do not resume; investigate which node consumed and what ran."; exit 1
  fi
fi
if [ "$MODE" = apply ]; then
  echo "APPLY PASS. Keep the worker drained and insight edits paused; run: bash admin_db.sh verify $FULL"
elif [ "$MODE" = verify ]; then
  echo "RESUME: 0050 and the stated_source database default are verified, and the app role can write heartbeats."
  echo "        Deploy the worker on $IMG (it starts consuming), then the web. Staff insight edits may resume."
fi
exit 0
