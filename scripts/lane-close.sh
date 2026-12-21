#!/usr/bin/env bash
# `make lane-close BRANCH=<b>`: the builder's last step once its pull request merged. It removes the tree that holds
# BRANCH, deletes the local branch when git calls it merged, and drops the tree's rows from <git common dir>/lanes.tsv.
# Whether a tree may go is answered in one place, the planning checkout's scripts/pm/worktree-cleanup.sh (found through
# LANE_PLATFORM or `git config ops.planning`, as the lane list is): the kept-trees list, uncommitted or untracked files,
# processes with files open, container bind mounts and the shared database; its --close removes the tree without
# --force and drops the volumes of the tree's own stacks. This script adds only what that one does not ask: a commit on
# no remote whose content origin/develop does not already hold (a squash merge leaves the branch's own commits on no
# remote once GitHub deletes the branch, so content is what counts).
# Order: every refusal runs before the branch's preview is stopped (LANE_PREVIEW, the preview command `make lane-close`
# passes; preview.py matches the exact branch, and its --dry-run says whether one runs); then the full check and
# removal. Stopping a preview drops its database volume. With no preview the held-file and mount refusals run first
# too; with one they wait for the stop, since the preview's own processes and containers hold the tree.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=lane.sh
. "$here/lane.sh"

branch=${1:?usage: lane-close.sh <branch>}
refuse() { echo "lane-close: refused, nothing changed: $*" >&2; exit 2; }

main=$(main_checkout .)
tree=$(git -C "$main" worktree list --porcelain | awk -v b="refs/heads/$branch" '
  /^worktree / { w = substr($0, 10) } $0 == "branch " b { print w; exit }')
[ -n "$tree" ] || refuse "no worktree holds $branch (git worktree list)"
[ "$(cd -P "$tree" && pwd -P)" != "$(cd -P "$main" && pwd -P)" ] || refuse "$branch is the main checkout's branch"
plat=${LANE_PLATFORM:-$(git -C "$main" config --get ops.planning || true)}
check="$plat/scripts/pm/worktree-cleanup.sh"
[ -f "$check" ] || refuse "no removal check at $check (LANE_PLATFORM or git config ops.planning names the planning checkout)"
real=$(cd -P "$tree" && pwd -P)

git -C "$main" fetch -q origin 2>/dev/null || echo "lane-close: could not fetch origin; judging by the refs this clone has" >&2
lost=
if git -C "$main" rev-parse -q --verify origin/develop >/dev/null; then
  base=$(git -C "$tree" merge-base HEAD origin/develop)
  changed=$(git -C "$tree" diff --name-only "$base" HEAD)
  if [ -n "$(git -C "$tree" rev-list HEAD --not --remotes)" ] \
    && { [ -z "$changed" ] || ! printf '%s\n' "$changed" | xargs git -C "$tree" diff --quiet origin/develop HEAD --; }; then
    lost=$(git -C "$tree" log --oneline HEAD --not --remotes)
  fi
else
  lost=$(git -C "$tree" log --oneline HEAD --not --remotes)
fi
[ -z "$lost" ] || { echo "$lost" | sed 's/^/  /' >&2; refuse "$tree has commits not pushed to any remote and not on origin/develop (above); push them first"; }

# The full check (held files and container mounts too) runs before anything stops. Only while the branch's own preview
# runs is it the --quick one: that preview's processes and containers hold the tree until it stops, and the --close
# after the stop runs the full check again.
# Only "no preview for" means none runs; any other failed --dry-run is a stop preview.py refuses (another checkout's
# stack on the offset, docker not answering), and closing past it would leave that preview on a removed tree.
previewed=
if [ -n "${LANE_PREVIEW:-}" ]; then
  if dry=$($LANE_PREVIEW stop --branch "$branch" --dry-run 2>&1); then
    previewed=1
  else
    case "$dry" in *"no preview for"*) ;; *) refuse "the preview of $branch cannot be stopped: $dry" ;; esac
  fi
fi
out=$(bash "$check" --check "$real" ${previewed:+--quick}) || refuse "$(printf '%s' "$out" | sed 's/^refuse: //')"

if [ -n "$previewed" ]; then
  # preview.py stop matches the exact branch and says "no preview for" when it has none.
  if ! pout=$($LANE_PREVIEW stop --branch "$branch" 2>&1); then
    case "$pout" in *"no preview for"*) ;; *) refuse "the preview of $branch did not stop: $pout" ;; esac
  fi
fi

ignored=$(git -C "$tree" status --porcelain --ignored | sed -n 's/^!! //p')
if [ -n "$ignored" ]; then
  echo "lane-close: these ignored files go with the tree:"; echo "$ignored" | head -20 | sed 's/^/  /'
fi
out=$(bash "$check" --close "$real") || { echo "lane-close: refused, the tree stays: $(printf '%s' "$out" | sed 's/^refuse: //')" >&2; exit 2; }
echo "$out" | sed 's/^/lane-close: /'
if git -C "$main" branch -d "$branch" >/dev/null 2>&1; then
  echo "lane-close: deleted the local branch $branch"
else
  echo "lane-close: kept the local branch $branch: git does not call it merged here (its commits stay on origin)"
fi
common=$(git -C "$main" rev-parse --path-format=absolute --git-common-dir)
if [ -f "$common/lanes.tsv" ]; then
  awk -F'\t' -v d="$tree" -v b="$branch" '!($3 == d || $2 == b)' "$common/lanes.tsv" > "$common/lanes.tsv.new"
  mv "$common/lanes.tsv.new" "$common/lanes.tsv"
fi
