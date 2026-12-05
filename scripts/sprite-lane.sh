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
#       BOX_LOCAL_BRANCH=1 takes the branch from the box's own clone, not from origin (the qa batch's evidence branches);
#       a uc holding a space or a colon is a list of id[:layer] run with ci_usecases.py, result in .logs/usecases/qa-batch.json
#   scripts/sprite-lane.sh qa-batch-up|qa-batch-down|qa-batch-busy <name> [args]  the box half of `make qa-batch` (qa-batch-box.sh)
#   scripts/sprite-lane.sh walk <name> <routes> [as] [widths]  walk console routes in the box, evidence to .logs/agents/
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
# Puts the stand-ins' private address and the side services' host names on the box (scripts/box-standin-address.sh);
# a checkpoint restore can drop the address and a restart drops the names.
standin_address() {
  "$(sprite_bin)" exec -o "$org" -s "$1" --no-port-forward -- env BOX_STEP=standin-address bash -s \
    <"$(dirname "$0")/box-standin-address.sh" || die "could not set the stand-in address in $1"
}
# Side services a sleep or restart left "failed"; box-setup.sh defines them, nothing else restarts them.
resume_services() {
  "$(sprite_bin)" exec -o "$org" -s "$1" --no-port-forward -- bash -s \
    <"$(dirname "$0")/box-services-resume.sh" || die "could not restart the side services in $1"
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
  "$(sprite_bin)" exec -o "$org" -s "$1" --no-port-forward -- env "VERB=$2" "OWNER=${OWNER:-}" "KIND=${3:-run}" \
    bash -s <"$(dirname "$0")/box-lock.sh"
}
# The cloud box is scarce: a run starts only for a branch tip with a local green (scripts/local_verify.py), and a pull
# request gets 2 counted runs, more on the card's `box-runs: N` note. box_gate.py prints the limit; box-lock.sh keeps the
# count on the box. $1 box, $2 branch, $3 `count` for the verbs that cost a run.
gate_box() {
  local limit sha
  [ "$2" != develop ] && [ "$2" != main ] || return 0
  limit=$(python3 "$(dirname "$0")/box_gate.py" "$2") || exit 1
  [ "${3:-}" = count ] || return 0
  default_owner "$1"
  sha=$(git rev-parse --verify -q "$2^{commit}" 2>/dev/null || git rev-parse "origin/$2^{commit}")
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
  [ "${BOX_LOCK_HELD:-}" = "$1" ] && return 0
  default_owner "$1"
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
    # First: box-setup.sh starts the stack, which needs the side services' host names.
    standin_address "$sprite"
    "$(sprite_bin)" exec -o "$org" -s "$sprite" --no-port-forward -- \
      env "BRANCH=$branch" "OPS_PUBLIC_ORIGIN=$origin" "BOX_RESET=$reset_flag" bash -s <"$(dirname "$0")/box-setup.sh"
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
    # The checkpoint must not carry this lock: a restore would bring it back to whoever restores the base.
    box_lock "$sprite" release >/dev/null
    "$(sprite_bin)" checkpoint create -o "$org" -s "$sprite" --comment "$BASE_TAG $hash"
    box_lock "$sprite" put "$BOX_LOCK_KIND" >/dev/null
    echo "$sprite: base built in $((SECONDS - start))s ($hash)"
    ;;
  branch)
    sprite=$(sprite_name "${2:?usage: sprite-lane.sh branch <name> <branch>}")
    branch=${3:?usage: sprite-lane.sh branch <name> <branch>}
    exists "$sprite" || die "no box named $sprite"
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
    "$0" up "$sprite" "$branch"
    echo "$sprite: $branch up in $((SECONDS - start))s from the base"
    ;;
  usecases)
    sprite=$(sprite_name "${2:?usage: sprite-lane.sh usecases <name> [branch] [uc] [layer]}")
    branch=${3:-develop} uc=${4:-} layer=${5:-}
    case "$uc" in [0-9]*) uc="uc-$uc" ;; esac
    exists "$sprite" || die "no box named $sprite"
    gate_box "$sprite" "$branch" count
    hold_box "$sprite"
    # A separate worktree of the branch, ~/uc, beside the box's checkout: ~/ops-ai is never cleaned or force-checked-out.
    # It is made once and moved to the branch's tip on each run. Each use case starts its own stack on its own ports and
    # database, so the box's console is not rebuilt. The box must have been set up once (make box-up or box-branch).
    "$(sprite_bin)" exec -o "$org" -s "$sprite" --no-port-forward -- env "BRANCH=$branch" "LOCAL=${BOX_LOCAL_BRANCH:-}" bash -c \
      'export PATH="$HOME/box/bin:/usr/lib/postgresql/18/bin:$PATH" UV_PYTHON=3.12 CI=true &&
       if [ -n "$LOCAL" ]; then ref=$(git -C ~/ops-ai rev-parse --verify "refs/heads/$BRANCH"); else git -C ~/ops-ai fetch -q origin "$BRANCH" && ref=$(git -C ~/ops-ai rev-parse FETCH_HEAD); fi &&
       if [ -d ~/uc/.git ] || [ -f ~/uc/.git ]; then git -C ~/uc checkout -q --detach "$ref"; else git -C ~/ops-ai worktree add -q --detach ~/uc "$ref"; fi &&
       cd ~/uc && make -s install >/dev/null 2>&1 && echo "checked out $BRANCH@$(git rev-parse --short HEAD)"' \
      || die "could not check $branch out in $sprite"
    standin_address "$sprite"
    resume_services "$sprite"
    # Use cases on client() run against the stack `make up` started in ~/ops-ai, not a stack of their own. A box that
    # was stopped or restarted comes back with it down, so it is started here as box-setup.sh starts it.
    "$(sprite_bin)" exec -o "$org" -s "$sprite" --no-port-forward -- bash -c \
      'cd ~/ops-ai && export PATH="$HOME/box/bin:/usr/lib/postgresql/18/bin:$PATH" UV_PYTHON=3.12 OPS_INFRA=external &&
       if make -s health >/dev/null 2>&1; then echo "stack: up"; else echo "stack: down, starting it";
         make -s up AUTH=platform DEMO_MODEL=fake >"$HOME/box/up.log" 2>&1 || { sleep 30; make -s health >/dev/null 2>&1; } ||
         { tail -15 "$HOME/box/up.log"; exit 1; }; echo "stack: up"; fi' \
      || die "the box's stack did not come up (log ~/box/up.log in $sprite)"
    out=".logs/usecases/box-$sprite-$(date +%Y%m%d-%H%M%S)"
    mkdir -p "$out"
    rc=0
    # The runner keeps the model keys only when APPROVED_REAL_CALLS reaches it. Unset stays unset, because a page reads
    # any value, even 0, as a real run. Only such a run on a box given its own read-only token (make box-secrets-token)
    # goes through ~/box/secrets-run, since that puts the whole config in the run's env.
    "$(sprite_bin)" exec -o "$org" -s "$sprite" --no-port-forward -- env "UC=$uc" "LAYER=$layer" \
      ${APPROVED_REAL_CALLS:+"APPROVED_REAL_CALLS=$APPROVED_REAL_CALLS"} bash -c \
      'cd ~/uc && export PATH="$HOME/box/bin:/usr/lib/postgresql/18/bin:$PATH" UV_PYTHON=3.12 OPS_STACK_TREE="$HOME/ops-ai" && rm .logs/usecases/*.log 2>/dev/null
       secrets=(); [ -n "${APPROVED_REAL_CALLS:-}" ] && [ -x ~/box/secrets-run ] && [ -f ~/box/secrets-token ] && secrets=(~/box/secrets-run)
       export OPS_PG_PORT=5432 OPS_INFRA=external
       case "$UC" in
         *[\ :]*) rm -rf .logs/usecases/batch .logs/usecases/qa-batch.json; "${secrets[@]}" python3 scripts/ci_usecases.py run --no-gate --out .logs/usecases/qa-batch.json $UC ;;
         *) "${secrets[@]}" make usecase-test ${UC:+UC=$UC} ${LAYER:+LAYER=$LAYER} ;;
       esac' 2>&1 | tee "$out/run.log" || rc=$?
    "$(sprite_bin)" exec -o "$org" -s "$sprite" --no-port-forward -- bash -c \
      'cd ~/uc && tar -cz .logs/usecases 2>/dev/null' | tar -xz -C "$out" 2>/dev/null || true
    echo "logs: $out"
    exit "$rc"
    ;;
  qa-batch-up | qa-batch-down | qa-batch-busy)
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
    hold_box "$sprite"
    resume_services "$sprite"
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
  lock | unlock)
    sprite=$(sprite_name "${2:?usage: sprite-lane.sh lock|unlock <name>, with OWNER set}")
    exists "$sprite" || die "no box named $sprite"
    default_owner "$sprite"
    if [ "$1" = lock ]; then box_lock "$sprite" take hold; else box_lock "$sprite" release; fi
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
    sed -n '2,24p' "$0" >&2
    exit 2
    ;;
esac
