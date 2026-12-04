#!/usr/bin/env bash
# One sprite, one checkout. The laptop keeps its own checkout and its ports.
# This never runs `sprite use`, and exec never forwards a local port.
#
#   scripts/sprite-lane.sh add <name>
#   scripts/sprite-lane.sh exec <name> -- <command>
#
# A warm cloud box is the same sprite with the stack set up inside it (scripts/box-setup.sh). A name that starts with
# ops-ai- is used as given (ops-ai-box-1); any other name becomes ops-ai-lane-<name>.
#   scripts/sprite-lane.sh up <name> [branch]   create or wake the box and set the stack up in it
#   scripts/sprite-lane.sh url <name>           print the one-time link that opens the box in a browser
#   scripts/sprite-lane.sh check <name>         headless through the public address: gate, link, sign-in, chat, API
#   scripts/sprite-lane.sh status <name>        awake or asleep, the branch, the stack's health
#   scripts/sprite-lane.sh sleep <name>         close sessions, leave the stack running, wait for the box to go cold
#   scripts/sprite-lane.sh stop <name>          stop the stack and the side services too, then wait for cold
#   scripts/sprite-lane.sh reset <name> [branch]  fresh main (or the branch) and the seeded database
#   scripts/sprite-lane.sh base <name>          build develop on the box once and save it as the box's base checkpoint
#   scripts/sprite-lane.sh branch <name> <branch>  restore the base checkpoint, then bring the branch up on it
#   scripts/sprite-lane.sh usecases <name> [branch] [uc] [layer]  run the use cases on the branch, logs to .logs/usecases/
#   scripts/sprite-lane.sh lock|unlock <name>   take or give back the box for OWNER (up, reset, base, branch and
#                                               usecases take it for their own run; a lock over 45 minutes old is stale)
# Checkpoints are copy-on-write and belong to one sprite (`sprite checkpoint` has no clone across sprites), so each box
# in the pool (ops-ai-box-1, ops-ai-try) keeps its own base. No box is created for a branch: the pool is reused.
set -euo pipefail

org=${SPRITE_ORG:-chanl}
die() { echo "sprite-lane: $*" >&2; exit 1; }
sprite_bin() { printf '%s\n' "${SPRITE_BIN:-sprite}"; }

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
# The lines of box-setup.sh (on stdin) that decide what the base holds: pinned versions, the apt package list, Chromium.
setup_lines() { grep -E '_VERSION=|apt-get install|for p in .*dpkg|playwright install'; }
# The base holds what does not depend on the branch; it is stale when develop's lockfiles or the pinned side programs change.
base_hash() {
  local repo; repo=$(cd "$(dirname "$0")/.." && pwd)
  git -C "$repo" fetch -q origin develop
  { git -C "$repo" rev-parse origin/develop:pnpm-lock.yaml origin/develop:uv.lock
    git -C "$repo" show origin/develop:scripts/box-setup.sh | setup_lines; } | shasum | cut -c1-12
}
# Puts the stand-ins' private address on the box (scripts/box-standin-address.sh); a checkpoint restore can drop it.
standin_address() {
  "$(sprite_bin)" exec -o "$org" -s "$1" --no-port-forward -- env BOX_STEP=standin-address bash -s \
    <"$(dirname "$0")/box-standin-address.sh" || die "could not set the stand-in address in $1"
}
# The newest checkpoint of the box tagged as a base for this hash (any hash when none is given).
base_id() {
  "$(sprite_bin)" checkpoint list -o "$org" -s "$1" 2>/dev/null | awk -v t="$BASE_TAG $2" 'index($0, t) {print $1; exit}'
}

# One owner drives a box at a time (scripts/box-lock.sh runs inside it, on the box's clock). The verbs that move the
# box's checkout or stack take the lock under OWNER first and give it back when they end, unless the owner already
# held it (make box-lock), in which case it stays theirs.
box_lock() {
  "$(sprite_bin)" exec -o "$org" -s "$1" --no-port-forward -- env "VERB=$2" "OWNER=${OWNER:-}" bash -s \
    <"$(dirname "$0")/box-lock.sh"
}
hold_box() {
  local out
  [ -n "${OWNER:-}" ] || die "name who drives the box, e.g. OWNER=builder-roles (make box-lock takes it for longer)"
  out=$(box_lock "$1" take) || exit 1
  echo "$out"
  case "$out" in *refreshed*) ;; *) trap 'box_lock "'"$1"'" release >/dev/null || true' EXIT ;; esac
}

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
    branch=${3:-main}
    exists "$sprite" || "$(sprite_bin)" create --skip-console -o "$org" "$sprite"
    hold_box "$sprite"
    origin=$(box_url "$sprite")
    # The address is public; the box's own gate (scripts/box-setup.sh) admits only browsers that opened the link from
    # `make box-url`. Fly's org-only setting would strip the app's Authorization header on every call.
    # The sprites API sometimes times out on this call; it is safe to repeat.
    ok=
    for _ in 1 2 3; do "$(sprite_bin)" config update -o "$org" -s "$sprite" --url-auth public >/dev/null && { ok=1; break; }; sleep 5; done
    [ -n "$ok" ] || die "could not set $sprite's address to public after 3 tries"
    reset_flag=; [ "$verb" = reset ] && reset_flag=1
    "$(sprite_bin)" exec -o "$org" -s "$sprite" --no-port-forward -- \
      env "BRANCH=$branch" "OPS_PUBLIC_ORIGIN=$origin" "BOX_RESET=$reset_flag" bash -s <"$(dirname "$0")/box-setup.sh"
    standin_address "$sprite"
    ;;
  base)
    sprite=$(sprite_name "${2:?usage: sprite-lane.sh base <name>}")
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
    "$(sprite_bin)" checkpoint create -o "$org" -s "$sprite" --comment "$BASE_TAG $hash"
    echo "$sprite: base built in $((SECONDS - start))s ($hash)"
    ;;
  branch)
    sprite=$(sprite_name "${2:?usage: sprite-lane.sh branch <name> <branch>}")
    branch=${3:?usage: sprite-lane.sh branch <name> <branch>}
    exists "$sprite" || die "no box named $sprite"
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
    echo "$sprite: restored $id in $((SECONDS - start))s"
    "$0" up "$sprite" "$branch"
    echo "$sprite: $branch up in $((SECONDS - start))s from the base"
    ;;
  usecases)
    sprite=$(sprite_name "${2:?usage: sprite-lane.sh usecases <name> [branch] [uc] [layer]}")
    branch=${3:-develop} uc=${4:-} layer=${5:-}
    case "$uc" in [0-9]*) uc="uc-$uc" ;; esac
    exists "$sprite" || die "no box named $sprite"
    hold_box "$sprite"
    # A separate worktree of the branch, ~/uc, beside the box's checkout: ~/ops-ai is never cleaned or force-checked-out.
    # It is made once and moved to the branch's tip on each run. Each use case starts its own stack on its own ports and
    # database, so the box's console is not rebuilt. The box must have been set up once (make box-up or box-branch).
    "$(sprite_bin)" exec -o "$org" -s "$sprite" --no-port-forward -- env "BRANCH=$branch" bash -c \
      'export PATH="$HOME/box/bin:/usr/lib/postgresql/18/bin:$PATH" UV_PYTHON=3.12 CI=true &&
       git -C ~/ops-ai fetch -q origin "$BRANCH" &&
       if [ -d ~/uc/.git ] || [ -f ~/uc/.git ]; then git -C ~/uc checkout -q --detach "$(git -C ~/ops-ai rev-parse FETCH_HEAD)"; else git -C ~/ops-ai worktree add -q --detach ~/uc FETCH_HEAD; fi &&
       cd ~/uc && make -s install >/dev/null 2>&1 && echo "checked out $BRANCH@$(git rev-parse --short HEAD)"' \
      || die "could not check $branch out in $sprite"
    standin_address "$sprite"
    out=".logs/usecases/box-$sprite-$(date +%Y%m%d-%H%M%S)"
    mkdir -p "$out"
    rc=0
    "$(sprite_bin)" exec -o "$org" -s "$sprite" --no-port-forward -- env "UC=$uc" "LAYER=$layer" bash -c \
      'cd ~/uc && export PATH="$HOME/box/bin:/usr/lib/postgresql/18/bin:$PATH" UV_PYTHON=3.12 && rm .logs/usecases/*.log 2>/dev/null; OPS_PG_PORT=5432 OPS_INFRA=external make usecase-test ${UC:+UC=$UC} ${LAYER:+LAYER=$LAYER}' 2>&1 | tee "$out/run.log" || rc=$?
    "$(sprite_bin)" exec -o "$org" -s "$sprite" --no-port-forward -- bash -c \
      'cd ~/uc && tar -cz .logs/usecases 2>/dev/null' | tar -xz -C "$out" 2>/dev/null || true
    echo "logs: $out"
    exit "$rc"
    ;;
  lock | unlock)
    sprite=$(sprite_name "${2:?usage: sprite-lane.sh lock|unlock <name>, with OWNER set}")
    exists "$sprite" || die "no box named $sprite"
    verb=take; [ "$1" = unlock ] && verb=release
    box_lock "$sprite" "$verb"
    ;;
  lock-status)
    sprite=$(sprite_name "${2:?usage: sprite-lane.sh lock-status <name>}")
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
    # stop also stops the app and the box's services. sleep leaves them running: a box with nothing connected is
    # suspended by Fly with its processes intact (same pids, connections still open), so the next wake is instant.
    if [ "$verb" = stop ]; then
      "$(sprite_bin)" exec -o "$org" -s "$sprite" --no-port-forward -- bash -c \
        'cd ~/ops-ai 2>/dev/null && OPS_INFRA=external make -s down KEEP_DB=1 >/dev/null 2>&1; for s in $(sprite-env services list 2>/dev/null | grep -o "\"name\": *\"[^\"]*\"" | cut -d\" -f4); do sprite-env services stop "$s" >/dev/null 2>&1; done; true'
    fi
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
    sed -n '2,24p' "$0" >&2
    exit 2
    ;;
esac
