#!/usr/bin/env bash
# The dependencies of one lane worktree. Python: lanes share one venv outside every worktree (LANE_VENV, default
# ~/.cache/ops-ai/lane-venv) through UV_PROJECT_ENVIRONMENT, so a lane costs no second install; a lane whose uv.lock
# differs from origin/develop's has its own .venv in the worktree, because the shared one is synced from develop's lock.
# node_modules: always the worktree's own; a symlinked pnpm node_modules corrupts the other tree.
#   lane-env.sh <dir>              `make install` in <dir> with that choice (LANE_INSTALL_CMD replaces it, for tests)
#   lane-env.sh --print-env <dir>  UV_PROJECT_ENVIRONMENT=<shared venv> when the lane uses it, nothing when it has its own
set -euo pipefail
unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_COMMON_DIR
mode=install
if [ "${1:-}" = "--print-env" ]; then mode=print; shift; fi
dir=$(cd "${1:?usage: lane-env.sh [--print-env] <worktree>}" && pwd -P)
shared="${LANE_VENV:-$HOME/.cache/ops-ai/lane-venv}"
ref="${LANE_BASE_REF:-origin/develop}"

if git -C "$dir" show "$ref:uv.lock" 2>/dev/null | cmp -s - "$dir/uv.lock"; then use=shared; else use=own; fi
if [ "$mode" = print ]; then
  [ "$use" = shared ] && echo "UV_PROJECT_ENVIRONMENT=$shared"
  exit 0
fi
if [ "$use" = shared ]; then
  export UV_PROJECT_ENVIRONMENT="$shared"
  echo "lane: python environment is the shared venv $shared (uv.lock matches $ref)"
else
  unset UV_PROJECT_ENVIRONMENT
  echo "lane: uv.lock differs from $ref; python environment is its own $dir/.venv"
fi
echo "lane: node_modules is installed in $dir (never linked)"
if [ -n "${LANE_INSTALL_CMD:-}" ]; then (cd "$dir" && eval "$LANE_INSTALL_CMD"); else make -s -C "$dir" install; fi
