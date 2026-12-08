#!/usr/bin/env bash
# One heavy run at a time on this machine: make checks, make ci-local and the pre-push hook run through this script.
#   heavy-lock.sh <target> -- <command...>   run the command once the machine-wide lock is ours
#   heavy-lock.sh --self-test
# The lock is a directory made with mkdir (atomic on macOS, which has no flock): $HEAVY_LOCK_DIR, default
# ~/.cache/ops-ai-heavy.lock, holding pid, tree and target files. A lock whose pid is dead is taken over. A waiter prints
# "waiting for <pid> (<tree>, <target>)" at once and every HEAVY_LOCK_NOTICE seconds (30). CI set (GitHub) skips the
# lock; HEAVY_LOCK=0 skips it and says so. HEAVY_LOCK_HELD marks a run already under the lock, so a heavy run that calls
# another (ci-local, then checks) does not wait on itself.
set -uo pipefail

self_test() {
  local self tmp fails=0 out rc first holder sig
  self=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/$(basename "${BASH_SOURCE[0]}")
  tmp=$(mktemp -d "${TMPDIR:-/tmp}/heavy-lock-test.XXXXXX")
  export HEAVY_LOCK_DIR=$tmp/lock HEAVY_LOCK_NOTICE=1 HEAVY_LOCK_POLL=0.2
  # A run the way a developer's shell sees it: none of the switches set.
  hl() { env -u CI -u HEAVY_LOCK -u HEAVY_LOCK_HELD bash "$self" "$@"; }
  ok() { echo "ok   $1"; }
  bad() { echo "FAIL $1"; fails=$((fails + 1)); }
  dead_pid() { sleep 0 & local p=$!; wait "$p"; echo "$p"; }
  hold_by_hand() { # pid tree target
    mkdir -p "$HEAVY_LOCK_DIR" && printf '%s\n' "$1" >"$HEAVY_LOCK_DIR/pid" && printf '%s\n' "$2" >"$HEAVY_LOCK_DIR/tree" && printf '%s\n' "$3" >"$HEAVY_LOCK_DIR/target"
  }
  free() { rm -rf "$HEAVY_LOCK_DIR"; }

  # 1. A second run waits, says who holds the lock, and runs after the first ends.
  free
  hl first -- bash -c 'sleep 2; echo first-done >>"$0"' "$tmp/order" &
  first=$!
  until [ -f "$HEAVY_LOCK_DIR/pid" ]; do sleep 0.1; done
  hl second -- bash -c 'echo second-ran >>"$0"' "$tmp/order" >"$tmp/second.out" 2>&1
  wait "$first"
  if grep -qE "^waiting for [0-9]+ \(.+, first\)$" "$tmp/second.out" && [ "$(tr '\n' ' ' <"$tmp/order")" = "first-done second-ran " ]; then
    ok "a second run waits for the first"
  else bad "a second run waits for the first: $(cat "$tmp/second.out") / $(cat "$tmp/order" 2>&1)"; fi

  # 2. A lock whose pid is dead is taken over, without waiting.
  free
  hold_by_hand "$(dead_pid)" gone-tree gone-target
  if out=$(hl third -- echo ran 2>&1) && [ "$out" = ran ]; then ok "a stale lock is taken over"; else bad "a stale lock is taken over: $out"; fi

  # 3. CI set: the lock is not touched, even while a live process holds it.
  free
  sleep 30 &
  holder=$!
  hold_by_hand "$holder" other-tree other-target
  if out=$(env -u HEAVY_LOCK -u HEAVY_LOCK_HELD CI=true bash "$self" ci -- echo ran 2>&1) && [ "$out" = ran ] && [ "$(cat "$HEAVY_LOCK_DIR/pid")" = "$holder" ]; then
    ok "CI skips the lock"
  else bad "CI skips the lock: $out"; fi

  # 4. HEAVY_LOCK=0 runs without the lock and logs one line saying so.
  if out=$(env -u CI -u HEAVY_LOCK_HELD HEAVY_LOCK=0 bash "$self" optout -- echo ran 2>&1) && [ "$(printf '%s\n' "$out" | grep -c 'HEAVY_LOCK=0')" = 1 ] && printf '%s\n' "$out" | grep -qx ran; then
    ok "the opt-out logs a line"
  else bad "the opt-out logs a line: $out"; fi
  kill "$holder" 2>/dev/null
  wait "$holder" 2>/dev/null

  # 5. The lock is freed when the command ends (its exit status kept) and on Ctrl-C (a signal to the whole group).
  free
  hl done -- bash -c 'exit 3'
  rc=$?
  if [ "$rc" = 3 ] && [ ! -e "$HEAVY_LOCK_DIR" ]; then ok "the lock is freed on exit"; else bad "the lock is freed on exit (rc $rc)"; fi
  free
  set -m
  hl sig -- sleep 30 &
  sig=$!
  set +m
  until [ -f "$HEAVY_LOCK_DIR/pid" ]; do sleep 0.1; done
  kill -INT -- "-$sig"
  wait "$sig"
  rc=$?
  if [ ! -e "$HEAVY_LOCK_DIR" ] && [ "$rc" != 0 ]; then ok "the lock is freed on Ctrl-C"; else bad "the lock is freed on Ctrl-C (rc $rc)"; fi

  rm -rf "$tmp"
  if [ "$fails" = 0 ]; then echo "heavy-lock self-test: 6 ok"; else echo "heavy-lock self-test: $fails failed"; return 1; fi
}

if [ "${1:-}" = --self-test ]; then self_test; exit $?; fi
if [ -z "${1:-}" ] || [ "${2:-}" != -- ]; then echo "usage: heavy-lock.sh <target> -- <command...>" >&2; exit 2; fi
shift 2
exec "$@" # stub: no lock yet
