#!/bin/sh
# hook-uv-shim.sh <dir>: writes <dir>/uv, the stand-in a git hook puts first on PATH. `uv run <command>` becomes a plain
# exec of <command>, found on the PATH the hook sets (the checkout's .venv/bin); any other uv command goes to the real
# uv. A worktree's .venv is a link to the main checkout's, so a real `uv run` there syncs every workspace member into
# that shared environment, pointing its editable installs at the worktree; the main checkout's imports and every other
# lane's tests then read the wrong sources. Both hooks that run uv-based tools call this one script
# (scripts/verify-staged.sh, .githooks/pre-push). The shim passes no flags: `uv run --quiet ruff` would exec `--quiet`.
set -eu
dir=${1:?usage: hook-uv-shim.sh <dir>}
real_uv="$(command -v uv || echo uv)"
mkdir -p "$dir"
printf '#!/bin/sh\nif [ "$1" = run ]; then shift; exec "$@"; fi\nexec "%s" "$@"\n' "$real_uv" > "$dir/uv"
chmod +x "$dir/uv"
