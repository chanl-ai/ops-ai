#!/usr/bin/env bash
# `make lane BRANCH=x`: a worktree for one lane of work, on a new branch off origin/develop, under ops-ai-worktrees beside
# the main checkout. Its dependencies come from scripts/lane-env.sh: node_modules in the worktree, the Python venv
# shared outside every worktree unless the lane changes uv.lock. Nothing is linked from the main checkout. The lane is
# written to <git common dir>/lanes.tsv (time, branch, path), which `git worktree list` cannot tell apart from a review
# or throwaway tree.
#   lane.sh <branch>        create the lane (LANE_NESTED=1 puts it at ops-ai-worktrees/<branch>, where `make wt` looks)
#   lane.sh --install <dir> install a worktree's own environments (verify-staged.sh calls this when .venv is missing)
#   lane.sh --self-test     both, in a throwaway repository (LANE_INSTALL_CMD replaces `make install`)
set -euo pipefail
self="$(cd "$(dirname "$0")" && pwd)/$(basename "$0")"

main_checkout() { git -C "$1" worktree list --porcelain | sed -n '1s/^worktree //p'; }

install_envs() { bash "$(dirname "$self")/lane-env.sh" "$1"; }

create() {
  local branch=$1 main dir
  main=$(main_checkout .)
  dir="${LANE_DIR:-$(dirname "$main")/ops-ai-worktrees}/${LANE_NESTED:+$branch}"
  [ -n "${LANE_NESTED:-}" ] || dir="${LANE_DIR:-$(dirname "$main")/ops-ai-worktrees}/${branch//\//-}"
  [ ! -e "$dir" ] || { echo "lane: $dir exists"; exit 2; }
  [ -n "${LANE_BASE:-}" ] || git -C "$main" fetch -q origin develop
  # --no-track: the branch's upstream is its own name on origin once pushed, never develop.
  git -C "$main" worktree add -q --no-track -b "$branch" "$dir" "${LANE_BASE:-origin/develop}"
  printf '%s\t%s\t%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$branch" "$dir" >> "$(git -C "$main" rev-parse --path-format=absolute --git-common-dir)/lanes.tsv"
  echo "lane: $branch at $(git -C "$dir" rev-parse --short HEAD) in $dir"
  install_envs "$dir"
}

self_test() {
  local tmp fail=0
  tmp=$(mktemp -d); trap 'rm -rf "$tmp"' RETURN
  git init -q "$tmp/main"
  git -C "$tmp/main" -c user.name=t -c user.email=t@t commit -q --allow-empty -m a
  mkdir -p "$tmp/main/.venv/bin" "$tmp/main/node_modules"; : > "$tmp/main/.venv/bin/python"
  echo x > "$tmp/main/uv.lock"; git -C "$tmp/main" add uv.lock; git -C "$tmp/main" -c user.name=t -c user.email=t@t commit -q -m lock
  export LANE_BASE_REF=HEAD LANE_VENV="$tmp/shared-venv"
  export LANE_INSTALL_CMD='mkdir -p node_modules; if [ -n "${UV_PROJECT_ENVIRONMENT:-}" ]; then mkdir -p "$UV_PROJECT_ENVIRONMENT/bin"; else mkdir -p .venv/bin; fi'
  printf '.venv\nnode_modules\n' > "$tmp/main/.git/info/exclude"
  (cd "$tmp/main" && LANE_BASE=HEAD LANE_DIR="$tmp/wt" bash "$self" fix/console-thing >/dev/null)
  local dir="$tmp/wt/fix-console-thing"
  check() { if ! eval "$2"; then echo "lane self-test FAILED: $1"; fail=1; fi; }
  check "the worktree is on the new branch" '[ "$(git -C "$dir" branch --show-current)" = fix/console-thing ]'
  check "the branch has no upstream, so a push cannot go to develop" '! git -C "$dir" rev-parse -q --verify "@{upstream}" >/dev/null 2>&1'
  check "the python environment is the shared one, outside the worktree" '[ -d "$tmp/shared-venv/bin" ] && [ ! -e "$dir/.venv" ]'
  check "node_modules is the worktree's own, not a link" '[ -d "$dir/node_modules" ] && [ ! -L "$dir/node_modules" ]'
  check "the lane is written down" 'grep -q "fix/console-thing	$dir\$" "$tmp/main/.git/lanes.tsv"'
  echo changed >> "$dir/uv.lock"; rm -rf "$tmp/shared-venv"; bash "$self" --install "$dir" >/dev/null
  check "a changed uv.lock gets its own .venv and leaves the shared one alone" '[ -d "$dir/.venv/bin" ] && [ ! -e "$tmp/shared-venv" ]'
  (cd "$tmp/main" && LANE_NESTED=1 LANE_BASE=HEAD LANE_DIR="$tmp/wt" bash "$self" feat/nested-thing >/dev/null)
  check "LANE_NESTED puts the lane at <dir>/<branch>" '[ "$(git -C "$tmp/wt/feat/nested-thing" branch --show-current)" = feat/nested-thing ]'
  check "an existing lane is refused" '! (cd "$tmp/main" && LANE_BASE=HEAD LANE_DIR="$tmp/wt" bash "$self" fix/console-thing >/dev/null 2>&1)'
  [ "$fail" -eq 0 ] && echo "lane self-test: 8 cases passed"
  return "$fail"
}

case "${1:-}" in
  --self-test) self_test ;;
  --install) install_envs "${2:?usage: lane.sh --install <worktree>}" ;;
  "" | -*) echo "usage: lane.sh <branch> | --install <worktree> | --self-test"; exit 2 ;;
  *) create "$1" ;;
esac
