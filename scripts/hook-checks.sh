#!/bin/sh
# The checks on an export of what a hook is about to let through, with the checkout's own tools first on PATH:
#   hook-checks.sh <checkout> <export folder> <file of changed paths> <bin folder with the uv stand-in> [push <sha>]
# Without `push`, `make checks STAGED=1` (the commit hook under OPS_FULL_HOOK=1). With it, `make checks-push`, whose own
# list decides what runs; a branch cut before that target says so and passes. After it, a changed docs page, the nav or
# the docs path list also runs the docs app's reader-page check when the checkout has the docs app installed. Prints the
# failing output and exits 1.
set -u
# /usr/local/bin/git on this Mac is an Intel build, so a hook it starts runs under Rosetta and the universal Python picks
# its Intel half, which cannot load the arm64 extensions in .venv; the same re-run as scripts/verify-staged.sh.
if [ "$(uname -s)" = Darwin ] && [ "$(uname -m)" = x86_64 ] && [ "$(sysctl -n sysctl.proc_translated 2>/dev/null)" = 1 ] && [ -z "${OPS_GATE_NATIVE:-}" ]; then
  OPS_GATE_NATIVE=1 exec arch -arm64 /bin/sh "$0" "$@"
fi
root=${1:?checkout} export_dir=${2:?export folder} list=${3:?file of changed paths} bin=${4:?bin folder} mode=${5:-} sha=${6:-}
if [ ! -f "$export_dir/make/checks.mk" ]; then
  [ "$mode" != push ] || echo "pre-push: SKIPPED the quick checks: the pushed commit has no make/checks.mk."
  exit 0
fi
# The checks run on the export's own sources first: the shared venv's editable installs read the working tree, where other
# builders' uncommitted files would decide the result. UV_NO_SYNC stops any uv call made from here installing anything.
export UV_NO_SYNC=1
src=$(ls -d "$export_dir"/packages/*/src "$export_dir"/services/*/src 2>/dev/null | tr '\n' ':')
log=$(mktemp "${TMPDIR:-/tmp}/ops-hook-checks.XXXXXX") || exit 1
# Pyright ignores PYTHONPATH and follows the venv's installs to the working tree, and then reads first-party code as a
# library ("x is not exported"). extraPaths come before installs, so the export's copy of the config names its sources.
if [ -f "$export_dir/pyproject.toml" ]; then
  first=$(cd "$export_dir" && ls -d packages/*/src services/*/src 2>/dev/null | sed 's/.*/"&", /' | tr -d '\n')
  if [ -n "$first" ] && ! grep -qF "extraPaths = [$first" "$export_dir/pyproject.toml"; then
    sed -e "s|extraPaths = \[|extraPaths = [$first|" -e "s|{ root = \"\.\" }|{ root = \".\", extraPaths = [$first] }|" \
      "$export_dir/pyproject.toml" >"$log" && cat "$log" >"$export_dir/pyproject.toml"
  fi
fi
trap 'rm -f "$log"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
# `make push` runs git, and so this script, inside a make recipe: the outer make's flags (-i, or a CHECKS= override) would
# otherwise reach the inner make and let a red check pass or narrow the list.
make="env -u MAKEFLAGS -u MFLAGS -u MAKEOVERRIDES -u MAKELEVEL make"
if [ "$mode" = push ]; then
  if ! grep -q CHECKS_PUSH_FILES "$export_dir/scripts/checks_push.py" 2>/dev/null; then
    echo "pre-push: SKIPPED the quick checks: this branch has no make checks-push that reads CHECKS_PUSH_FILES; merge origin/develop."
    exit 0
  fi
  set -- checks-push CHECKS_PUSH_FILES="$list"
else
  set -- checks STAGED=1 STAGED_FILES="$list"
fi
# GIT_DIR lets the history checks read the commits already made, which the export does not have. For a pushed commit it
# is a history folder of the export alone, sharing the checkout's commits and refs, with HEAD and the index at that commit:
# the checkout's HEAD may be another branch.
history=$(git -C "$root" rev-parse --absolute-git-dir)
if [ -n "$sha" ]; then
  common=$(cd "$root" && cd "$(git rev-parse --git-common-dir)" && pwd) || exit 1
  history=$bin/pushed-git
  mkdir -p "$history" && printf '%s\n' "$sha" >"$history/HEAD" && printf '%s\n' "$common" >"$history/commondir" \
    && GIT_DIR=$history git read-tree "$sha" || { echo "pre-push: cannot set up the history of $sha"; exit 1; }
fi
# The tool commands go in the environment so the `make checks` runs that checks-push starts get them too.
if ! PATH="$bin:$root/.venv/bin:$PATH" GIT_DIR="$history" PYTHONPATH="${src}$export_dir/deploy/database:$export_dir" \
  PY="$root/.venv/bin/python" PYRIGHT="$root/.venv/bin/pyright" LINT_IMPORTS="$root/.venv/bin/lint-imports --no-logo" \
  $make -s -C "$export_dir" "$@" >"$log" 2>&1; then
  tail -60 "$log"
  exit 1
fi
if [ "$mode" = push ]; then grep '^checks-push: ran' "$log" || true; fi
# Which paths are reader pages is decided by the one list, config/docs-public-paths.txt (its `page <regex>` lines), not here.
pages="$export_dir/config/docs-public-paths.txt"
if [ "$mode" = push ] && [ -f "$pages" ] && sed -n 's/^page //p' "$pages" | grep -qEf /dev/stdin "$list"; then
  if [ ! -d "$root/node_modules" ] || [ ! -d "$root/apps/docs/node_modules" ]; then
    echo "pre-push: SKIPPED the reader-page check: apps/docs is not installed in this checkout (pnpm install). CI runs it."
    exit 0
  fi
  ln -sfn "$root/node_modules" "$export_dir/node_modules"
  ln -sfn "$root/apps/docs/node_modules" "$export_dir/apps/docs/node_modules"
  if ! (cd "$export_dir/apps/docs" && node scripts/check-public-pages.mjs) >"$log" 2>&1; then
    tail -40 "$log"
    exit 1
  fi
fi
exit 0
