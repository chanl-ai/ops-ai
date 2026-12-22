#!/bin/sh
# `make checks STAGED=1` on an export of what a hook is about to let through, with the checkout's own tools first on PATH:
#   hook-checks.sh <checkout> <export folder> <file of changed paths> <bin folder with the uv stand-in> [check names]
# With no name it runs the whole list (the commit hook under OPS_FULL_HOOK=1); with names it runs only those, which is how the
# push hook runs the checks that fail most pull requests after a long CI wait. A name the export's list lacks (a branch cut
# before the check was added) is dropped. With names, a changed docs page, the nav or the docs path list also runs the docs
# app's reader-page check when the checkout has the docs app installed. Prints the failing output and exits 1.
set -u
# /usr/local/bin/git on this Mac is an Intel build, so a hook it starts runs under Rosetta and the universal Python picks
# its Intel half, which cannot load the arm64 extensions in .venv; the same re-run as scripts/verify-staged.sh.
if [ "$(uname -s)" = Darwin ] && [ "$(uname -m)" = x86_64 ] && [ "$(sysctl -n sysctl.proc_translated 2>/dev/null)" = 1 ] && [ -z "${OPS_GATE_NATIVE:-}" ]; then
  OPS_GATE_NATIVE=1 exec arch -arm64 /bin/sh "$0" "$@"
fi
root=${1:?checkout} export_dir=${2:?export folder} list=${3:?file of changed paths} bin=${4:?bin folder}
shift 4
[ -f "$export_dir/make/checks.mk" ] || exit 0
# The checks run on the export's own sources first: the shared venv's editable installs read the working tree, where other
# builders' uncommitted files would decide the result. UV_NO_SYNC stops any uv call made from here installing anything.
export UV_NO_SYNC=1
src=$(ls -d "$export_dir"/packages/*/src "$export_dir"/services/*/src 2>/dev/null | tr '\n' ':')
log=$(mktemp "${TMPDIR:-/tmp}/ops-hook-checks.XXXXXX") || exit 1
trap 'rm -f "$log"' EXIT
# `make push` runs git, and so this script, inside a make recipe: the outer make's flags (-i, or a CHECKS= override) would
# otherwise reach the inner make and let a red check pass or narrow the list.
make="env -u MAKEFLAGS -u MFLAGS -u MAKEOVERRIDES -u MAKELEVEL make"
names=
if [ $# -gt 0 ]; then
  listed=$($make -s -C "$export_dir" checks-list 2>/dev/null | cut -f1)
  for n in "$@"; do if printf '%s\n' "$listed" | grep -qx "$n"; then names="$names $n"; fi; done
  [ -n "$names" ] || exit 0
fi
set -- STAGED=1 STAGED_FILES="$list" PY="$root/.venv/bin/python" PYRIGHT="$root/.venv/bin/pyright" \
  LINT_IMPORTS="$root/.venv/bin/lint-imports --no-logo"
if [ -n "$names" ]; then set -- "$@" "CHECKS=$names"; fi
# GIT_DIR lets the history checks read the commits already made, which the export does not have.
if ! PATH="$bin:$root/.venv/bin:$PATH" GIT_DIR="$(git -C "$root" rev-parse --absolute-git-dir)" PYTHONPATH="${src}$export_dir/deploy/database:$export_dir" \
  $make -s -C "$export_dir" checks "$@" >"$log" 2>&1; then
  tail -60 "$log"
  exit 1
fi
# Which paths are reader pages is decided by the one list, config/docs-public-paths.txt (its `page <regex>` lines), not here.
pages="$export_dir/config/docs-public-paths.txt"
if [ -n "$names" ] && [ -f "$pages" ] && sed -n 's/^page //p' "$pages" | grep -qEf /dev/stdin "$list" \
  && [ -d "$root/node_modules" ] && [ -d "$root/apps/docs/node_modules" ]; then
  ln -sfn "$root/node_modules" "$export_dir/node_modules"
  ln -sfn "$root/apps/docs/node_modules" "$export_dir/apps/docs/node_modules"
  if ! (cd "$export_dir/apps/docs" && node scripts/check-public-pages.mjs) >"$log" 2>&1; then
    tail -40 "$log"
    exit 1
  fi
fi
exit 0
