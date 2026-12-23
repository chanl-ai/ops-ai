#!/usr/bin/env bash
# One sprite, one checkout. The laptop keeps its own checkout and its ports.
# This never runs `sprite use`, and exec never forwards a local port.
#
#   scripts/sprite-lane.sh add <name>
#   scripts/sprite-lane.sh exec <name> -- <command>
#
# A warm cloud box is the same sprite with the stack set up inside it (scripts/box-setup.sh). A name that starts with
# ops-ai- is used as given (ops-ai-box-1); any other name becomes ops-ai-lane-<name>.
#   scripts/sprite-lane.sh up <name> [branch] [sha]   create or wake the box and set the stack up in it (sha: the commit to
#                                                     check out; `branch` passes the one its gate checked, empty = the tip)
#   scripts/sprite-lane.sh url <name>           print the one-time link that opens the box in a browser
#   scripts/sprite-lane.sh check <name>         headless through the public address: gate, link, sign-in, chat, API
#   scripts/sprite-lane.sh status <name>        awake or asleep, the branch, the stack's health
#   scripts/sprite-lane.sh sleep <name>         close sessions, leave the stack running, wait for the box to go cold
#   scripts/sprite-lane.sh stop <name>          stop the stack and the side services too, then wait for cold
#   scripts/sprite-lane.sh reset <name> [branch]  fresh main (or the branch) and the seeded database
#   scripts/sprite-lane.sh base <name>          build develop on the box once and save it as the box's base checkpoint
#   scripts/sprite-lane.sh branch <name> <branch>  restore the base checkpoint, then bring the branch up on it
#   scripts/sprite-lane.sh usecases <name> [branch] [uc] [layer]  run the use cases on the branch, logs to .logs/usecases/
#       BOX_LOCAL_BRANCH=1 takes the branch from the box's own clone, not from origin (the qa batch's evidence branches);
#       a uc holding a space or a colon is a list of id[:layer] run with ci_usecases.py, result in .logs/usecases/qa-batch.json
#       CONVERTER=1 runs the document converter worker on the box for the run (a use case that converts a deck or a Word
#       page needs it; the box has no docker), installing LibreOffice first when it is missing; without it none runs
#       The run is detached on the box and followed with short polls, so a dropped connection costs a poll and not the run
#       (BOX_RUN_LIMIT, BOX_RUN_POLL, BOX_RUN_EXEC, BOX_RUN_TRIES and BOX_RUN_BACKOFF below); its id is printed first.
#   scripts/sprite-lane.sh usecases <name> --attach <id>  follow a run that is already going (the session that started it is
#       gone), or fetch the folder and the results of one that ended: each run keeps its own results on the box
#   scripts/sprite-lane.sh run <name> [--attach <id>] -- <command>  any command as such a run, its folder in .logs/box-runs/
#   scripts/sprite-lane.sh qa-batch-up|qa-batch-down|qa-batch-busy|qa-batch-stop-uc <name> [args]  the box half of `make qa-batch` (qa-batch-box.sh)
#   scripts/sprite-lane.sh walk <name> <routes> [as] [widths]  walk console routes in the box, evidence to .logs/agents/
#   scripts/sprite-lane.sh lock|unlock <name>   take or give back the box for OWNER (up, reset, base, branch and
#                                               usecases take it for their own run; a lock over 45 minutes old is stale)
# Checkpoints are copy-on-write and belong to one sprite (`sprite checkpoint` has no clone across sprites), so each box
# in the pool (ops-ai-box-1, ops-ai-try) keeps its own base. No box is created for a branch: the pool is reused.
set -euo pipefail

org=${SPRITE_ORG:-chanl}
die() { echo "sprite-lane: $*" >&2; exit 1; }
sprite_bin() { printf '%s\n' "${SPRITE_BIN:-sprite}"; }

# The install flags become lines of the box's .env, which make reads as assignments: a newline starts another line, `#`
# cuts the value and `$(` runs a command. Refused here, before any call to the box, whichever verb carries them.
for flag in OPS_FLAGS OPS_RISK_SOURCE; do
  case "${!flag:-}" in
    *[!A-Za-z0-9_,.:-]*)
      echo "sprite-lane: $flag may hold only letters, digits and _ , . : -" >&2
      exit 2
      ;;
  esac
done

sprite_name() {
  if [[ "$1" =~ ^ops-ai-[a-z0-9-]{1,40}$ ]]; then printf '%s\n' "$1"; return; fi
  [[ "$1" =~ ^[a-z][a-z0-9-]{0,30}$ ]] || die "name is a lowercase letter, then lowercase letters, digits or hyphens"
  printf 'ops-ai-lane-%s\n' "$1"
}

exists() { "$(sprite_bin)" list -o "$org" --prefix "$1" 2>/dev/null | grep -q "^$1 *$"; }
box_json() { "$(sprite_bin)" api -o "$org" -s "$1" / -- -s 2>/dev/null | sed -n '/^{/p'; }
box_url() { box_json "$1" | python3 -c 'import json,sys; print(json.load(sys.stdin)["url"].rstrip("/"))'; }
# Read from the box over the CLI; only `url` and `check` use it, and `check` hands it to node through the environment.
box_key() { "$(sprite_bin)" exec -o "$org" -s "$1" --no-port-forward -- bash -c 'cat "$HOME/box/key"' 2>/dev/null | tr -d '\r\n'; }
box_state() { box_json "$1" | python3 -c 'import json,sys; print(json.load(sys.stdin)["status"])'; }

BASE_TAG=box-base
# The lines of box-setup.sh and box-stack.sh (on stdin) that decide what the base holds: pinned versions, the apt
# package list, Chromium. Comment lines are prose, so rewording one never rebuilds every box's base.
setup_lines() { grep -vE '^[[:space:]]*#' | grep -E '_VERSION=|apt-get install|for p in .*dpkg|playwright install'; }
# The base holds what does not depend on the branch; it is stale when develop's lockfiles or the pinned side programs change.
base_hash() {
  local repo; repo=$(cd "$(dirname "$0")/.." && pwd)
  git -C "$repo" fetch -q origin develop
  { git -C "$repo" rev-parse origin/develop:pnpm-lock.yaml origin/develop:uv.lock
    git -C "$repo" show origin/develop:scripts/box-setup.sh origin/develop:scripts/box-stack.sh | setup_lines; } |
    shasum | cut -c1-12
}
# The box runs the copies of box-setup.sh and box-stack.sh this checkout holds, and this script's own steps: a checkout
# that lacks develop's last fetched commits on them sends steps develop has already fixed. Refused before any call to
# the box; commits the branch itself makes to these files are not missing ones. BOX_STALE_OK=1 sends them anyway.
box_scripts_current() {
  [ -z "${BOX_STALE_OK:-}" ] || return 0
  local repo missing
  repo=$(cd "$(dirname "$0")/.." && pwd)
  # Offline, the last fetched develop still names every commit this checkout lacked then.
  if ! git -C "$repo" fetch -q origin develop; then
    git -C "$repo" rev-parse -q --verify origin/develop >/dev/null ||
      die "could not fetch origin's develop and none was fetched before; BOX_STALE_OK=1 sends the box scripts anyway"
    echo "sprite-lane: could not fetch origin's develop; checking the box scripts against the last one fetched" >&2
  fi
  missing=$(git -C "$repo" log --format='%h %s' HEAD..origin/develop -- \
    scripts/box-setup.sh scripts/box-stack.sh scripts/sprite-lane.sh)
  [ -z "$missing" ] && return 0
  die "this checkout lacks $(printf '%s\n' "$missing" | wc -l | tr -d ' ') develop commit(s) on the box scripts, newest $(printf '%s\n' "$missing" | head -1); send from a tree at develop's tip (or merge develop in), or BOX_STALE_OK=1"
}
# One `sprite exec` of <command> on <sprite>, with the script for bash -s on stdin. A network drop of a few seconds
# fails the call before the command starts (the CLI's own line "Error: failed to start sprite command: failed to
# connect ...", never the command's output); only then is it tried again (retry_wait, BOX_RUN_TRIES). Any other failure returns at once: a command that started is never rerun.
# Stdin is kept in a file so a retry sends the same script.
COPY_TRIES=4
part_sum() { # <file>: its sha256
  if command -v sha256sum >/dev/null 2>&1; then sha256sum "$1"; else shasum -a 256 "$1"; fi | cut -d' ' -f1
}
# Brings a run's test-results folders from the box into <dest>. The box packs them into one gzip tar cut into 2 MB parts
# (the box's connection does not carry 20 MB in one go); each part is fetched alone, checked against the box's sha256 and
# fetched again into a fresh file when it drops or differs (COPY_TRIES tries, COPY_RETRY_WAIT seconds apart), so a drop
# loses one part, not the set. Every file the box listed that is not in <dest> afterwards is named on
# stderr and makes the return status 1; the others are kept.
copy_evidence() { # <sprite> <dest>
  local sprite=$1 dest=$2 list parts p f want got try missed=0 tmp all why rc sum ok
  # One "<bytes> <path>" line per file, from the box; a file the box cannot read is -1, so it is never counted as kept.
  list=$(sprite_exec "$sprite" bash -c \
    'cd "$HOME/ops-ai" && for x in test-results packages/usecase-bdd/test-results; do
       [ -d "$x" ] && find "$x" -type f | while IFS= read -r f; do
         if [ -r "$f" ]; then printf "%s %s\n" "$(wc -c <"$f" | tr -d " ")" "$f"; else printf -- "-1 %s\n" "$f"; fi
       done
     done; true' </dev/null) \
    || { echo "sprite-lane: could not list the evidence on $sprite" >&2; return 1; }
  [ -n "$list" ] || return 0
  # One "<sha256>  <part>" line per 2 MB part, from the box.
  parts=$(sprite_exec "$sprite" bash -c \
    'cd "$HOME/ops-ai" && d= && for x in test-results packages/usecase-bdd/test-results; do [ -d "$x" ] && d="$d $x"; done
     rm -rf "$HOME/box/evidence-parts" && mkdir -p "$HOME/box/evidence-parts" &&
     tar -cz $d 2>/dev/null | split -b 2m - "$HOME/box/evidence-parts/part-" &&
     cd "$HOME/box/evidence-parts" && { sha256sum part-* 2>/dev/null || shasum -a 256 part-*; }' </dev/null) \
    || { echo "sprite-lane: could not pack the evidence on $sprite" >&2; return 1; }
  mkdir -p "$dest"
  tmp=$(mktemp -d)
  while read -r sum p; do
    [ -n "$p" ] || continue
    ok=0
    for ((try = 1; try <= COPY_TRIES; try++)); do
      # A part is kept only when its sha256 is the box's; a short or garbled one is fetched again into a fresh file.
      if "$(sprite_bin)" exec -o "$org" -s "$sprite" --no-port-forward -- bash -c 'cat "$HOME/box/evidence-parts/$1"' _ "$p" </dev/null >"$tmp/$p" 2>/dev/null \
        && [ "$(part_sum "$tmp/$p")" = "$sum" ]; then
        ok=1
        break
      fi
      rm -f "$tmp/$p"
      sleep "${COPY_RETRY_WAIT:-2}"
    done
    if [ "$ok" -ne 1 ]; then
      echo "sprite-lane: could not fetch evidence part $p from $sprite after $COPY_TRIES tries" >&2
      missed=1
    fi
  done <<<"$parts"
  # A part that never came leaves the stream cut short; what unpacks before the cut is kept but the copy still fails.
  all=$(mktemp)
  # shellcheck disable=SC2046
  (cd "$tmp" && [ -n "$(ls)" ] && cat $(ls)) >"$all" 2>/dev/null
  # gzip -t exits 2 for a warning only (zero padding after the stream, which tar's block size can add); 1 is a cut stream.
  why=$(gzip -t "$all" 2>&1) && rc=0 || rc=$?
  if [ "$rc" -ne 0 ] && [ "$rc" -ne 2 ]; then
    echo "sprite-lane: the evidence archive from $sprite is cut short or damaged (${why:-no data}; $(wc -c <"$all" | tr -d ' ') bytes)" >&2
    missed=1
  fi
  tar -xz -C "$dest" <"$all" 2>/dev/null || true
  rm -rf "$tmp" "$all"
  # Each file must be as long as the box says; a cut-short video is not a kept one.
  while read -r want f; do
    [ -n "$f" ] || continue
    got=$({ wc -c <"$dest/$f"; } 2>/dev/null | tr -d ' ') || got=
    [ "${got:--2}" = "$want" ] && continue
    echo "sprite-lane: could not copy $f from $sprite (box $want bytes, here ${got:-none})" >&2
    missed=1
  done <<<"$list"
  return "$missed"
}

sprite_exec() { # <sprite> <command...>
  local sprite=$1 in err rc tries=0
  shift
  in=$(mktemp) && err=$(mktemp) || return 1
  cat >"$in"
  while :; do
    rc=0
    "$(sprite_bin)" exec -o "$org" -s "$sprite" --no-port-forward -- "$@" <"$in" 2>"$err" || rc=$?
    cat "$err" >&2
    [ "$rc" -ne 0 ] && grep -qE '^Error: failed to (start sprite command|connect)' "$err" || break
    tries=$((tries + 1))
    retry_wait "$tries" || { echo "sprite-lane: gave up on $sprite after $((tries - 1)) tries" >&2; break; }
    echo "sprite-lane: could not reach $sprite, retrying (try $tries)" >&2
  done
  rm -f "$in" "$err"
  return "$rc"
}

# Puts the stand-ins' private address and the side services' host names on the box (scripts/box-standin-address.sh);
# a checkpoint restore can drop the address and a restart drops the names.
standin_address() {
  sprite_exec "$1" env BOX_STEP=standin-address bash -s \
    <"$(dirname "$0")/box-standin-address.sh" || die "could not set the stand-in address in $1"
}
# Side services a sleep or restart left "failed"; box-stack.sh's box_side_up is the one place that starts them.
resume_services() {
  sprite_exec "$1" bash -s side \
    <"$(dirname "$0")/box-stack.sh" || die "could not restart the side services in $1"
}
# The newest checkpoint of the box tagged as a base for this hash (any hash when none is given).
base_id() {
  "$(sprite_bin)" checkpoint list -o "$org" -s "$1" 2>/dev/null | awk -v t="$BASE_TAG $2" 'index($0, t) {print $1; exit}'
}

# One owner drives a box at a time (scripts/box-lock.sh runs inside it, on the box's clock). The verbs that move the
# box's checkout or stack take the lock under OWNER (default <user>@<checkout folder>) first, renew it while they run,
# and give it back when they end; a `make box-lock` hold of the same owner stays theirs. Nested calls ($0 reset, $0 up,
# $0 stop) run under the caller's lock (BOX_LOCK_HELD).
box_lock() {
  sprite_exec "$1" env "VERB=$2" "OWNER=${OWNER:-}" "KIND=${3:-run}" \
    bash -s <"$(dirname "$0")/box-lock.sh"
}
# The cloud box is scarce: a run starts only for a commit with a green (a ci-ok run or a logged ci-local pass;
# scripts/box_gate.py), and a pull request gets 2 counted runs, more on the card's `box-runs: N` note. box_gate.py prints
# the limit; box-lock.sh keeps the count on the box. $1 box, $2 branch, $3 `count` for the verbs that cost a run.
# A gated branch's box is told the commit that was checked (BOX_GATED_SHA, a variable of this process; `branch` hands it
# to `up` as an argument, never through the environment, which a direct `up` would read stale) and
# fetches exactly it, not the branch by name: origin's branch can move between this check and the box's fetch (the
# generated-commit job pushes to a pull request's branch), and the green belongs to the commit that was checked.
# develop, main, hotfix/* and dependabot/* leave it empty and run the branch's tip.
gate_box() {
  local limit sha
  BOX_GATED_SHA=
  [ "$2" != develop ] && [ "$2" != main ] || return 0
  sha=$(git rev-parse --verify -q "$2^{commit}" 2>/dev/null || git rev-parse --verify -q "origin/$2^{commit}" 2>/dev/null || true)
  limit=$(python3 "$(dirname "$0")/box_gate.py" "$2" ${sha:+"$sha"}) || exit 1
  # hotfix/* and dependabot/* are never counted or capped; push_gate.py names them (exact prefixes), so box_gate.py and
  # this count read one list.
  python3 "$(dirname "$0")/push_gate.py" exempt "$2" && return 0
  BOX_GATED_SHA=$sha
  [ "${3:-}" = count ] || return 0
  default_owner "$1"
  "$(sprite_bin)" exec -o "$org" -s "$1" --no-port-forward -- env VERB=runs "OWNER=$OWNER" "BRANCH=$2" "SHA=$sha" "LIMIT=$limit" \
    bash -s <"$(dirname "$0")/box-lock.sh" || exit 1
  # The flow score (the flow-score numbers) count box runs per pull request from this line.
  mkdir -p "$HOME/.local/state/ops-ai" 2>/dev/null &&
    printf '%s %s %s %s\n' "$(date +%s)" "$2" "$sha" "$OWNER" >>"$HOME/.local/state/ops-ai/box-runs.log" || true
}
default_owner() {
  [ -n "${OWNER:-}" ] && return 0
  OWNER=$(printf '%s@%s' "${USER:-someone}" "$(basename "$PWD")" | tr -c 'A-Za-z0-9._@-' '-')
  export OWNER
  echo "sprite-lane: OWNER unset; driving $1 as $OWNER"
}
hold_box() {
  local out parent=$$
  default_owner "$1"
  # A nested call ($0 reset|up|stop from base and branch) runs under its parent's lock, which BOX_LOCK_HELD names. The
  # variable is only a claim, since any shell can inherit it: the box answers it, because a renew succeeds for the lock's
  # own OWNER and nobody else. Without that answer the lock is taken like any other.
  if [ "${BOX_LOCK_HELD:-}" = "$1" ] && box_lock "$1" renew >/dev/null 2>&1; then
    BOX_LOCK_KIND=${BOX_LOCK_KIND:-run}
    return 0
  fi
  out=$(box_lock "$1" take) || exit 1
  echo "$out"
  # Whether this run took the lock (and gives it back) or found the owner's hold, from what box-lock.sh answered.
  case "$out" in *kept*) BOX_LOCK_KIND=hold ;; *) BOX_LOCK_KIND=run ;; esac
  export BOX_LOCK_HELD=$1 BOX_LOCK_KIND
  # Renewed while this process lives, so a run past 45 minutes is not taken over; a killed run stops renewing.
  (while sleep "${BOX_LOCK_RENEW:-300}" && kill -0 "$parent" 2>/dev/null; do box_lock "$1" renew || exit 0; done) \
    >/dev/null 2>&1 &
  BOX_LOCK_RENEWER=$!
  trap 'release_box "'"$1"'"' EXIT
}
release_box() {
  [ -n "${BOX_LOCK_RENEWER:-}" ] || return 0
  kill "$BOX_LOCK_RENEWER" 2>/dev/null
  BOX_LOCK_RENEWER=
  [ "$BOX_LOCK_KIND" = hold ] || box_lock "$1" release >/dev/null || true
}

# A verb that restarts or replaces the box's stack (up, reset, branch, base, stop, sleep, walk) is refused, exit 2, naming
# the holder and what holds the box, while another owner's lock is fresh or the box is busy: a run is going, the qa batch
# holds it, or use cases are running (the answer of qa-batch-box.sh `busy`, the question the qa batch asks too). The
# decision is box-lock.sh's `guard`. It is asked before the lock is taken, because a take of a stale lock would hide a
# run that is still going, and in nested calls too: BOX_LOCK_HELD says nothing about whether the box is busy.
guard_restart() { # <sprite>
  default_owner "$1"
  local busy rc=0
  busy=$(sprite_exec "$1" bash -s -- busy <"$(dirname "$0")/qa-batch-box.sh") || die "could not ask $1 whether it is busy"
  sprite_exec "$1" env VERB=guard "OWNER=$OWNER" "NAME=$1" "BUSY=$busy" bash -s \
    <"$(dirname "$0")/box-lock.sh" || rc=$?
  [ "$rc" -eq 0 ] || exit "$rc"
}

# --- detached runs ----------------------------------------------------------------------------------------------------
# A run that outlives one `sprite exec`: a single exec held open for hours ended with "connection closed" and the run
# half done. The run starts detached on the box (scripts/qa-batch-box.sh run: log, status and start time in
# ~/box/runs/<id>) and this side polls it with short execs, so a dropped connection costs one poll and not the run.
#   BOX_RUN_LIMIT=43200  seconds a run may take in all before it is ended as failed (twelve hours: 121 rows took 4 hours,
#                        so the 171 api rows alone take 5.7 before any ui row)
#   BOX_RUN_POLL=5       seconds between polls              BOX_RUN_EXEC=30    seconds one poll may take
#   BOX_RUN_TRIES=5      retries of a dropped poll          BOX_RUN_BACKOFF=2  first wait, doubled with each retry
box_script() { # <sprite> <verb> [args...]: one verb of scripts/qa-batch-box.sh, run on the box
  local sprite=$1
  shift
  "$(sprite_bin)" exec -o "$org" -s "$sprite" --no-port-forward -- bash -s -- "$@" <"$(dirname "$0")/qa-batch-box.sh"
}
# After the nth failed try wait, doubling from BOX_RUN_BACKOFF; false once BOX_RUN_TRIES retries are used up.
retry_wait() { # <failed tries so far>
  [ "$1" -le "${BOX_RUN_TRIES:-5}" ] || return 1
  sleep $((${BOX_RUN_BACKOFF:-2} * (1 << ($1 - 1))))
}
# A poll's answer is a header line, then the bytes the header counts. False when the exec dropped, failed, ran past
# BOX_RUN_EXEC seconds (macOS has no timeout(1), so the exec is watched from here) or answered short.
box_poll() { # <sprite> <id> <offset> <file for the answer>
  local sprite=$1 id=$2 offset=$3 into=$4 pid left first want got
  "$(sprite_bin)" exec -o "$org" -s "$sprite" --no-port-forward -- bash -s -- poll "$id" "$offset" "${BOX_RUN_CHUNK:-200000}" \
    <"$(dirname "$0")/qa-batch-box.sh" >"$into" 2>"$into.err" &
  pid=$!
  left=$((${BOX_RUN_EXEC:-30} * 5))
  while kill -0 "$pid" 2>/dev/null; do
    if [ "$left" -le 0 ]; then
      kill "$pid" 2>/dev/null || true
      wait "$pid" 2>/dev/null || true
      echo "the poll ran past ${BOX_RUN_EXEC:-30}s" >>"$into.err"
      return 1
    fi
    sleep 0.2
    left=$((left - 1))
  done
  wait "$pid" || return 1
  first=$(head -n 1 "$into")
  case "$first" in state=*) ;; *) return 1 ;; esac
  want=${first#*chunk=}
  want=${want%% *}
  got=$(($(wc -c <"$into") - ${#first} - 1))
  [ "$got" -eq "$want" ] 2>/dev/null
}
valid_id() { # <run id>: the box refuses any other, but its answer would be taken for a dropped poll and retried
  [[ "$1" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]] || die "an id is letters, digits, dots, hyphens and underscores: $1"
}
kv() { # <header line> <key>: the value of key=value in a poll's header
  local w
  for w in $1; do
    case "$w" in "$2="*) echo "${w#*=}"; return 0 ;; esac
  done
}
# Follows run <id> to its end, copying its new log lines to the screen and to <out>/run.log, and returns the run's exit
# code. 124: past its limit, ended here. 75: the polls gave up and the run keeps going. 70: its process is gone. 66: no such run.
box_follow() { # <sprite> <id> <out dir> <how to follow it again, ending where the id goes>
  local sprite=$1 id=$2 out=$3 again=$4 offset=0 drops=0 stops=0 tmp first state code size chunk elapsed limit
  tmp=$(mktemp -d)
  : >"$out/run.log"
  while :; do
    if ! box_poll "$sprite" "$id" "$offset" "$tmp/poll"; then
      drops=$((drops + 1))
      if ! retry_wait "$drops"; then
        echo "sprite-lane: $drops polls of run $id in a row failed ($(tail -n 1 "$tmp/poll.err" 2>/dev/null)); it keeps going on $sprite" >&2
        echo "sprite-lane: follow it again with: $again$id" >&2
        rm -rf "$tmp"
        return 75
      fi
      continue
    fi
    drops=0
    first=$(head -n 1 "$tmp/poll")
    state=$(kv "$first" state)
    code=$(kv "$first" code)
    size=$(kv "$first" size)
    chunk=$(kv "$first" chunk)
    elapsed=$(kv "$first" elapsed)
    limit=$(kv "$first" limit)
    tail -n +2 "$tmp/poll" | tee -a "$out/run.log"
    offset=$((offset + chunk))
    # More of the log is waiting: ask again at once, and give no verdict before the whole log is here.
    if [ "$offset" -lt "$size" ]; then continue; fi
    case "$state" in
      exit) rm -rf "$tmp"; return "$code" ;;
      lost) rm -rf "$tmp"; echo "sprite-lane: run $id on $sprite has no process and no exit status (did the box restart?)" >&2; return 70 ;;
      missing) rm -rf "$tmp"; echo "sprite-lane: no run $id on $sprite" >&2; return 66 ;;
    esac
    if [ "$elapsed" -gt "$limit" ]; then
      echo "sprite-lane: run $id passed its limit of ${limit}s; ending it as failed"
      until box_script "$sprite" stop "$id"; do
        stops=$((stops + 1))
        retry_wait "$stops" || { echo "sprite-lane: could not end run $id on $sprite; it is still running" >&2; break; }
      done
      rm -rf "$tmp"
      return 124
    fi
    # Under 15 s: a box with no command attached freezes after about 15 s, and while it is frozen the run, every wait inside
    # it and its time limit stand still. Each poll is a command attached for a moment.
    sleep "${BOX_RUN_POLL:-5}"
  done
}
# Starts the run, or follows the one named in <attach>; follows it to its end and copies its folder from the box into
# <out>. The id is printed first: a session that dies can come back to the run with it.
box_detached() { # <sprite> <id> <out dir> <attach id or empty> <how to follow it again> <script> [NAME=value ...]
  local sprite=$1 id=$2 out=$3 attach=$4 again=$5 script=$6 rc=0
  shift 6
  if [ -z "$attach" ]; then
    "$(sprite_bin)" exec -o "$org" -s "$sprite" --no-port-forward -- env "$@" bash -s -- run "$id" "${BOX_RUN_LIMIT:-43200}" "$script" \
      <"$(dirname "$0")/qa-batch-box.sh" || return $?
    echo "run: $id (follow it again with: $again$id)"
  else
    echo "run: $id (following the run that is already going)"
  fi
  box_follow "$sprite" "$id" "$out" "$again" || rc=$?
  if [ "$rc" -ne 75 ]; then
    "$(sprite_bin)" exec -o "$org" -s "$sprite" --no-port-forward -- bash -c 'cd ~/box/runs && tar -cz "$1"' _ "$id" |
      tar -xz -C "$out" 2>/dev/null || true
  fi
  return "$rc"
}

# --- the lane box workflow (docs/architecture/cloud-boxes.md) ------------------------------------------------------------
# A builder edits in a files-only tree on the Mac (make lane FILES_ONLY=1). `sync` makes the box's checkout that tree,
# `dev` serves the box's console from the dev server, `open` forwards its address to this Mac, `uc` runs use cases on the
# box and brings the video and trace back, and `commit` commits on the box, where the installs the repo's checks need
# are. Nothing here pushes: the push stays on the Mac (make push), and no credential reaches the box.

# Sums a stream; sha1sum is on every Linux box, shasum on the Mac.
sum1() { if command -v sha1sum >/dev/null 2>&1; then sha1sum; else shasum; fi; }
# The hash of every file git sees in the current folder (tracked, or untracked and not ignored) that exists, by name and
# content; a link counts by its target text. The same function runs here and on the box (declare -f sends it), so two
# equal hashes mean two equal trees.
tree_hash() {
  local names f
  names=$(mktemp)
  git ls-files -z -co --exclude-standard | tr '\0' '\n' | LC_ALL=C sort -u >"$names.all"
  : >"$names"
  : >"$names.links"
  while IFS= read -r f; do
    if [ -L "$f" ]; then printf 'L %s %s\n' "$f" "$(readlink "$f")" >>"$names.links"
    elif [ -f "$f" ]; then printf '%s\n' "$f" >>"$names"; fi
  done <"$names.all"
  { cat "$names.links"; git hash-object --no-filters --stdin-paths <"$names" | paste -d' ' - "$names"; } | sum1 | cut -c1-12
  rm -f "$names" "$names.all" "$names.links"
}
box_tree_hash() { # <sprite>: tree_hash of the box's checkout
  sprite_exec "$1" bash -c "$(declare -f sum1 tree_hash); cd \"\$HOME/ops-ai\" && tree_hash" </dev/null
}
# Heavy verbs (dev, walk, usecases) refuse a box whose load is above its cores; `run` makes the check on the box itself.
box_load_ok() { box_script "$1" load || exit 3; }
# True on a real box (it has sprite-env); the tests' stand-in has none, and its stand-in address step would touch this machine.
on_real_box() { [ "$(sprite_exec "$1" bash -c 'command -v sprite-env >/dev/null 2>&1 && echo 1 || true' </dev/null)" = 1 ]; }
# The Mac port of a box's local address: 5N00 for ops-ai-box-N, or BOX_OPEN_PORT.
box_port() { # <sprite>
  if [ -n "${BOX_OPEN_PORT:-}" ]; then
    [[ "$BOX_OPEN_PORT" =~ ^[0-9]{4,5}$ ]] || die "BOX_OPEN_PORT is a port number"
    echo "$BOX_OPEN_PORT"
    return
  fi
  [[ "$1" =~ ^ops-ai-box-([1-9])$ ]] || die "$1 has no local port of its own (5N00 is for ops-ai-box-N): set BOX_OPEN_PORT"
  echo "5${BASH_REMATCH[1]}00"
}
# What listens on a port of this Mac, "pid 12 (node)", nothing when it is free.
port_holder() { # <port>
  local out pid cmd
  if command -v lsof >/dev/null 2>&1; then
    out=$(lsof -nP -iTCP:"$1" -sTCP:LISTEN -Fpc 2>/dev/null || true)
    pid=$(printf '%s\n' "$out" | sed -n 's/^p//p' | head -1)
    cmd=$(printf '%s\n' "$out" | sed -n 's/^c//p' | head -1)
    if [ -n "$pid" ]; then echo "pid $pid ($cmd)"; return 0; fi
  fi
  if (exec 3<>"/dev/tcp/127.0.0.1/$1") 2>/dev/null; then echo "a process this machine would not name"; fi
}
# The tree this command was run from: its folder is the tree sync sends and commit gives the commit back to.
lane_tree() {
  local top
  top=$(git rev-parse --show-toplevel 2>/dev/null) || die "run this from the lane's tree: this folder is not a git tree"
  cd "$top"
}
# What the box runs for sync: the files arrive as a tarball on stdin; a file the tree no longer has (deleted, renamed away,
# or gone with a branch switch) is removed first, by what git sees on the box before the new files land.
BOX_SYNC_SH='set -euo pipefail
cd "$HOME/ops-ai"
mkdir -p "$HOME/box"
cat >"$HOME/box/sync.tgz"
tar -tzf "$HOME/box/sync.tgz" | LC_ALL=C sort -u >"$HOME/box/sync.new"
git ls-files -z -co --exclude-standard | tr "\0" "\n" | LC_ALL=C sort -u >"$HOME/box/sync.old"
LC_ALL=C comm -23 "$HOME/box/sync.old" "$HOME/box/sync.new" | while IFS= read -r f; do rm -f -- "$f"; done
tar -xzf "$HOME/box/sync.tgz"'
# Puts the box on the tree's commit and branch name, keeping the files as they are: its index and branch then show the
# slice as changes against the same commit the Mac tree has, which is what a commit made there is built on.
BOX_ALIGN_SH='set -euo pipefail
cd "$HOME/ops-ai"
if [ "$2" = HEAD ]; then git update-ref --no-deref HEAD "$1"; else git symbolic-ref HEAD "refs/heads/$2"; git update-ref "refs/heads/$2" "$1"; fi
git reset -q'
# The commit on the box: the tree's files, named to make commit, which runs the repo's two hooks there.
BOX_COMMIT_SH='set -euo pipefail
cd "$HOME/ops-ai"
[ "$(git rev-parse HEAD)" = "$1" ] || { echo "the box is not at $1; run make box-sync first" >&2; exit 1; }
names=$({ git diff --name-only -z HEAD; git ls-files -z --others --exclude-standard; } | tr "\0" "\n" | LC_ALL=C sort -u)
[ -n "$names" ] || { echo "nothing to commit: this tree has no change" >&2; exit 1; }
if printf "%s\n" "$names" | grep -q "[[:space:]]"; then echo "make commit takes names without spaces; rename the file with a space in its name" >&2; exit 1; fi
export PATH="$HOME/box/bin:$PATH" UV_PYTHON=3.12
make commit FILES="$(printf "%s\n" "$names" | tr "\n" " ")" MSG="$MSG" ${BODY:+BODY="$BODY"} ${CHANGELOG:+CHANGELOG="$CHANGELOG"}
git bundle create -q "$HOME/box/commit.bundle" HEAD "^$1"'

case "${1:-}" in
  add)
    name=${2:?usage: sprite-lane.sh add <name>}
    sprite=$(sprite_name "$name")
    "$(sprite_bin)" create --skip-console -o "$org" "$sprite"
    ;;
  exec)
    name=${2:?usage: sprite-lane.sh exec <name> -- <command>}
    shift 2
    [ "${1:-}" = "--" ] || die "usage: sprite-lane.sh exec <name> -- <command>"
    shift
    [ "$#" -gt 0 ] || die "usage: sprite-lane.sh exec <name> -- <command>"
    sprite=$(sprite_name "$name")
    "$(sprite_bin)" exec -o "$org" -s "$sprite" --no-port-forward -- "$@"
    ;;
  up | reset)
    verb=$1
    name=${2:?usage: sprite-lane.sh $verb <name>${verb/reset/}}
    sprite=$(sprite_name "$name")
    branch=${3:-main} gated=${4:-}
    box_scripts_current
    exists "$sprite" || "$(sprite_bin)" create --skip-console -o "$org" "$sprite"
    guard_restart "$sprite"
    hold_box "$sprite"
    origin=$(box_url "$sprite")
    # The address is public; the box's own gate (scripts/box-setup.sh) admits only browsers that opened the link from
    # `make box-url`. Fly's org-only setting would strip the app's Authorization header on every call.
    # The sprites API sometimes times out on this call; it is safe to repeat.
    ok=
    for _ in 1 2 3; do "$(sprite_bin)" config update -o "$org" -s "$sprite" --url-auth public >/dev/null && { ok=1; break; }; sleep 5; done
    [ -n "$ok" ] || die "could not set $sprite's address to public after 3 tries"
    reset_flag=; [ "$verb" = reset ] && reset_flag=1
    # First: box-setup.sh starts the stack, which needs the side services' host names.
    standin_address "$sprite"
    # box-stack.sh goes in front: it holds the stack start box-setup.sh calls, the same one a use-case run uses.
    sprite_exec "$sprite" \
      env "BRANCH=$branch" "OPS_PUBLIC_ORIGIN=$origin" "BOX_RESET=$reset_flag" \
      "OPS_FLAGS=${OPS_FLAGS:-}" "OPS_RISK_SOURCE=${OPS_RISK_SOURCE:-}" "SHA=$gated" bash -s \
      < <(cat "$(dirname "$0")/box-stack.sh" "$(dirname "$0")/box-setup.sh")
    ;;
  base)
    sprite=$(sprite_name "${2:?usage: sprite-lane.sh base <name>}")
    # Before the lock: the nested reset would refuse a stale checkout only after this run took it.
    box_scripts_current
    guard_restart "$sprite"
    hash=$(base_hash)
    existing=$(base_id "$sprite" "$hash" || true)
    [ -n "$existing" ] && [ -z "${FORCE:-}" ] || hold_box "$sprite"
    if [ -n "$existing" ] && [ -z "${FORCE:-}" ]; then
      echo "$sprite: base $existing is current ($hash); FORCE=1 rebuilds"
      exit 0
    fi
    start=$SECONDS
    # reset: the base starts from the seeded database, not from whatever the box last ran.
    "$0" reset "$sprite" develop
    # A stopped stack leaves the database files closed, so the checkpoint holds a clean data directory.
    "$0" stop "$sprite" >/dev/null
    # The checkpoint must not carry this lock: a restore would bring it back to whoever restores the base.
    box_lock "$sprite" release >/dev/null
    "$(sprite_bin)" checkpoint create -o "$org" -s "$sprite" --comment "$BASE_TAG $hash"
    box_lock "$sprite" put "$BOX_LOCK_KIND" >/dev/null
    echo "$sprite: base built in $((SECONDS - start))s ($hash)"
    ;;
  branch)
    sprite=$(sprite_name "${2:?usage: sprite-lane.sh branch <name> <branch>}")
    branch=${3:?usage: sprite-lane.sh branch <name> <branch>}
    box_scripts_current
    exists "$sprite" || die "no box named $sprite"
    guard_restart "$sprite"
    gate_box "$sprite" "$branch"
    hold_box "$sprite"
    hash=$(base_hash)
    id=$(base_id "$sprite" "$hash" || true)
    if [ -z "$id" ]; then
      id=$(base_id "$sprite" "" || true)
      [ -n "$id" ] || die "$sprite has no base checkpoint: run make box-base NAME=$2"
      echo "sprite-lane: the base is older than develop's lockfiles; the install below will catch up" >&2
    fi
    start=$SECONDS
    "$(sprite_bin)" restore -o "$org" -s "$sprite" "$id" >/dev/null
    for _ in $(seq 60); do
      "$(sprite_bin)" exec -o "$org" -s "$sprite" --no-port-forward -- true >/dev/null 2>&1 && break
      sleep 2
    done
    # The restore put back whatever lock the checkpoint holds (an older base may hold its builder's); this run holds it.
    box_lock "$sprite" put "$BOX_LOCK_KIND" >/dev/null
    echo "$sprite: restored $id in $((SECONDS - start))s"
    "$0" up "$sprite" "$branch" "${BOX_GATED_SHA:-}"
    echo "$sprite: $branch up in $((SECONDS - start))s from the base"
    ;;
  usecases)
    sprite=$(sprite_name "${2:?usage: sprite-lane.sh usecases <name> [branch] [uc] [layer] | --attach <id>}")
    attach=
    [ "${3:-}" != --attach ] || attach=${4:?usage: sprite-lane.sh usecases <name> --attach <id>}
    [ -z "$attach" ] || valid_id "$attach"
    branch=${3:-develop} uc=${4:-} layer=${5:-}
    [ -z "$attach" ] || { branch=develop uc='' layer=''; }
    case "$uc" in [0-9]*) uc="uc-$uc" ;; esac
    [ -n "$attach" ] || box_scripts_current
    exists "$sprite" || die "no box named $sprite"
    if [ -z "$attach" ]; then
      gate_box "$sprite" "$branch" count
      hold_box "$sprite"
      # A run that is still going owns ~/uc and the stack. A second one is refused before it moves either: the box lock
      # alone does not stop it, because a lock goes stale 45 minutes after the session that held it is gone.
      going=$(box_script "$sprite" running) || die "could not ask $sprite whether a run is going"
      [ -z "$going" ] || die "run $going is still running on $sprite; follow it with: make box-usecases NAME=$2 ATTACH=$going"
      box_load_ok "$sprite"
      # A separate worktree of the branch, ~/uc, beside the box's checkout: ~/ops-ai is never cleaned or force-checked-out.
      # It is made once and moved to the branch's tip on each run. Each use case starts its own stack on its own ports and
      # database, so the box's console is not rebuilt. The box must have been set up once (make box-up or box-branch).
      "$(sprite_bin)" exec -o "$org" -s "$sprite" --no-port-forward -- env "BRANCH=$branch" "LOCAL=${BOX_LOCAL_BRANCH:-}" "SHA=${BOX_GATED_SHA:-}" bash -c \
        'export PATH="$HOME/box/bin:/usr/lib/postgresql/18/bin:$PATH" UV_PYTHON=3.12 CI=true &&
         if [ -n "$LOCAL" ]; then ref=$(git -C ~/ops-ai rev-parse --verify "refs/heads/$BRANCH"); else git -C ~/ops-ai fetch -q origin "${SHA:-$BRANCH}" && ref=$(git -C ~/ops-ai rev-parse FETCH_HEAD); fi &&
         if [ -d ~/uc/.git ] || [ -f ~/uc/.git ]; then git -C ~/uc checkout -q --detach "$ref"; else git -C ~/ops-ai worktree add -q --detach ~/uc "$ref"; fi &&
         cd ~/uc && make -s install >/dev/null 2>&1 && echo "checked out $BRANCH@$(git rev-parse --short HEAD)"' \
        || die "could not check $branch out in $sprite"
      # ~/uc's branch can want another Chromium than the one ~/ops-ai's setup installed; the same step installs it here.
      sprite_exec "$sprite" bash -s browser uc <"$(dirname "$0")/box-stack.sh" \
        || die "the browser step failed in ~/uc on $sprite (above); no use case was started"
      standin_address "$sprite"
      resume_services "$sprite"
      # Use cases on client() run against the stack `make up` started in ~/ops-ai, not a stack of their own. A box that
      # was stopped or restarted comes back with it down, so it is started with box-setup.sh's own start (box-stack.sh).
      # That start also turns the box's disk syncs off and tolerates background loops that are hours late after a sleep.
      sprite_exec "$sprite" bash -s ensure <"$(dirname "$0")/box-stack.sh" \
        || die "the box's stack did not come up (log ~/box/up.log in $sprite)"
      # What an earlier run left under ~/uc: a use case cut at its limit ends only its make, and its node runner, uv and
      # service processes go on there and slow this run. No run is going (refused above), so whatever is there is left over.
      box_script "$sprite" stop-uc ||
        echo "sprite-lane: could not stop the leftovers under ~/uc on $sprite; the run starts anyway" >&2
      id=$(date +%Y%m%d-%H%M%S)
    else
      id=$attach
    fi
    out=".logs/usecases/box-$sprite-$id"
    mkdir -p "$out"
    # The runner keeps the model keys only when APPROVED_REAL_CALLS reaches it. Unset stays unset, because a page reads
    # any value, even 0, as a real run. Only such a run on a box given its own read-only token (make box-secrets-token)
    # goes through ~/box/secrets-run, since that puts the whole config in the run's env.
    # Each run starts from empty results: the box copies ~/uc/.logs/usecases into the run's folder when the script ends, so
    # every earlier run's files would come along (2591 files, 91 MB took 28 minutes on the box's disk), and a use case that
    # did not run this time would leave an older result to be mistaken for this run's. The folder is made again because
    # ci_usecases.py writes its result file into it.
    # CONVERTER reaches the run only when set. A use case that converts a deck or a Word page asks the worker at
    # 8780 + OPS_PORT_OFFSET, and a box has no docker for `make up CONVERTER=1`, so the run starts the worker as a process
    # (the container image runs the same server.py) and stops it with a trap, whatever the run ends with. LibreOffice is
    # installed here and not in box-setup.sh, because that file's apt list is hashed into the base checkpoint key and
    # touching it rebuilds the base of every box. No LibreOffice after the install, or a worker that does not answer
    # /health in 90 seconds (server.py answers it without soffice, so the install is checked on its own), ends the run red.
    script='cd ~/uc && export PATH="$HOME/box/bin:/usr/lib/postgresql/18/bin:$PATH" UV_PYTHON=3.12 OPS_STACK_TREE="$HOME/ops-ai" && rm -rf .logs/usecases && mkdir -p .logs/usecases
       secrets=(); [ -n "${APPROVED_REAL_CALLS:-}" ] && [ -x ~/box/secrets-run ] && [ -f ~/box/secrets-token ] && secrets=(~/box/secrets-run)
       export OPS_PG_PORT=5432 OPS_INFRA=external OPS_BOX=1
       if [ -n "${CONVERTER:-}" ]; then
         # The package lists date from when the base was saved; once the mirrors drop those versions the install fails.
         command -v soffice >/dev/null || { sudo DEBIAN_FRONTEND=noninteractive apt-get update -qq >/dev/null; sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq libreoffice-writer libreoffice-impress >/dev/null; }
         command -v soffice >/dev/null || { echo "soffice is missing and apt did not install libreoffice; see the apt output in the run log"; exit 1; }
         port=$((8780 + ${OPS_PORT_OFFSET:-0})); up=
         OPS_CONVERTER_HOST=127.0.0.1 OPS_CONVERTER_PORT=$port python3 deploy/images/converter/server.py >~/box/converter.log 2>&1 &
         worker=$!; trap "kill $worker 2>/dev/null; wait $worker 2>/dev/null" EXIT
         for _ in $(seq 90); do
           curl -fs -o /dev/null "http://127.0.0.1:$port/health" && { up=1; break; }
           kill -0 $worker 2>/dev/null || break
           sleep 1
         done
         [ -n "$up" ] || { echo "converter did not answer on :$port; log: $HOME/box/converter.log"; exit 1; }
       fi
       case "$UC" in
         *[\ :]*) "${secrets[@]}" python3 scripts/ci_usecases.py run --no-gate --out .logs/usecases/qa-batch.json $UC ;;
         *) "${secrets[@]}" make usecase-test ${UC:+UC=$UC} ${LAYER:+LAYER=$LAYER} ;;
       esac'
    rc=0
    box_detached "$sprite" "$id" "$out" "$attach" "make box-usecases NAME=$2 ATTACH=" "$script" "UC=$uc" "LAYER=$layer" \
      BOX_RUN_KEEP=uc/.logs/usecases ${APPROVED_REAL_CALLS:+"APPROVED_REAL_CALLS=$APPROVED_REAL_CALLS"} \
      ${CONVERTER:+"CONVERTER=$CONVERTER"} || rc=$?
    # This run's own results: the box copied ~/uc/.logs/usecases into the run's folder (BOX_RUN_KEEP) when the script ended,
    # and the folder came back with it. ~/uc/.logs/usecases itself holds whichever run ended last, so an earlier run's id
    # would bring back another run's results. Not when the polls gave up: the box did not answer them, the run is not over.
    if [ "$rc" -ne 75 ] && [ -d "$out/$id/kept" ]; then
      rm -rf "$out/.logs/usecases"
      mkdir -p "$out/.logs" && mv "$out/$id/kept" "$out/.logs/usecases"
    fi
    echo "logs: $out"
    exit "$rc"
    ;;
  run)
    name=${2:?usage: sprite-lane.sh run <name> [--attach <id>] -- <command>}
    sprite=$(sprite_name "$name")
    shift 2
    attach=
    if [ "${1:-}" = --attach ]; then
      attach=${2:?usage: sprite-lane.sh run <name> --attach <id>}
      valid_id "$attach"
    else
      [ "${1:-}" = -- ] && [ "$#" -gt 1 ] || die "usage: sprite-lane.sh run <name> [--attach <id>] -- <command>"
      shift
    fi
    exists "$sprite" || die "no box named $sprite"
    if [ -z "$attach" ]; then
      hold_box "$sprite"
      # The box refuses a second run on its own (qa-batch-box.sh run); asking first names this command's way back to the
      # first one, which the box's answer cannot.
      going=$(box_script "$sprite" running) || die "could not ask $sprite whether a run is going"
      [ -z "$going" ] || die "run $going is still running on $sprite; follow it with: sprite-lane.sh run $name --attach $going"
      id=$(date +%Y%m%d-%H%M%S)
    else
      id=$attach
    fi
    out=".logs/box-runs/$sprite-$id"
    mkdir -p "$out"
    rc=0
    box_detached "$sprite" "$id" "$out" "$attach" "sprite-lane.sh run $name --attach " "$*" || rc=$?
    echo "logs: $out"
    exit "$rc"
    ;;
  qa-batch-up | qa-batch-down | qa-batch-busy | qa-batch-stop-uc)
    verb=${1#qa-batch-}
    sprite=$(sprite_name "${2:?usage: sprite-lane.sh $1 <name> [args]}")
    exists "$sprite" || die "no box named $sprite"
    shift 2
    "$(sprite_bin)" exec -o "$org" -s "$sprite" --no-port-forward -- bash -s -- "$verb" "$@" <"$(dirname "$0")/qa-batch-box.sh"
    ;;
  walk)
    sprite=$(sprite_name "${2:?usage: sprite-lane.sh walk <name> <routes> [as] [widths]}")
    routes=${3:?usage: sprite-lane.sh walk <name> <routes> [as] [widths]} as=${4:-admin,member} widths=${5:-1440,390}
    exists "$sprite" || die "no box named $sprite"
    guard_restart "$sprite"
    hold_box "$sprite"
    box_load_ok "$sprite"
    resume_services "$sprite"
    # The install flags this walk asked for (make box-walk FLAGS= RISK_SOURCE=); the box restarts its stack only when
    # they changed, so an empty pair clears what an earlier walk turned on.
    "$(sprite_bin)" exec -o "$org" -s "$sprite" --no-port-forward -- \
      env "OPS_FLAGS=${OPS_FLAGS:-}" "OPS_RISK_SOURCE=${OPS_RISK_SOURCE:-}" bash -s flags \
      <"$(dirname "$0")/box-stack.sh" || die "could not set the install flags in $sprite"
    # The walk runs inside the box against the box's own console on localhost, where dev sign-in works; through the
    # public address the console shows the demo picker, and the Mac may not run a console. The console's API calls
    # go to the public address behind the box gate, so the browser carries the gate's cookie for it.
    out=".logs/agents/box-walk-$sprite-$(date +%Y%m%d-%H%M%S)"
    mkdir -p "$out"
    rc=0
    # The walker is this checkout's, not the box's: the box's ~/ops-ai is on develop and may lack the cookie support.
    # It lands in the ignored .logs folder so the box's checkout stays clean; packages resolve from ~/ops-ai.
    tar -cz -C "$(dirname "$0")/agents" ui_walk.mjs project_profile.mjs |
      "$(sprite_bin)" exec -o "$org" -s "$sprite" --no-port-forward -- bash -c \
        'rm -rf ~/ops-ai/.logs/agents/walk-bin && mkdir -p ~/ops-ai/.logs/agents/walk-bin && tar -xz -C ~/ops-ai/.logs/agents/walk-bin' ||
      die "could not copy the walker into $sprite"
    "$(sprite_bin)" exec -o "$org" -s "$sprite" --no-port-forward -- env "ROUTES=$routes" "AS=$as" "WIDTHS=$widths" bash -c \
      'cd ~/ops-ai && export PATH="$HOME/box/bin:$PATH" && rm -rf .logs/agents/box-walk &&
       origin=$(sed -n "s/^OPS_PUBLIC_ORIGIN=//p" .env | tail -1) &&
       OPS_WALK_API_FROM="$origin" OPS_WALK_API_TO=http://127.0.0.1:8082 node .logs/agents/walk-bin/ui_walk.mjs \
         --routes $ROUTES --as "$AS" --widths "$WIDTHS" --origin http://localhost:3016 --out .logs/agents/box-walk' \
      2>&1 | tee "$out/run.log" || rc=$?
    "$(sprite_bin)" exec -o "$org" -s "$sprite" --no-port-forward -- bash -c \
      'cd ~/ops-ai && tar -cz .logs/agents/box-walk 2>/dev/null' | tar -xz -C "$out" --strip-components 3 2>/dev/null || true
    echo "evidence: $out"
    exit "$rc"
    ;;
  sync)
    sprite=$(sprite_name "${2:?usage: sprite-lane.sh sync <name>}")
    exists "$sprite" || die "no box named $sprite"
    lane_tree
    head=$(git rev-parse HEAD)
    branch=$(git rev-parse --abbrev-ref HEAD)
    hold_box "$sprite"
    going=$(box_script "$sprite" running) || die "could not ask $sprite whether a run is going"
    [ -z "$going" ] || die "run $going is still running on $sprite; a sync under it would change what it tests"
    # 0. A commit made on the box and never brought here would lose its branch when the box is put on this tree's commit
    #    below: the commits of the box's HEAD that no remote has and this tree lacks are named, and nothing is moved.
    stray=$(sprite_exec "$sprite" bash -c 'git -C "$HOME/ops-ai" log --format="%H %h %s" HEAD --not --remotes' </dev/null) \
      || die "could not read the commits on $sprite"
    lost=
    while read -r full short subject; do
      [ -n "$full" ] || continue
      git cat-file -e "$full^{commit}" 2>/dev/null || lost="$lost  $short $subject"$'\n'
    done <<<"$stray"
    [ -z "$lost" ] || die "$sprite holds commits that this tree lacks and no remote has; a sync would orphan them:"$'\n'"${lost}bring them here first (git fetch from the box's bundle) or drop them on the box"
    # 1. The files: every one git sees here that exists, as a tarball; the box drops the ones this tree no longer has.
    manifest=$(mktemp) tgz=$(mktemp)
    git ls-files -z -co --exclude-standard | while IFS= read -r -d '' f; do
      if [ -e "$f" ] || [ -L "$f" ]; then printf '%s\0' "$f"; fi
    done >"$manifest"
    COPYFILE_DISABLE=1 tar -cz --no-xattrs --null -T "$manifest" -f "$tgz" || die "could not pack the files of $PWD"
    sprite_exec "$sprite" bash -c "$BOX_SYNC_SH" <"$tgz" || die "could not send the files to $sprite"
    rm -f "$manifest" "$tgz"
    # 2. The commit: the box must hold this tree's HEAD to build a commit on it. A commit pushed to origin comes with a
    #    fetch there; one that exists only here is sent as a bundle of what origin's develop lacks.
    has_head() { [ "$(sprite_exec "$sprite" bash -c 'git -C "$HOME/ops-ai" cat-file -e "$1^{commit}" 2>/dev/null && echo yes || echo no' _ "$head" </dev/null)" = yes ]; }
    if ! has_head; then
      sprite_exec "$sprite" bash -c 'git -C "$HOME/ops-ai" fetch -q origin' </dev/null >/dev/null 2>&1 || true
      if ! has_head; then
        base=$(git merge-base HEAD origin/develop 2>/dev/null || true)
        [ "$base" != "$head" ] || die "$sprite lacks $head, which is origin/develop's, and its fetch of origin failed; try again"
        bundle=$(mktemp)
        if [ -n "$base" ]; then git bundle create -q "$bundle" HEAD "^$base"; else git bundle create -q "$bundle" HEAD; fi || die "could not bundle $head"
        sprite_exec "$sprite" bash -c 'cat >"$HOME/box/sync.bundle" && git -C "$HOME/ops-ai" fetch -q "$HOME/box/sync.bundle" HEAD' <"$bundle" \
          || die "$sprite could not take the commit $head"
        rm -f "$bundle"
        has_head || die "$sprite still lacks $head after the bundle"
      fi
    fi
    sprite_exec "$sprite" bash -c "$BOX_ALIGN_SH" _ "$head" "$branch" </dev/null || die "could not put $sprite on $branch@$head"
    # 3. Both sides say what they hold.
    mac_hash=$(tree_hash)
    box_hash=$(box_tree_hash "$sprite") || die "could not read $sprite's tree"
    echo "sync: mac tree $mac_hash"
    echo "sync: box tree $box_hash"
    [ "$mac_hash" = "$box_hash" ] || die "the files on $sprite differ from this tree after the sync"
    echo "sync: $sprite holds $branch@${head:0:9} and this tree's files"
    ;;
  dev)
    sprite=$(sprite_name "${2:?usage: sprite-lane.sh dev <name>}")
    exists "$sprite" || die "no box named $sprite"
    port=$(box_port "$sprite")
    box_scripts_current
    guard_restart "$sprite"
    hold_box "$sprite"
    box_load_ok "$sprite"
    if on_real_box "$sprite"; then standin_address "$sprite"; fi
    resume_services "$sprite"
    sprite_exec "$sprite" env "BOX_LOCAL_PORT=$port" bash -s dev <"$(dirname "$0")/box-stack.sh" \
      || die "the box's console did not come up in dev mode (above)"
    echo "dev: $sprite serves its console in dev mode at port $port; make box-open NAME=$2 forwards it to http://localhost:$port"
    ;;
  prod)
    sprite=$(sprite_name "${2:?usage: sprite-lane.sh prod <name>}")
    exists "$sprite" || die "no box named $sprite"
    box_scripts_current
    guard_restart "$sprite"
    hold_box "$sprite"
    sprite_exec "$sprite" bash -s prod <"$(dirname "$0")/box-stack.sh" || die "the box's console did not come back in production mode (above)"
    echo "prod: $sprite serves its production console again; the local address is closed on the box"
    ;;
  open)
    sprite=$(sprite_name "${2:?usage: sprite-lane.sh open <name>}")
    port=$(box_port "$sprite")
    holder=$(port_holder "$port")
    [ -z "$holder" ] || die "port $port on this Mac is held by $holder; stop it, or open the box on another port with BOX_OPEN_PORT="
    exists "$sprite" || die "no box named $sprite"
    log=$(mktemp)
    nohup "$(sprite_bin)" proxy -o "$org" -s "$sprite" "$port:$port" >"$log" 2>&1 </dev/null &
    proxy=$!
    # The forward keeps the box awake, so it closes after BOX_OPEN_IDLE seconds (30 minutes) with no connection to the port:
    # a browser tab with the page open holds one, so a tab left open keeps it open.
    nohup bash -c '
      proxy=$1 port=$2 idle=$3 quiet=0
      while kill -0 "$proxy" 2>/dev/null; do
        if lsof -nP -iTCP:"$port" -sTCP:ESTABLISHED >/dev/null 2>&1; then quiet=0; else quiet=$((quiet + 10)); fi
        if [ "$quiet" -ge "$idle" ]; then kill "$proxy" 2>/dev/null; exit 0; fi
        sleep 10
      done' _ "$proxy" "$port" "${BOX_OPEN_IDLE:-1800}" >/dev/null 2>&1 </dev/null &
    for _ in $(seq 40); do
      [ -z "$(port_holder "$port")" ] || break
      kill -0 "$proxy" 2>/dev/null || { cat "$log" >&2; die "the forward to $sprite ended at once (above)"; }
      sleep 0.5
    done
    [ -n "$(port_holder "$port")" ] || die "the forward to $sprite did not open port $port"
    echo "open: http://localhost:$port is $sprite's local address; it closes after $(( ${BOX_OPEN_IDLE:-1800} / 60 )) idle minutes (stop it now: kill $proxy)"
    code=$(curl -s -o /dev/null -m 20 -w '%{http_code}' "http://localhost:$port/login" || true)
    [ "$code" = 200 ] || echo "open: the page answered $code; make box-dev NAME=$2 serves the console at this address" >&2
    ;;
  copy-evidence)
    sprite=$(sprite_name "${2:?usage: sprite-lane.sh copy-evidence <name> <folder>}")
    copy_evidence "$sprite" "${3:?usage: sprite-lane.sh copy-evidence <name> <folder>}"
    ;;
  uc)
    sprite=$(sprite_name "${2:?usage: sprite-lane.sh uc <name> <use cases>}")
    uc=${3:?usage: sprite-lane.sh uc <name> <use cases>}
    case "$uc" in [0-9]*) uc="uc-$uc" ;; esac
    exists "$sprite" || die "no box named $sprite"
    lane_tree
    hold_box "$sprite"
    going=$(box_script "$sprite" running) || die "could not ask $sprite whether a run is going"
    [ -z "$going" ] || die "run $going is still running on $sprite; follow it with: sprite-lane.sh run $2 --attach $going"
    box_load_ok "$sprite"
    # The walk line this run writes is for this tree's commit, so the box must hold this commit and these files: checked
    # before anything starts, after clearing the last run's results (a stand-in box does not ignore them).
    sprite_exec "$sprite" bash -c 'cd "$HOME/ops-ai" && rm -rf test-results packages/usecase-bdd/test-results' </dev/null \
      || die "could not clear $sprite's old results"
    mac_hash=$(tree_hash)
    box_head=$(sprite_exec "$sprite" bash -c 'git -C "$HOME/ops-ai" rev-parse HEAD' </dev/null) || die "could not read $sprite's commit"
    box_hash=$(box_tree_hash "$sprite") || die "could not read $sprite's tree"
    if [ "$box_head" != "$(git rev-parse HEAD)" ] || [ "$box_hash" != "$mac_hash" ]; then
      die "$sprite does not hold this tree and its commit (box ${box_head:0:9} $box_hash, here $(git rev-parse --short HEAD) $mac_hash); run make box-sync NAME=$2 first. No run was started and no walk is logged"
    fi
    resume_services "$sprite"
    sprite_exec "$sprite" bash -s ensure <"$(dirname "$0")/box-stack.sh" || die "the box's stack did not come up (log ~/box/up.log in $sprite)"
    # The pid keeps two runs started in one second (a fast machine, a retry) from sharing one run folder on the box.
    id=$(date +%Y%m%d-%H%M%S)-$$
    # The run's own folder (its log and status) is scratch; what stays is the evidence under .logs/uc.
    scratch=$(mktemp -d)
    ev=".logs/uc/$sprite-$id"
    # The video, trace and screenshots of each story land in test-results (packages/usecase-bdd for the runner, the checkout's
    # root for the report); each run starts from none, so what comes back is this run's.
    script='cd ~/ops-ai && export PATH="$HOME/box/bin:/usr/lib/postgresql/18/bin:$PATH" UV_PYTHON=3.12 OPS_INFRA=external OPS_BOX=1 &&
      rm -rf test-results packages/usecase-bdd/test-results && mkdir -p test-results &&
      make uc UC="$UC" TARGET=local LAYER=ui OUT=test-results/report.json'
    rc=0
    box_detached "$sprite" "$id" "$scratch" "" "sprite-lane.sh run $2 --attach " "$script" "UC=$uc" || rc=$?
    if [ "$rc" -ne 75 ]; then
      mkdir -p "$ev"
      copied=0
      copy_evidence "$sprite" "$ev" || copied=1
      videos=$(find "$ev" -name '*.webm' | wc -l | tr -d ' ')
      traces=$(find "$ev" -name 'trace.zip' | wc -l | tr -d ' ')
      echo "evidence: $ev ($videos video(s), $traces trace(s)); the run's log: $scratch/run.log"
      if [ "$rc" -eq 0 ] && { [ "$videos" -eq 0 ] || [ "$traces" -eq 0 ]; }; then
        echo "sprite-lane: the run passed but left no video or no trace; not counting it" >&2
        rc=1
      fi
      if [ "$rc" -eq 0 ] && [ "$copied" -ne 0 ]; then
        echo "sprite-lane: the run passed but its evidence did not all come back (the files named above); not counting it" >&2
        rc=1
      fi
    fi
    if [ "$rc" -eq 0 ]; then
      sha=$(git rev-parse HEAD)
      if [ -z "$(git status --porcelain)" ]; then
        python3 "$(dirname "$0")/walk_log.py" log --sha "$sha" --result pass --journey "box-uc:$uc" --tree "$PWD" ||
          echo "sprite-lane: the walk line was not written" >&2
      else
        # A walk of files that are not committed yet counts for the commit that holds exactly them (box-commit writes it).
        printf '%s %s\n' "$mac_hash" "box-uc:$uc" >"$(git rev-parse --absolute-git-dir)/box-uc-pass"
        echo "uc: passed on the synced files; make box-commit logs the walk for the commit that holds them"
      fi
    fi
    exit "$rc"
    ;;
  commit)
    sprite=$(sprite_name "${2:?usage: sprite-lane.sh commit <name> <message>}")
    msg=${3:?usage: sprite-lane.sh commit <name> <message>}
    exists "$sprite" || die "no box named $sprite"
    lane_tree
    hold_box "$sprite"
    going=$(box_script "$sprite" running) || die "could not ask $sprite whether a run is going"
    [ -z "$going" ] || die "run $going is still running on $sprite; commit once it ends"
    # The box commits what it holds, so it must hold exactly this tree.
    mac_hash=$(tree_hash)
    box_hash=$(box_tree_hash "$sprite") || die "could not read $sprite's tree"
    [ "$mac_hash" = "$box_hash" ] || die "the files on $sprite differ from this tree; run make box-sync NAME=$2 first"
    head=$(git rev-parse HEAD)
    sprite_exec "$sprite" env "MSG=$msg" "BODY=${BODY:-}" "CHANGELOG=${CHANGELOG:-}" bash -c "$BOX_COMMIT_SH" _ "$head" </dev/null \
      || die "the commit failed on $sprite (above); this tree is unchanged"
    bundle=$(mktemp)
    sprite_exec "$sprite" bash -c 'cat "$HOME/box/commit.bundle"' </dev/null >"$bundle" || die "could not bring the commit back from $sprite"
    git fetch -q "$bundle" HEAD || die "the commit from $sprite could not be read here (its bundle is kept: $bundle)"
    commit=$(git rev-parse FETCH_HEAD)
    rm -f "$bundle"
    # The tree must not have moved during the commit: the reset below makes this tree that commit, files and all, which is
    # also how the box's own fixes (a formatted file) reach it.
    [ "$(tree_hash)" = "$mac_hash" ] || die "this tree changed while $sprite committed; the commit is ${commit:0:9} (git reset --hard $commit takes it)"
    git reset -q --hard "$commit"
    echo "commit: ${commit:0:9} made on $sprite; this tree is at it with nothing left over"
    pass="$(git rev-parse --absolute-git-dir)/box-uc-pass"
    if [ -f "$pass" ] && [ "$(cut -d' ' -f1 "$pass")" = "$(tree_hash)" ]; then
      python3 "$(dirname "$0")/walk_log.py" log --sha "$commit" --result pass --journey "$(cut -d' ' -f2- "$pass")" --tree "$PWD" ||
        echo "sprite-lane: the walk line was not written" >&2
      rm -f "$pass"
    fi
    ;;
  lock | unlock)
    sprite=$(sprite_name "${2:?usage: sprite-lane.sh lock|unlock <name>, with OWNER set}")
    exists "$sprite" || die "no box named $sprite"
    default_owner "$sprite"
    if [ "$1" = lock ]; then box_lock "$sprite" take hold; else box_lock "$sprite" release; fi
    ;;
  lock-status)
    # With no name, every box (ops-ai-*) is listed with its lock, age and STALE mark.
    if [ -z "${2:-}" ]; then
      for b in $("$(sprite_bin)" list -o "$org" --prefix ops-ai- 2>/dev/null | awk '{print $1}'); do
        printf '%s: ' "$b"
        box_lock "$b" show
      done
      exit 0
    fi
    sprite=$(sprite_name "$2")
    box_lock "$sprite" show
    ;;
  setup-key)
    # What base_hash takes from a box-setup.sh (the file given): a change here makes box-base rebuild.
    setup_lines <"${2:?usage: sprite-lane.sh setup-key <box-setup.sh>}" | shasum | cut -c1-12
    ;;
  url)
    sprite=$(sprite_name "${2:?usage: sprite-lane.sh url <name>}")
    "$(sprite_bin)" config update -o "$org" -s "$sprite" --url-auth public >/dev/null
    key=$(box_key "$sprite")
    echo "$(box_url "$sprite")/__box?key=$key"
    ;;
  check)
    sprite=$(sprite_name "${2:?usage: sprite-lane.sh check <name>}")
    BOX_KEY=$(box_key "$sprite") node "$(dirname "$0")/box-check.mjs" "$(box_url "$sprite")" || fail=1
    # The console's memory, so a leak in the served build shows next to the pass or fail.
    "$(sprite_bin)" exec -o "$org" -s "$sprite" --no-port-forward -- bash -c \
      'ps -eo rss,args | awk "/next-server|next start/ && !/awk/ {s+=\$1} END {printf \"console memory: %d MB\\n\", s/1024}"' 2>/dev/null || true
    exit "${fail:-0}"
    ;;
  status)
    sprite=$(sprite_name "${2:?usage: sprite-lane.sh status <name>}")
    exists "$sprite" || die "no box named $sprite"
    state=$(box_state "$sprite")
    echo "$sprite: $state"
    # A box that is asleep is not woken to be asked.
    if [ "$state" = running ] || [ "$state" = warm ]; then
      "$(sprite_bin)" exec -o "$org" -s "$sprite" --no-port-forward -- bash -c \
        'cd ~/ops-ai 2>/dev/null && echo "branch: $(git rev-parse --abbrev-ref HEAD)@$(git rev-parse --short HEAD)" && OPS_INFRA=external make -s health 2>&1 | tail -16'
    fi
    ;;
  sleep | stop)
    verb=$1
    sprite=$(sprite_name "${2:?usage: sprite-lane.sh $verb <name>}")
    exists "$sprite" || die "no box named $sprite"
    guard_restart "$sprite"
    hold_box "$sprite"
    # stop also stops the app and the box's services. sleep leaves them running: a box with nothing connected is
    # suspended by Fly with its processes intact (same pids, connections still open), so the next wake is instant.
    if [ "$verb" = stop ]; then
      "$(sprite_bin)" exec -o "$org" -s "$sprite" --no-port-forward -- bash -c \
        'cd ~/ops-ai 2>/dev/null && OPS_INFRA=external make -s down KEEP_DB=1 >/dev/null 2>&1; for s in $(sprite-env services list 2>/dev/null | grep -o "\"name\": *\"[^\"]*\"" | cut -d\" -f4); do sprite-env services stop "$s" >/dev/null 2>&1; done; true'
    fi
    # Given back before the wait: the renewal's sessions would keep the box from going cold.
    release_box "$sprite"
    # The exec above has ended, so no session is open. Fly suspends the box a few minutes later.
    start=$SECONDS
    while [ $((SECONDS - start)) -lt "${BOX_SLEEP_WAIT:-420}" ]; do
      state=$(box_state "$sprite")
      if [ "$state" = cold ]; then
        echo "$sprite: $state after $((SECONDS - start))s"
        exit 0
      fi
      sleep "${BOX_SLEEP_POLL:-5}"
    done
    die "$sprite is still $state after ${BOX_SLEEP_WAIT:-420}s"
    ;;
  *)
    sed -n '2,30p' "$0" >&2
    exit 2
    ;;
esac
