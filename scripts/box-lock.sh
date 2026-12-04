#!/usr/bin/env bash
# Runs inside a box (piped by scripts/sprite-lane.sh): one owner drives the box at a time. The lock file holds
# "<owner> <epoch seconds>" by the box's clock. A second owner is refused; a lock older than BOX_LOCK_STALE seconds
# (45 minutes) is taken over with a line saying so; the owner retaking refreshes the time; only the owner releases.
#   VERB=take|release|show OWNER=<name> [LOCK_FILE=~/box/lock] [NOW=<epoch>] bash -s <scripts/box-lock.sh
set -uo pipefail
file=${LOCK_FILE:-$HOME/box/lock}
now=${NOW:-$(date +%s)}
stale=${BOX_LOCK_STALE:-2700}
owner=${OWNER:-}
held_by() { read -r who since <"$file" 2>/dev/null; }
case "${VERB:-}" in
  show)
    if held_by; then echo "box held by $who for $(((now - since) / 60)) min"; else echo "box free"; fi
    exit 0
    ;;
  take | release) ;;
  *) echo "box-lock: VERB=take|release|show" >&2; exit 2 ;;
esac
[[ "$owner" =~ ^[A-Za-z0-9._@-]+$ ]] || { echo "box-lock: name the owner, e.g. OWNER=builder-roles" >&2; exit 2; }
mkdir -p "$(dirname "$file")"
if [[ "$VERB" == release ]]; then
  held_by || exit 0
  [[ "$who" == "$owner" ]] || { echo "box-lock: held by $who, not $owner; not released" >&2; exit 1; }
  rm -f "$file"
  echo "box released by $owner"
  exit 0
fi
# noclobber makes the create atomic: of two takers at once, one write fails.
if (set -o noclobber; echo "$owner $now" >"$file") 2>/dev/null; then echo "box locked by $owner"; exit 0; fi
held_by || { echo "box-lock: $file exists but cannot be read" >&2; exit 1; }
age=$((now - since))
if [[ "$who" == "$owner" ]]; then
  echo "$owner $now" >"$file"
  echo "box lock refreshed for $owner"
  exit 0
fi
if ((age <= stale)); then
  echo "box held by $who for $((age / 60)) min; wait, or take it over after $((stale / 60)) min" >&2
  exit 1
fi
rm -f "$file"
if (set -o noclobber; echo "$owner $now" >"$file") 2>/dev/null; then
  echo "stale lock of $who ($((age / 60)) min) taken by $owner"
  exit 0
fi
echo "box-lock: another owner took the stale lock first" >&2
exit 1
