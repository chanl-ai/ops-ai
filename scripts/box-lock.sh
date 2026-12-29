#!/usr/bin/env bash
# Runs inside a box (piped by scripts/sprite-lane.sh): one owner drives the box at a time. The lock file holds
# "<owner> <epoch seconds> <kind>" by the box's clock; kind is `run` (taken for one command, given back when it ends)
# or `hold` (make box-lock, kept until make box-unlock). Every read-decide-write happens under a mutex file, so of
# several takers of a stale lock one wins.
#   VERB=take|renew|put|release|show|runs|guard OWNER=<name> [KIND=run|hold] [LOCK_FILE=~/box/lock] [NOW=<epoch>] bash -s <box-lock.sh
# guard: read-only, BUSY=<qa-batch-box.sh busy's line> NAME=<box>: exit 2 naming the holder and what holds the box while
# it is busy or another owner's lock is fresh (sprite-lane.sh asks it before up, reset, branch, base, stop, sleep, walk).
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
  guard)
    # Read-only; asked by every verb of sprite-lane.sh that restarts or replaces the box's stack (up, reset, branch,
    # base, stop, sleep, walk) before it takes the lock. BUSY= is the whole answer of qa-batch-box.sh `busy`, and the
    # box is idle only when that is exactly `free`: a line this does not know (a login banner, a line before the busy
    # line, nothing at all) is refused as unreadable, so a changed or broken answer never lets a restart through.
    # Refused (exit 2, nothing written) while a run is going, the qa batch holds the box or use cases are running,
    # whoever holds the lock and even when the lock is stale, since a run outlives the session that renewed it; or
    # while another OWNER holds a lock that is not stale. The lock's own OWNER passes the lock test. NAME= is the
    # box, for the message; a run's start comes from its folder under RUNS_DIR, the batch's from QA_LOCK's mtime.
    if held_by; then holder=$who held_since=$since; else holder=unknown held_since=; fi
    refuse= started=$held_since what="its ${was:-run} lock" hint=
    busy=${BUSY-}
    re_run='^busy: run ([A-Za-z0-9._-]+) is running$'
    re_batch='^busy: qa batch ([A-Za-z0-9._-]+) holds the box$'
    if [[ "$busy" == free ]]; then
      :
    elif [[ "$busy" =~ $re_run ]]; then
      refuse=1 what="run ${BASH_REMATCH[1]}"
      started=$(cat "${RUNS_DIR:-$HOME/box/runs}/${BASH_REMATCH[1]}/started" 2>/dev/null) || started=$held_since
    elif [[ "$busy" =~ $re_batch ]]; then
      refuse=1 what="qa batch ${BASH_REMATCH[1]}"
      qa=${QA_LOCK:-$HOME/qa-batch.lock}
      started=$(stat -c %Y "$qa" 2>/dev/null || stat -f %m "$qa" 2>/dev/null) || started=
    elif [[ "$busy" == "busy: use cases are running" ]]; then
      refuse=1 what="use cases running" started=
      # A run cut at its limit leaves its use-case processes behind and nobody holds them: this is how they are ended.
      hint="; with no run going, scripts/sprite-lane.sh qa-batch-stop-uc ${NAME:-<box>} ends what a cut run left"
    else
      nl=$'\n'
      echo "box ${NAME:-this box} not restarted: box answered '${busy//"$nl"/ | }' when asked whether it is busy" >&2
      exit 2
    fi
    [[ -n "$held_since" && "$holder" != "$owner" ]] && ((now - held_since <= stale)) && refuse=1
    [[ -n "$refuse" ]] || exit 0
    when=unknown
    if [[ "$started" =~ ^[0-9]+$ ]]; then
      when=$(date -u -d "@$started" '+%Y-%m-%d %H:%M UTC' 2>/dev/null || date -u -r "$started" '+%Y-%m-%d %H:%M UTC')
    fi
    echo "box ${NAME:-this box} is held by $holder for $what since $when; wait or ask the holder$hint" >&2
    exit 2
    ;;
  take | renew | put | release | runs) ;;
  *) echo "box-lock: VERB=take|renew|put|release|show|runs|guard" >&2; exit 2 ;;
esac
[[ "$owner" =~ ^[A-Za-z0-9._@-]+$ ]] || { echo "box-lock: name the owner, e.g. OWNER=builder-roles" >&2; exit 2; }
mkdir -p "$(dirname "$file")" || { echo "box-lock: could not create $(dirname "$file"); the box is not locked" >&2; exit 1; }
# The mutex: a file the shell creates only when it is not there (noclobber, O_EXCL); the mkdir command of some systems
# (uutils coreutils) can succeed for two callers at once. It holds its taker's mark, and only that taker removes it at
# the end. One over a minute old counts as left behind, so a taker that is killed loses it, and so does one that is only
# paused for over a minute, which then goes on beside the next. It is removed by one waiter at a time (<mutex>.takeover)
# and after a second look, so that a taker that waited does not remove the one another has made since. A guard over a
# minute old, of a waiter killed or paused at that point, is removed with no guard of its own, and then two can clear at
# once.
mutex="$file.mutex"
guard="$mutex.takeover"
mark="$$ $RANDOM$RANDOM"
old() { [[ -n "$(find "$1" -maxdepth 0 -mmin +1 2>/dev/null)" ]]; }
got=
for _ in $(seq 300); do
  made=
  set -C
  { made=1; (echo "$mark" >&3) && got=1; } 2>/dev/null 3>"$mutex"
  set +C
  [[ -z "$got" ]] || break
  # Made here and not written, on a full disk for one: it goes again, and nobody waits for it.
  [[ -z "$made" ]] || { rm -f "$mutex"; echo "box-lock: could not write $mutex" >&2; exit 1; }
  if old "$mutex"; then
    if (set -C; : >"$guard") 2>/dev/null; then
      if old "$mutex"; then rm -f "$mutex" 2>/dev/null || rmdir "$mutex" 2>/dev/null || true; fi
      rm -f "$guard"
    elif old "$guard"; then
      rm -f "$guard"
    fi
  fi
  sleep 0.1
done
[[ -n "$got" ]] || { echo "box-lock: could not get $mutex" >&2; exit 1; }
trap 'if [[ "$(cat "$mutex" 2>/dev/null)" == "$mark" ]]; then rm -f "$mutex"; fi' EXIT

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
