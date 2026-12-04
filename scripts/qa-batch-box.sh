#!/usr/bin/env bash
# The box's half of `make qa-batch` (scripts/qa_batch.py). scripts/sprite-lane.sh pipes this file into the box:
#   qa-batch-box.sh busy                          prints `busy: <why>` or `free`
#   qa-batch-box.sh up <tag> <pr>:<sha> ...       fetches develop and each pull request's head, makes the local branches
#                                                 qa-batch/<tag>/develop, /pr-<n> and /evidence (develop with every head
#                                                 merged on it, one by one), and prints one line per fact:
#                                                 base <sha> | head <n> <sha> | moved <n> <sha> | merged <n> | conflict <n> | evidence <sha>
#   qa-batch-box.sh down <tag>                    deletes those branches and the temporary worktree
# Every branch stays in the box's clone. Nothing here pushes, and the branch names are never given to git as a remote
# ref: a push would start CI on the evidence and could open a pull request.
# A head that moved since the batch listed it (the fetched sha does not start with the sha given) is not merged: a PR's
# verdict must be for the head the comment names.
set -euo pipefail

REPO=${QA_REPO:-$HOME/ops-ai}
WT=${QA_WT:-$HOME/qa-batch-wt}
LOCK=${QA_LOCK:-$HOME/qa-batch.lock}
cd "$REPO"
git_m() { git -c user.name=qa-batch -c user.email=qa-batch@localhost "$@"; }

cmd=${1:?usage: qa-batch-box.sh busy | up <tag> <pr>:<sha>... | down <tag>}
shift

case "$cmd" in
  busy)
    if [ -e "$LOCK" ]; then echo "busy: qa batch $(cat "$LOCK") holds the box"; exit 0; fi
    if pgrep -f 'usecase\.mjs|ci_usecases\.py|usecase_batch\.py' >/dev/null 2>&1; then echo "busy: use cases are running"; exit 0; fi
    echo free
    ;;
  up)
    tag=${1:?tag}; shift
    [ ! -e "$LOCK" ] || { echo "busy: qa batch $(cat "$LOCK") holds the box" >&2; exit 3; }
    echo "$tag" >"$LOCK"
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
  *)
    echo "usage: qa-batch-box.sh busy | up <tag> <pr>:<sha>... | down <tag>" >&2
    exit 2
    ;;
esac
