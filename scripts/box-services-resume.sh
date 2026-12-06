#!/usr/bin/env bash
# Runs inside a box before the stack is judged (scripts/sprite-lane.sh: usecases and walk).
# A box that slept or restarted leaves the side services sprite-env keeps (opa, mailpit, greenmail, fakebank, the
# proxies) in "failed" (exit 137/143) and nothing starts them again; `make up` then dies on ConnectionRefused.
# The list is the scripts box-setup.sh's define_service wrote to $BOX/svc, so a new service is picked up with no edit here.
# Quiet when every service runs.
set -uo pipefail
SVC=${BOX_SVC:-$HOME/box/svc}
for file in "$SVC"/*.sh; do
  [ -e "$file" ] || continue
  name=$(basename "$file" .sh)
  sprite-env services get "$name" 2>/dev/null | grep -q '"status":"running"' && continue
  echo "box: starting $name"
  sprite-env services start "$name" >/dev/null 2>&1 || echo "box: could not start $name" >&2
done
