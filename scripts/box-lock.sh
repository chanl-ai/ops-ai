#!/usr/bin/env bash
# Runs inside a box (piped by scripts/sprite-lane.sh): one owner drives the box at a time. The lock file holds
# "<owner> <epoch seconds> <kind>" by the box's clock; kind is `run` (taken for one command, given back when it ends)
# or `hold` (make box-lock, kept until make box-unlock). Every read-decide-write happens under a mutex directory, so two
# takers of a stale lock cannot both win.
#   VERB=take|renew|put|release|show|runs OWNER=<name> [KIND=run|hold] [LOCK_FILE=~/box/lock] [NOW=<epoch>] bash -s <box-lock.sh
# take: free or stale (older than BOX_LOCK_STALE, 45 minutes) is taken and prints "box locked"; this owner's `hold`
# prints "kept" and stays a hold; any fresh run lock, this owner's included, is refused. renew: only the owner's, its kind kept. put: written whatever is there (after a checkpoint restore,
# which brings back the lock the checkpoint was saved with). release: only by the owner.
# runs: a pull request's counted box runs, BRANCH= SHA= [LIMIT=2] [RUNS_DIR=~/box/runs]: one line per run in
# <RUNS_DIR>/<branch>; the run past LIMIT is refused (exit 1) until the caller passes a higher LIMIT (the card's `box-runs: N`).
set -uo pipefail
file=${LOCK_FILE:-$HOME/box/lock}
now=${NOW:-$(date +%s)}
stale=${BOX_LOCK_STALE:-2700}
owner=${OWNER:-}
kind=${KIND:-run}
held_by() { [ -f "$file" ] && read -r who since was <"$file" && was=${was:-run}; }
# A lock that was not written is not held: say so and stop, so the run does not go ahead on an unlocked box.
write() {
  { printf '%s %s %s\n' "$owner" "$now" "$1" >"$file.tmp" && mv -f "$file.tmp" "$file"; } 2>/dev/null && return 0
  echo "box-lock: could not write $file; the box is not locked" >&2
  exit 1
}
case "${VERB:-}" in
  show)
    if held_by; then
      mark=
      ((now - since > stale)) && mark=" STALE (over $((stale / 60)) min, BOX_LOCK_STALE; the next take overrides it)"
      echo "box held by $who ($was) for $(((now - since) / 60)) min$mark"
    else echo "box free"; fi
    exit 0
    ;;
  take | renew | put | release | runs) ;;
  *) echo "box-lock: VERB=take|renew|put|release|show|runs" >&2; exit 2 ;;
esac
[[ "$owner" =~ ^[A-Za-z0-9._@-]+$ ]] || { echo "box-lock: name the owner, e.g. OWNER=builder-roles" >&2; exit 2; }
mkdir -p "$(dirname "$file")" || { echo "box-lock: could not create $(dirname "$file"); the box is not locked" >&2; exit 1; }
# The mutex: mkdir is atomic. One left by a killed taker is removed after a minute.
mutex="$file.mutex"
got=
for _ in $(seq 300); do
  mkdir "$mutex" 2>/dev/null && { got=1; break; }
  if [[ -n "$(find "$mutex" -maxdepth 0 -mmin +1 2>/dev/null)" ]]; then rmdir "$mutex" 2>/dev/null; fi
  sleep 0.1
done
[[ -n "$got" ]] || { echo "box-lock: could not get $mutex" >&2; exit 1; }
trap 'rmdir "$mutex" 2>/dev/null' EXIT

case "$VERB" in
  runs)
    [[ "${BRANCH:-}" =~ ^[A-Za-z0-9._/-]+$ && "${SHA:-}" =~ ^[0-9a-f]{7,40}$ ]] || { echo "box-lock: runs needs BRANCH= and SHA=" >&2; exit 2; }
    dir=${RUNS_DIR:-$HOME/box/runs}
    mkdir -p "$dir"
    log="$dir/${BRANCH//\//__}"
    used=0
    [[ -f "$log" ]] && used=$(wc -l <"$log")
    used=${used//[[:space:]]/}
    limit=${LIMIT:-2}
    if ((used >= limit)); then
      echo "box-lock: $BRANCH has used $used of $limit box runs; a further run needs the orchestrator's note on the card (box-runs: $((used + 1)))" >&2
      exit 1
    fi
    printf '%s %s %s\n' "$SHA" "$now" "$owner" >>"$log"
    echo "box run $((used + 1)) of $limit for $BRANCH"
    exit 0
    ;;
  release)
    held_by || exit 0
    [[ "$who" == "$owner" ]] || { echo "box-lock: held by $who, not $owner; not released" >&2; exit 1; }
    rm -f "$file"
    echo "box released by $owner"
    exit 0
    ;;
  put) write "$kind"; echo "box lock put back for $owner ($kind)"; exit 0 ;;
  renew)
    held_by && [[ "$who" == "$owner" ]] || { echo "box-lock: $owner no longer holds the box" >&2; exit 1; }
    write "$was"
    exit 0
    ;;
esac
if ! held_by; then write "$kind"; echo "box locked by $owner"; exit 0; fi
age=$((now - since))
# The owner's hold covers its own runs. A fresh run lock is refused even to the same owner: agents sharing a checkout
# share the default owner. A killed run's lock clears after the stale time, or with make box-unlock.
if [[ "$who" == "$owner" && "$was" == hold ]]; then write hold; echo "box held by $owner; kept"; exit 0; fi
if ((age <= stale)); then
  echo "box held by $who for $((age / 60)) min; wait, or take it over after $((stale / 60)) min" >&2
  exit 1
fi
sleep "${BOX_LOCK_PAUSE:-0}"
write "$kind"
echo "stale lock of $who ($((age / 60)) min) taken by $owner"
