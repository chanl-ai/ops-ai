#!/usr/bin/env bash
# Puts idle cloud boxes to sleep. Every BOX_IDLE_EVERY seconds (300) each box in BOX_IDLE_BOXES (default: every
# ops-ai-box-N) that is awake, has no lock holder and no run or use case going is put to sleep with
# scripts/sprite-lane.sh sleep, which gives its own lock back and waits until the box reads cold. An asleep box is never
# woken to be asked. A box is slept only after two checks in a row found it idle, so a builder between two commands is
# not cut off. `--once` makes one pass and exits.
#   make box-idle-sleep [ONCE=1]
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
org=${SPRITE_ORG:-chanl}
sprite=${SPRITE_BIN:-sprite}
lane() { bash "$here/sprite-lane.sh" "$@"; }

boxes() {
  if [ -n "${BOX_IDLE_BOXES:-}" ]; then printf '%s\n' $BOX_IDLE_BOXES; return; fi
  "$sprite" list -o "$org" --prefix ops-ai-box- 2>/dev/null | awk '{print $1}'
}
state() { "$sprite" api -o "$org" -s "$1" / -- -s 2>/dev/null | sed -n '/^{/p' | python3 -c 'import json,sys; print(json.load(sys.stdin)["status"])'; }

idle_once=
pass() {
  local b st lock busy next=
  for b in $(boxes); do
    st=$(state "$b" || true)
    case "$st" in running | warm) ;; *) continue ;; esac
    lock=$(lane lock-status "$b" 2>/dev/null || true)
    busy=$(lane qa-batch-busy "$b" 2>/dev/null || true)
    if [ "$lock" = "box free" ] && [ "$busy" = free ]; then
      case " $idle_once " in
        *" $b "*)
          echo "box-idle-sleep: $b idle twice in a row, sleeping it"
          OWNER=box-idle-sleep lane sleep "$b" || echo "box-idle-sleep: could not sleep $b" >&2
          ;;
        *) next="$next $b" ;;
      esac
    fi
  done
  idle_once=$next
}

while :; do
  pass
  [ "${1:-}" != --once ] || { [ -z "$idle_once" ] || pass; exit 0; }
  sleep "${BOX_IDLE_EVERY:-300}"
done
