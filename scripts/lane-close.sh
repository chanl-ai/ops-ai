#!/usr/bin/env bash
# `make lane-close BRANCH=<b>`: the builder's last step once its pull request merged. It removes the tree that holds
# BRANCH, deletes the local branch when git calls it merged, and drops the tree's rows from <git common dir>/lanes.tsv.
# It refuses, changing nothing, when the tree:
#   - is the main checkout, or no tree holds BRANCH;
#   - has an uncommitted or untracked file (git status --porcelain);
#   - has a commit on no remote whose change is not on origin/develop either (a squash merge leaves the branch's own
#     commits on no remote once GitHub deletes the branch, so a commit counts as saved when origin/develop already holds
#     the same content for every file the branch changed);
#   - has a process running in it, or a live stack service started from it (lane.sh's running_in).
# Ignored files (.logs, .data, .env) go with the tree, so they are listed before it is removed. Removal is
# `git worktree remove` without --force, and the branch is deleted with -d only: an unmerged local branch stays.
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

dirty=$(git -C "$tree" status --porcelain)
[ -z "$dirty" ] || { echo "$dirty" | sed 's/^/  /' >&2; refuse "$tree has uncommitted or untracked files (above); commit and push them, or delete them"; }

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

busy=$(running_in "$tree") || true
[ -z "$busy" ] || { echo "$busy" | sed 's/^/  /' >&2; refuse "this runs in $tree (above); stop it (make wt-stop BRANCH=$branch for a preview)"; }

ignored=$(git -C "$tree" status --porcelain --ignored | sed -n 's/^!! //p')
if [ -n "$ignored" ]; then
  echo "lane-close: these ignored files go with the tree:"; echo "$ignored" | head -20 | sed 's/^/  /'
  [ "$(echo "$ignored" | wc -l)" -le 20 ] || echo "  and $(($(echo "$ignored" | wc -l) - 20)) more"
fi
# `git worktree remove` refuses a tree that holds an untracked file; ignored files are removed with it.
git -C "$main" worktree remove "$tree"
echo "lane-close: removed $tree"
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
