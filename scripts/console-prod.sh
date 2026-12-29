#!/usr/bin/env bash
# Serves the console from a production build (OPS_CONSOLE_MODE=prod, used on cloud boxes). next dev's HMR websocket
# cannot pass the box's proxy, and the page then reloads itself in a loop.
# NEXT_PUBLIC_* values are fixed at build time, so the build runs under the server's own environment and repeats only
# when the commit, those values or the content of the console's uncommitted files changes.
#   scripts/console-prod.sh <port>
set -euo pipefail
# A shell opened by `make restart` on a box lacks the pnpm shim box-setup.sh puts in ~/box/bin.
[ -d "$HOME/box/bin" ] && PATH="$HOME/box/bin:$PATH"
port=${1:?usage: console-prod.sh <port>}
stamp_file=apps/console/.next/.ops-built
# What is in the changed and new files, not their names alone: a second edit to a file leaves the names as they were.
uncommitted() {
  git diff --binary --no-color --no-ext-diff --no-textconv HEAD -- apps/console packages
  # The names too: a link to nowhere has no content to read.
  git ls-files -z --others --exclude-standard -- apps/console packages
  git ls-files -z --others --exclude-standard -- apps/console packages | xargs -0 cksum 2>/dev/null || :
}
stamp=$({ git rev-parse HEAD; env | grep '^NEXT_PUBLIC_' | sort; uncommitted; } | cksum)
if [ "$(cat "$stamp_file" 2>/dev/null)" != "$stamp" ]; then
  rm -f "$stamp_file"
  pnpm --filter @ops-ai/console exec next build
  echo "$stamp" >"$stamp_file"
fi
exec pnpm --filter @ops-ai/console exec next start -p "$port"
