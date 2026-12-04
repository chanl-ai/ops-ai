#!/usr/bin/env bash
# `make lane BRANCH=x`: a worktree for one lane of work, on a new branch off origin/develop, under ops-ai-worktrees beside
# the main checkout. The main checkout's .venv and node_modules are linked in (a second install costs minutes and
# gigabytes), and the lane is written to <git common dir>/lanes.tsv (time, branch, path), which `git worktree list` cannot
# tell apart from a review or throwaway tree.
#   lane.sh <branch>        create the lane
#   lane.sh --card <id> <branch>  create the lane and link the branch to its card; --set-card <branch> <id> links an existing branch
#   lane.sh --link <dir>    link the main checkout's environments into an existing worktree (verify-staged.sh calls
#                           this when a worktree has no .venv)
#   lane.sh --self-test     both, in a throwaway repository
# The linked .venv's editable installs import the main checkout's sources: a test of a changed package reads the lane's
# code only with PYTHONPATH set to it (the commit hook does this), or after `uv sync` in the lane.
# Each node_modules folder is the lane's own: one link per package into the main checkout's folder, except a workspace
# package (a relative link that leaves node_modules, such as @ops-ai/usecase-runner or @chanl-ai/ops-ai), which keeps
# its relative target and so resolves to the lane's own copy. Dot entries (.pnpm, .modules.yaml) are not linked, and
# .bin is copied, so a pnpm install in a lane writes only the lane's folders and never the main checkout's.
set -euo pipefail
self="$(cd "$(dirname "$0")" && pwd)/$(basename "$0")"
MODULES="node_modules apps/console/node_modules apps/embed/node_modules packages/usecase-runner/node_modules sdk/typescript/node_modules"

main_checkout() { git -C "$1" worktree list --porcelain | sed -n '1s/^worktree //p'; }

# One entry of a main node_modules folder ($1) as a link at $2: a relative link that leaves the folder for a source
# folder of the repository is a workspace package and keeps its target; anything else links to the main checkout's.
link_entry() {
  local target
  target=$(readlink "$1" || true)
  case "$target" in
    ../*node_modules/.pnpm/* | ../*/node_modules/*) ln -s "$1" "$2" ;;
    ../*) ln -s "$target" "$2" ;;
    *) ln -s "$1" "$2" ;;
  esac
}

# A lane's own node_modules folder ($2) built from the main checkout's ($1).
link_modules() {
  local src=$1 dst=$2 dep sub
  mkdir "$dst"
  [ ! -d "$src/.bin" ] || cp -RP "$src/.bin" "$dst/.bin"
  for dep in "$src"/*; do
    [ -e "$dep" ] || [ -L "$dep" ] || continue
    if [ "${dep##*/}" != "${dep##*/@}" ] && [ -d "$dep" ] && [ ! -L "$dep" ]; then
      mkdir "$dst/${dep##*/}"
      for sub in "$dep"/*; do
        [ -e "$sub" ] || [ -L "$sub" ] || continue
        link_entry "$sub" "$dst/${dep##*/}/${sub##*/}"
      done
    else
      link_entry "$dep" "$dst/${dep##*/}"
    fi
  done
}

link_envs() {
  local dir=$1 main dep
  main=$(main_checkout "$dir")
  [ "$main" != "$(cd "$dir" && pwd -P)" ] || return 0
  if [ -e "$main/.venv" ] && [ ! -e "$dir/.venv" ]; then
    ln -s "$main/.venv" "$dir/.venv"
    echo "lane: linked .venv from $main"
  fi
  for dep in $MODULES; do
    if [ -d "$main/$dep" ] && [ ! -e "$dir/$dep" ] && [ -d "$dir/$(dirname "$dep")" ]; then
      link_modules "$main/$dep" "$dir/$dep"
      echo "lane: $dep links into $main, workspace packages to this lane's"
    fi
  done
}

create() {
  local branch=$1 main dir
  main=$(main_checkout .)
  dir="${LANE_DIR:-$(dirname "$main")/ops-ai-worktrees}/${branch//\//-}"
  [ ! -e "$dir" ] || { echo "lane: $dir exists"; exit 2; }
  [ -n "${LANE_BASE:-}" ] || git -C "$main" fetch -q origin develop
  # --no-track: the branch's upstream is its own name on origin once pushed, never develop.
  git -C "$main" worktree add -q --no-track -b "$branch" "$dir" "${LANE_BASE:-origin/develop}"
  link_envs "$dir"
  printf '%s\t%s\t%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$branch" "$dir" >> "$(git -C "$main" rev-parse --path-format=absolute --git-common-dir)/lanes.tsv"
  echo "lane: $branch at $(git -C "$dir" rev-parse --short HEAD) in $dir"
}

self_test() {
  local tmp fail=0
  tmp=$(mktemp -d); trap 'rm -rf "$tmp"' RETURN
  git init -q "$tmp/main"
  git -C "$tmp/main" -c user.name=t -c user.email=t@t commit -q --allow-empty -m a
  local m="$tmp/main"
  mkdir -p "$m/.venv/bin" "$m/node_modules/@ops-ai" "$m/node_modules/.pnpm/left-pad@1/node_modules/left-pad" "$m/node_modules/.bin" \
    "$m/packages/usecase-runner" "$m/sdk/typescript" "$m/apps/console/node_modules/@chanl-ai"
  : > "$m/.venv/bin/python"; : > "$m/packages/usecase-runner/package.json"; : > "$m/sdk/typescript/package.json"
  : > "$m/apps/console/package.json"; printf '.venv\nnode_modules\n' > "$m/.git/info/exclude"
  echo main > "$m/node_modules/.modules.yaml"; : > "$m/node_modules/.bin/tsc"
  ln -s .pnpm/left-pad@1/node_modules/left-pad "$m/node_modules/left-pad"
  ln -s ../../packages/usecase-runner "$m/node_modules/@ops-ai/usecase-runner"
  ln -s ../../../../sdk/typescript "$m/apps/console/node_modules/@chanl-ai/ops-ai"
  git -C "$m" add packages sdk apps/console/package.json && git -C "$m" -c user.name=t -c user.email=t@t commit -q -m packages
  (cd "$tmp/main" && LANE_BASE=HEAD LANE_DIR="$tmp/wt" bash "$self" fix/console-thing >/dev/null)
  local dir="$tmp/wt/fix-console-thing"
  check() { if ! eval "$2"; then echo "lane self-test FAILED: $1"; fail=1; fi; }
  check "the worktree is on the new branch" '[ "$(git -C "$dir" branch --show-current)" = fix/console-thing ]'
  check "the branch has no upstream, so a push cannot go to develop" '! git -C "$dir" rev-parse -q --verify "@{upstream}" >/dev/null 2>&1'
  check ".venv is linked to the main checkout's" '[ -L "$dir/.venv" ] && [ -e "$dir/.venv/bin/python" ]'
  check "node_modules is the lane's own folder of links" '[ -d "$dir/node_modules" ] && [ ! -L "$dir/node_modules" ] && [ -L "$dir/node_modules/left-pad" ] && [ -e "$dir/node_modules/left-pad" ]'
  check "the workspace package resolves to the lane's copy" '[ "$(cd "$dir/node_modules/@ops-ai/usecase-runner" && pwd -P)" = "$(cd "$dir/packages/usecase-runner" && pwd -P)" ]'
  check "a nested workspace link (the console's SDK) resolves to the lane's copy" '[ "$(cd "$dir/apps/console/node_modules/@chanl-ai/ops-ai" && pwd -P)" = "$(cd "$dir/sdk/typescript" && pwd -P)" ]'
  check "pnpm's own files are not shared" '[ ! -e "$dir/node_modules/.pnpm" ] && [ ! -e "$dir/node_modules/.modules.yaml" ] && [ -f "$dir/node_modules/.bin/tsc" ] && [ ! -L "$dir/node_modules/.bin" ]'
  echo lane > "$dir/node_modules/.modules.yaml"; echo lane > "$dir/node_modules/.bin/tsc"
  check "a write in the lane leaves the main checkout's files alone" '[ "$(cat "$m/node_modules/.modules.yaml")" = main ] && [ ! -s "$m/node_modules/.bin/tsc" ]'
  check "the links are not seen as changes" '[ -z "$(git -C "$dir" status --porcelain)" ]'
  check "the lane is written down" 'grep -q "fix/console-thing	$dir\$" "$tmp/main/.git/lanes.tsv"'
  rm "$dir/.venv"; bash "$self" --link "$dir" >/dev/null
  check "--link restores a missing .venv" '[ -L "$dir/.venv" ]'
  check "an existing lane is refused" '! (cd "$tmp/main" && LANE_BASE=HEAD LANE_DIR="$tmp/wt" bash "$self" fix/console-thing >/dev/null 2>&1)'
  [ "$fail" -eq 0 ] && echo "lane self-test: 12 cases passed"
  return "$fail"
}

case "${1:-}" in
  --self-test) self_test ;;
  --link) link_envs "${2:?usage: lane.sh --link <worktree>}" ;;
  # The card behind a branch (git config branch.<branch>.card, in the clone only): scripts/push_gate.py reads it, so a
  # push needs the card's approved plan and review and no card id reaches a branch name or a pull request.
  --set-card) git config "branch.${2:?usage: lane.sh --set-card <branch> <card id>}.card" "${3:?usage: lane.sh --set-card <branch> <card id>}" ;;
  --card)
    card=${2:?usage: lane.sh --card <card id> <branch>}
    create "${3:?usage: lane.sh --card <card id> <branch>}"
    git config "branch.$3.card" "$card"
    ;;
  "" | -*) echo "usage: lane.sh [--card <id>] <branch> | --set-card <branch> <id> | --link <worktree> | --self-test"; exit 2 ;;
  *) create "$1" ;;
esac
