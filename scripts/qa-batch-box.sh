#!/usr/bin/env bash
# The box's half of `make qa-batch` (scripts/qa_batch.py) and of every detached run (`make box-usecases`).
# scripts/sprite-lane.sh pipes this file into the box:
#   qa-batch-box.sh busy                          prints `busy: <why>` or `free`
#   qa-batch-box.sh up <tag> <pr>:<sha> ...       fetches develop and each pull request's head, makes the local branches
#                                                 qa-batch/<tag>/develop, /pr-<n> and /evidence (develop with every head
#                                                 merged on it, one by one), and prints one line per fact:
#                                                 base <sha> | head <n> <sha> | moved <n> <sha> | merged <n> | conflict <n> | evidence <sha>
#   qa-batch-box.sh down <tag>                    deletes those branches and the temporary worktree
#   qa-batch-box.sh run <id> <limit> <script>     starts the script detached in ~/box/runs/<id> (log, status, started,
#                                                 limit, pid); exit 3 while another run is running. BOX_RUN_KEEP=<folder
#                                                 under HOME> is copied to <run>/kept when the script ends, whatever its
#                                                 exit code, so results the next run writes over (~/uc/.logs/usecases)
#                                                 stay with the run that made them
#   qa-batch-box.sh poll <id> <offset> [max]      a header line (state=running|exit|lost|missing code= size= from= chunk=
#                                                 elapsed= limit=), then the next `chunk` bytes of the log
#   qa-batch-box.sh stop <id>                     ends the run as failed (status `exit 124`), prints its last 40 log lines
#   qa-batch-box.sh running                       prints the id of the run that is running, nothing when none is
#   qa-batch-box.sh load                          exit 3 naming the load when the box's one-minute load is above its cores
#                                                 (`run` makes the same check before it starts; and while a run goes, a load
#                                                 above twice the cores for BOX_LOAD_HOLD seconds (60) ends it as failed,
#                                                 exit 124, its log kept)
#   qa-batch-box.sh stop-uc                       ends each process working in ~/uc or below (what a use case cut at its
#                                                 limit left running: the cut ends only its make): TERM, then KILL after
#                                                 BOX_STOP_UC_WAIT seconds (6); prints how many are gone, exit 1 if one is not.
#                                                 ~/ops-ai, the box's own stack, never matches. A run's own processes work in
#                                                 ~/uc too, so call it only when no run is going
# Every branch stays in the box's clone. Nothing here pushes, and the branch names are never given to git as a remote
# ref: a push would start CI on the evidence and could open a pull request.
# A head that moved since the batch listed it (the fetched sha does not start with the sha given) is not merged: a PR's
# verdict must be for the head the comment names.
# A run outlives the exec that starts it: one exec held open for hours ended with "connection closed" and the run half
# done. Its status is `running`, then `exit <n>` written after the last byte of its log; a `running` status whose
# process is gone counts as ended (`lost`), so a restart cannot block the runs after it. A pid is reused after a restart,
# so the process counts as the run's only when its command line names the run's folder (the wrapper is started as
# `bash -c '...' run <folder> <script>`); `stop` kills nothing else.
set -euo pipefail

REPO=${QA_REPO:-$HOME/ops-ai}
WT=${QA_WT:-$HOME/qa-batch-wt}
LOCK=${QA_LOCK:-$HOME/qa-batch.lock}
RUNS=${QA_RUNS:-$HOME/box/runs}
git_m() { git -c user.name=qa-batch -c user.email=qa-batch@localhost "$@"; }

# A process's command line, whole: ps cuts a long one at the terminal's width, and the folder alive() looks for comes
# after the wrapper's script, far past the first 80 characters.
argv() { # <pid>
  if [ -r "/proc/$1/cmdline" ]; then tr '\0' ' ' <"/proc/$1/cmdline"; else ps -ww -o args= -p "$1" 2>/dev/null || true; fi
}
alive() { # <run folder>: the process in its pid file is there and is this run's own
  local dir=${1%/} pid
  pid=$(cat "$dir/pid" 2>/dev/null) || return 1
  [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null || return 1
  case " $(argv "$pid") " in *" run $dir "*) return 0 ;; esac
  return 1
}
live_run() { # the id of the run that is running (status `running` and a process), or false
  local d
  for d in "$RUNS"/*/; do
    [ -f "${d}status" ] && [ "$(cat "${d}status")" = running ] && alive "$d" || continue
    basename "$d"
    return 0
  done
  return 1
}
descendants() {
  local c
  for c in $(pgrep -P "$1" 2>/dev/null || true); do
    echo "$c"
    descendants "$c"
  done
}
# The run's process and all it started. The parent goes first, so it cannot write a final status over ours; what is
# still there BOX_STOP_GRACE seconds after the TERM is killed.
kill_tree() {
  local all p
  all="$1 $(descendants "$1")"
  kill "$1" 2>/dev/null || true
  for p in $all; do kill "$p" 2>/dev/null || true; done
  sleep "${BOX_STOP_GRACE:-3}"
  for p in $all; do kill -KILL "$p" 2>/dev/null || true; done
}
# True while <pid> runs. A process that has ended but is not yet collected by its parent (a zombie) still answers
# `kill -0`, and counts as ended.
still_running() { # <pid>
  local st
  kill -0 "$1" 2>/dev/null || return 1
  st=$(ps -o stat= -p "$1" 2>/dev/null || true)
  case "$st" in Z*) return 1 ;; esac
  return 0
}
any_running() { # <pid>...
  local p
  for p in "$@"; do
    if still_running "$p"; then return 0; fi
  done
  return 1
}
# The pids whose current directory is <dir> or below, one per line. The box is Linux and has /proc; lsof reads the same
# where there is none (the tests on a laptop). A folder that only starts like <dir> (<dir>x) is not below it.
cwd_pids() { # <dir>
  local p c
  if [ -d /proc/self ]; then
    for p in /proc/[0-9]*; do
      p=${p#/proc/}
      c=$(readlink "/proc/$p/cwd" 2>/dev/null) || continue
      case "$c" in "$1" | "$1"/*) echo "$p" ;; esac
    done
  else
    lsof -a -d cwd -Fpn 2>/dev/null | DIR=$1 awk '
      /^p/ { pid = substr($0, 2) }
      /^n/ { c = substr($0, 2); if (c == ENVIRON["DIR"] || index(c, ENVIRON["DIR"] "/") == 1) print pid }
    ' || true
  fi
}
check_id() {
  [[ "$1" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]] || { echo "an id is letters, digits, dots, hyphens and underscores" >&2; exit 2; }
}

# The box's one-minute load and its core count. BOX_LOADAVG (a /proc/loadavg file) and BOX_CORES are read first, which
# only the tests set; a box leaves them alone.
box_load() { cut -d' ' -f1 "${BOX_LOADAVG:-/proc/loadavg}" 2>/dev/null || echo 0; }
box_cores() { echo "${BOX_CORES:-$(nproc 2>/dev/null || getconf _NPROCESSORS_ONLN 2>/dev/null || echo 1)}"; }
# True when the load $1 is above $2 times the cores.
load_over() { awk -v l="$1" -v m="$2" -v c="$(box_cores)" 'BEGIN { exit !(l + 0 > m * c) }'; }

# The check is for a real box (it has sprite-env) or a load injected for a test (BOX_LOADAVG). Anywhere else, a laptop or
# a CI runner running the tests, the machine's own /proc/loadavg says nothing about a box and is never read.
load_applies() { command -v sprite-env >/dev/null 2>&1 || [ -n "${BOX_LOADAVG:-}" ]; }

# A heavy run starts only on a box whose load is not above its cores: one more run on a loaded box slows every use
# case into its time limit. Prints the refusal and returns 1.
load_ok() {
  local load
  load_applies || return 0
  load=$(box_load)
  load_over "$load" 1 || return 0
  echo "refused: the box's load is $load, above its $(box_cores) cores; start the run once it falls" >&2
  return 1
}

# Ends the run in folder $1 when the load stays above twice the cores for BOX_LOAD_HOLD seconds (60): a run that
# does so has taken the box over, and the box must stay reachable. The log stays; the status becomes `exit 124`, as
# for a run past its limit. Runs detached beside the run and ends with it. Started by `run`, which hands it the
# helper functions with declare -f.
watch_load() { # <run folder>
  local d=${1%/} since= load
  load_applies || return 0
  while [ "$(cat "$d/status" 2>/dev/null)" = running ]; do
    load=$(box_load)
    if load_over "$load" 2; then
      [ -n "$since" ] || since=$SECONDS
      if [ $((SECONDS - since)) -ge "${BOX_LOAD_HOLD:-60}" ]; then
        alive "$d" && kill_tree "$(cat "$d/pid")"
        printf 'box load: %s stayed above twice the %s cores for %ss; the run was stopped, its log is kept\n' \
          "$load" "$(box_cores)" "${BOX_LOAD_HOLD:-60}" >>"$d/log"
        printf 'exit 124\n' >"$d/status.tmp" && mv -f "$d/status.tmp" "$d/status"
        return 0
      fi
    else
      since=
    fi
    sleep "${BOX_LOAD_POLL:-2}"
  done
}

cmd=${1:?usage: qa-batch-box.sh busy | up <tag> <pr>:<sha>... | down <tag> | run <id> <limit> <script> | poll <id> <offset> [max] | stop <id> | running | load | stop-uc}
shift
case "$cmd" in up | down) cd "$REPO" ;; esac

case "$cmd" in
  busy)
    if [ -e "$LOCK" ]; then echo "busy: qa batch $(cat "$LOCK") holds the box"; exit 0; fi
    if id=$(live_run); then echo "busy: run $id is running"; exit 0; fi
    # An interpreter and then the script, so a `tail` or an editor open on usecase.mjs is not a use case.
    uc_proc='(^|[/ ])(node|python[0-9.]*)( +[^ ]+)* +[^ ]*(usecase\.mjs|ci_usecases\.py|usecase_batch\.py)( |$)'
    if pgrep -f "$uc_proc" >/dev/null 2>&1; then echo "busy: use cases are running"; exit 0; fi
    echo free
    ;;
  up)
    tag=${1:?tag}; shift
    # The shell makes the lock only when there is none (noclobber, O_EXCL), so of several batches one gets the box.
    made="" got=""
    set -C
    { made=1; (echo "$tag" >&3) && got=1; } 2>/dev/null 3>"$LOCK" || true
    set +C
    if [ -z "$got" ]; then
      # Made here and not written, on a full disk for one: it goes again. A lock that was there is another batch's.
      [ -z "$made" ] || rm -f "$LOCK"
      if [ -n "$made" ] || [ ! -e "$LOCK" ]; then
        echo "qa-batch: could not write $LOCK; the box is not locked" >&2
        exit 1
      fi
      echo "busy: qa batch $(cat "$LOCK") holds the box" >&2
      exit 3
    fi
    git fetch -q origin develop
    base=$(git rev-parse origin/develop)
    echo "base $base"
    git branch -f "qa-batch/$tag/develop" "$base"
    ok=()
    for item in "$@"; do
      n=${item%%:*} want=${item#*:}
      git fetch -q origin "+refs/pull/$n/head:refs/heads/qa-batch/$tag/pr-$n"
      got=$(git rev-parse "refs/heads/qa-batch/$tag/pr-$n")
      case "$got" in
        "$want"*) echo "head $n $got"; ok+=("$n:$got") ;;
        *) echo "moved $n $got"; git branch -D -q "qa-batch/$tag/pr-$n" ;;
      esac
    done
    git worktree prune
    [ ! -e "$WT" ] || git worktree remove --force "$WT"
    git worktree add -q -B "qa-batch/$tag/evidence" "$WT" "$base"
    for item in "${ok[@]+"${ok[@]}"}"; do
      n=${item%%:*} sha=${item#*:}
      if git_m -C "$WT" merge -q --no-ff --no-edit -m "qa batch: merge #$n" "$sha" >/dev/null 2>&1; then
        echo "merged $n"
      else
        git -C "$WT" merge --abort >/dev/null 2>&1 || git -C "$WT" reset -q --hard HEAD
        echo "conflict $n"
      fi
    done
    echo "evidence $(git -C "$WT" rev-parse HEAD)"
    git worktree remove --force "$WT"
    ;;
  down)
    tag=${1:?tag}
    git worktree prune
    [ ! -e "$WT" ] || git worktree remove --force "$WT"
    for b in $(git for-each-ref --format='%(refname:short)' "refs/heads/qa-batch/$tag/"); do
      git branch -D -q "$b"
      echo "deleted $b"
    done
    rm -f "$LOCK"
    ;;
  run)
    id=${1:?run id} limit=${2:?limit in seconds} script=${3:?script}
    check_id "$id"
    [[ "$limit" =~ ^[0-9]+$ ]] || { echo "the limit is a number of seconds" >&2; exit 2; }
    if other=$(live_run); then
      echo "refused: run $other is running on this box; follow it with --attach $other" >&2
      exit 3
    fi
    d=$RUNS/$id
    [ ! -e "$d" ] || { echo "refused: run $id already exists on this box" >&2; exit 3; }
    mkdir -p "$RUNS"
    load_ok || exit 3
    mkdir -p "$d"
    printf '%s\n' "$script" >"$d/script"
    echo "$limit" >"$d/limit"
    date +%s >"$d/started"
    : >"$d/log"
    echo running >"$d/status"
    # Its own session where there is setsid (nohup alone elsewhere) and no descriptor shared with this exec: the exec
    # returns at once, and the run goes on after it, which is the point.
    starter=(nohup)
    if command -v setsid >/dev/null 2>&1; then starter=(setsid nohup); fi
    "${starter[@]}" bash -c '
      d=$1
      bash -c "$2" >>"$d/log" 2>&1 </dev/null
      rc=$?
      if [ -n "${BOX_RUN_KEEP:-}" ]; then rm -rf "$d/kept"; cp -R "$HOME/$BOX_RUN_KEEP" "$d/kept" 2>/dev/null || true; fi
      printf "exit %s\n" "$rc" >"$d/status.tmp" && mv -f "$d/status.tmp" "$d/status"
    ' run "$d" "$script" >/dev/null 2>&1 </dev/null &
    echo $! >"$d/pid"
    # The watchdog beside the run: it ends a run that keeps the box's load above twice its cores (watch_load).
    "${starter[@]}" bash -c "$(declare -f box_load box_cores load_over load_applies argv alive descendants kill_tree watch_load); watch_load \"\$1\"" \
      watch "$d" >/dev/null 2>&1 </dev/null &
    # Until the new process has become the wrapper its command line is this shell's, and a poll would call the run lost.
    for _ in $(seq 50); do alive "$d" && break; [ "$(cat "$d/status")" = running ] || break; sleep 0.1; done
    echo "run $id started"
    ;;
  poll)
    id=${1:?run id} offset=${2:?offset} max=${3:-200000}
    check_id "$id"
    d=$RUNS/$id
    if [ ! -f "$d/status" ]; then echo "state=missing code=- size=0 from=$offset chunk=0 elapsed=0 limit=0"; exit 0; fi
    # Whether the process is there is asked before the status is read: the process ends only after it wrote its `exit`,
    # so a process already gone with the status still `running` is a lost run. Asked after, a run that ends between the
    # two reads would be called lost, and the batch gives up on it.
    up=false
    if alive "$d"; then up=true; fi
    # The status is read before the size: an `exit` is written after the last byte of the log, so the size read next is final.
    read -r state code <"$d/status" || true
    if [ "$state" = running ]; then
      "$up" || state=lost
      code=-
    fi
    size=$(wc -c <"$d/log" | tr -d ' ')
    n=$((size - offset))
    if [ "$n" -lt 0 ]; then n=0; fi
    if [ "$n" -gt "$max" ]; then n=$max; fi
    echo "state=$state code=${code:--} size=$size from=$offset chunk=$n elapsed=$(($(date +%s) - $(cat "$d/started"))) limit=$(cat "$d/limit")"
    if [ "$n" -gt 0 ]; then tail -c +$((offset + 1)) "$d/log" | head -c "$n" || true; fi
    ;;
  stop)
    id=${1:?run id}
    check_id "$id"
    d=$RUNS/$id
    [ -f "$d/status" ] || { echo "no run $id on this box" >&2; exit 2; }
    if [ "$(cat "$d/status")" = running ]; then
      # Only the run's own process: after a restart its pid may belong to something else.
      if alive "$d"; then kill_tree "$(cat "$d/pid")"; fi
      printf 'exit 124\n' >"$d/status.tmp" && mv -f "$d/status.tmp" "$d/status"
    fi
    echo "run $id ended; the last lines of its log:"
    tail -n 40 "$d/log"
    ;;
  running)
    live_run || true
    ;;
  load)
    # The check `run` makes, for the heavy verbs that do not start a run at once (dev, walk, the checkout of usecases).
    load_ok || exit 3
    ;;
  stop-uc)
    # What a use case cut at its limit left behind: the cut ends only its `make`, so its node runner, uv and service
    # processes go on with a working folder under ~/uc and slow the next run. The box's own stack works in ~/ops-ai and is
    # never under ~/uc. A live run's own use cases work there too, so only a box with no run going may be cleared. The qa
    # batch lock is not tested: a batch's own `usecases` calls stop-uc while it holds that lock.
    if id=$(live_run); then
      echo "refused: run $id is running and stop-uc would end it; stop the run first (stop $id)" >&2
      exit 3
    fi
    [ -d "$HOME/uc" ] || { echo "leftovers under ~/uc stopped: 0"; exit 0; }
    dir=$(cd "$HOME/uc" && pwd -P)
    case "$dir" in "" | /) echo "refused: ~/uc resolves to '$dir'" >&2; exit 2 ;; esac
    set --
    for p in $(cwd_pids "$dir"); do
      case "$p" in "$$" | "$PPID") ;; *) set -- "$@" "$p" ;; esac
    done
    for p in "$@"; do kill "$p" 2>/dev/null || true; done
    ticks=$((${BOX_STOP_UC_WAIT:-6} * 10))
    while [ "$ticks" -gt 0 ] && any_running "$@"; do sleep 0.1; ticks=$((ticks - 1)); done
    for p in "$@"; do if still_running "$p"; then kill -KILL "$p" 2>/dev/null || true; fi; done
    ticks=20
    while [ "$ticks" -gt 0 ] && any_running "$@"; do sleep 0.1; ticks=$((ticks - 1)); done
    gone=0 left=
    for p in "$@"; do
      if still_running "$p"; then left="$left $p"; else gone=$((gone + 1)); fi
    done
    echo "leftovers under ~/uc stopped: $gone"
    [ -z "$left" ] || { echo "still running under ~/uc:$left" >&2; exit 1; }
    ;;
  *)
    echo "usage: qa-batch-box.sh busy | up <tag> <pr>:<sha>... | down <tag> | run <id> <limit> <script> | poll <id> <offset> [max] | stop <id> | running | load | stop-uc" >&2
    exit 2
    ;;
esac
