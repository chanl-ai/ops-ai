#!/usr/bin/env bash
# The dependencies of one lane worktree. Python: lanes share one venv outside every worktree (LANE_VENV, default
# ~/.cache/ops-ai/lane-venv) through UV_PROJECT_ENVIRONMENT, so a lane costs no second install. The shared venv holds
# third-party packages only (uv sync --no-install-workspace); each lane's own package and service src folders come
# first on PYTHONPATH, so a lane imports its own sources whichever lane synced last, and UV_NO_SYNC=1 stops a later
# `uv run` from installing workspace members into it. A lane whose uv.lock
# differs from origin/develop's has its own .venv in the worktree, because the shared one is synced from develop's lock.
# node_modules: always the worktree's own; a symlinked pnpm node_modules corrupts the other tree.
#   lane-env.sh <dir>              `make install` in <dir> with that choice (LANE_INSTALL_CMD replaces it, for tests)
#   lane-env.sh --print-env <dir>  UV_PROJECT_ENVIRONMENT, PYTHONPATH and UV_NO_SYNC lines when the lane uses the shared
#                                  venv, nothing when it has its own
set -euo pipefail
unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_COMMON_DIR
mode=install
if [ "${1:-}" = "--print-env" ]; then mode=print; shift; fi
dir=$(cd "${1:?usage: lane-env.sh [--print-env] <worktree>}" && pwd -P)
shared="${LANE_VENV:-$HOME/.cache/ops-ai/lane-venv}"
ref="${LANE_BASE_REF:-origin/develop}"

if git -C "$dir" show "$ref:uv.lock" 2>/dev/null | cmp -s - "$dir/uv.lock"; then use=shared; else use=own; fi
srcpath=""
for d in "$dir"/packages/*/src "$dir"/services/*/src "$dir"/sdk/python/src; do [ -d "$d" ] && srcpath="$srcpath${srcpath:+:}$d"; done
if [ "$mode" = print ]; then
  if [ "$use" = shared ]; then
    echo "UV_PROJECT_ENVIRONMENT=$shared"; echo "PYTHONPATH=$srcpath"; echo "UV_NO_SYNC=1"
  fi
  exit 0
fi
if [ "$use" = shared ]; then
  export UV_PROJECT_ENVIRONMENT="$shared" PYTHONPATH="$srcpath${PYTHONPATH:+:$PYTHONPATH}" UV_SYNC_FLAGS=--no-install-workspace
  echo "lane: python environment is the shared venv $shared (uv.lock matches $ref), third-party packages only; this lane imports its own sources through PYTHONPATH"
else
  unset UV_PROJECT_ENVIRONMENT
  echo "lane: uv.lock differs from $ref; python environment is its own $dir/.venv"
fi
echo "lane: node_modules is installed in $dir (never linked)"
if [ -n "${LANE_INSTALL_CMD:-}" ]; then (cd "$dir" && eval "$LANE_INSTALL_CMD"); else make -s -C "$dir" install; fi
