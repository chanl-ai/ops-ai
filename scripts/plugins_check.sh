#!/usr/bin/env bash
# Says so when the plugins folder the stack reads differs from what deploy/plugins.json pins (outside plugins only;
# the built-in ones load from builtin-plugins/ with no step), and names each folder there that replaces a built-in
# plugin, which then runs that copy instead. Warns only: a stack with a plugin missing still starts, but that plugin's
# tools and source kinds are absent from it with no other sign, which is what these lines are for.
#
#   scripts/plugins_check.sh <plugins-dir>
set -uo pipefail

root=$(cd "$(dirname "$0")/.." && pwd)
dir=${1:?usage: plugins_check.sh <plugins-dir>}
cd "$root"
# The version: line of the first manifest that exists, empty when none has one.
version_of() { cat "$@" 2>/dev/null | sed -n 's/^version:[[:space:]]*["'\'']\{0,1\}\([0-9][0-9A-Za-z.+-]*\).*/\1/p' | head -1; }
for f in "$dir"/*/; do
  [ -d "$f" ] || continue
  pkg=$(basename "$f")
  [ -f "$f/plugin.yaml" ] || { for m in "$f"src/*/plugin.yaml; do [ -f "$m" ] && pkg=$(basename "$(dirname "$m")"); done; }
  if [ -d "builtin-plugins/$pkg" ]; then
    mine=$(version_of "$f"plugin.yaml "$f"src/*/plugin.yaml)
    ours=$(version_of "builtin-plugins/$pkg/plugin.yaml")
    says="replaces the built-in $pkg"
    if [ -n "$mine" ] && [ "$mine" != "$ours" ] && [ "$(printf '%s\n%s\n' "$mine" "$ours" | sort -V | head -1)" = "$mine" ]; then
      says="(version $mine) is OLDER than the built-in $pkg ($ours) and replaces it"
    fi
    echo "plugins: $f $says; remove it (or make plugins-sync) to run the built-in one"
  fi
done
out=$(uv run --quiet python deploy/images/bake_plugins.py --check "$dir" 2>&1)
rc=$?
if [ "$rc" -eq 0 ]; then
  echo "plugins: $dir matches deploy/plugins.json"
  exit 0
fi
echo "plugins: WARNING $dir differs from deploy/plugins.json, so some plugins' tools and source kinds will be missing:"
echo "$out" | sed 's/^/  /'
echo "plugins: fix with: make plugins-sync   (then make restart)"
exit 0
