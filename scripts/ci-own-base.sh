#!/usr/bin/env bash
# Prints the commit a change's own diff starts from: ci-own-base.sh <base sha>
#
# On a pull_request run HEAD is GitHub's test merge: its second parent is the PR head and its first is develop's tip
# when that merge was made. github.event.pull_request.base.sha stays fixed across a rerun while a rerun checks out a
# newer merge, so merge-base(base.sha, HEAD) puts everything develop changed since then in the diff as the PR's own,
# which lifts the quarantine of a use case the PR never touched. The first parent is the develop side of the checked-out
# merge, so first-parent..HEAD is exactly what the PR adds (merge-base of the two parents would be the fork point, and
# fork..HEAD would carry develop's own edits back in). Any other event (merge group, push, local run) has no single PR
# head, so it keeps merge-base(<base sha>, HEAD); a merge group's diff is the whole group.
set -euo pipefail
base=${1:?usage: ci-own-base.sh <base sha>}
if [ "${GITHUB_EVENT_NAME:-}" = pull_request ] && git rev-parse -q --verify HEAD^2 >/dev/null 2>&1; then
  git rev-parse HEAD^1
else
  git merge-base "$base" HEAD
fi
