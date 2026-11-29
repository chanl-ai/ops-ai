#!/usr/bin/env bash
# `make lane-start CARD=c-1 BRANCH=feat/x`: everything a builder does before its first edit, in order, stopping at the
# first refusal: memory, claim, preflight, a worktree with its own dependencies, the preview stack.
set -euo pipefail
card=${1:?usage: lane-start.sh CARD BRANCH}; branch=${2:?usage: lane-start.sh CARD BRANCH}
here="$(cd "$(dirname "$0")/.." && pwd)"

# Under 15 percent free memory a stack install and start thrashes the shared machine; the sample is read, not cached.
free=$(memory_pressure 2>/dev/null | sed -n 's/.*free percentage: *\([0-9]*\)%.*/\1/p' || true)
if [ -n "$free" ] && [ "$free" -lt "${LANE_MIN_FREE:-15}" ]; then
  echo "lane-start: refused, free memory is ${free}% (minimum ${LANE_MIN_FREE:-15}%); wait or stop a stack first"; exit 1
fi

main=$(git worktree list --porcelain | sed -n '1s/^worktree //p')
if ! out=$(cd "$main" && cl claim "$card" --host "${LANE_HOST:-claude}" 2>&1); then
  echo "lane-start: cl claim $card refused: $out"
  if printf '%s' "$out" | grep -qi 'plan'; then echo "lane-start: the card has no approved plan; nothing was created"; fi
  exit 1
fi
echo "$out" | head -3

make -s -C "$here" agent-preflight CARD="$card" || { echo "lane-start: preflight refused; claimed $card is still held"; exit 1; }

LANE_NESTED=1 bash "$here/scripts/lane.sh" "$branch"
make -C "$here" wt BRANCH="$branch"
make -s -C "$here" wt-list | grep -F "$branch" || true
