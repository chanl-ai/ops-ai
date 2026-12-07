#!/usr/bin/env bash
# Validates a Caddyfile with the Caddy the staging image runs, so a config Caddy refuses fails here and not on a
# replaced machine (a refused Caddyfile stops the proxy and every route with it). Uses caddy on PATH when it is the
# image's version, else the image's pinned caddy under docker.
#   check_caddyfile.sh [file]     default deploy/fly/Caddyfile
#   check_caddyfile.sh --self-test   proves a two-path handle line is refused and the committed file passes
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
pin=$(sed -n 's/^FROM \${IMAGE_REGISTRY}\(caddy:[^ ]*\) AS caddy-image$/\1/p' "$here/Dockerfile")
[ -n "$pin" ] || { echo "check_caddyfile: no caddy-image line in deploy/fly/Dockerfile"; exit 2; }
want=${pin#caddy:}; want=${want%%@*}

validate() {
  local file dir
  file=$(cd "$(dirname "$1")" && pwd)/$(basename "$1")
  dir=$(dirname "$file")
  if command -v caddy >/dev/null && caddy version | grep -q "^v$want "; then
    caddy validate --config "$file" --adapter caddyfile 2>&1 | grep -v '"level":"info"'
  else
    docker run --rm -v "$dir:/cfg:ro" "$pin" caddy validate --config "/cfg/$(basename "$file")" --adapter caddyfile 2>&1 \
      | grep -v '"level":"info"'
  fi
}

if [ "${1:-}" = --self-test ]; then
  tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
  sed 's#^\(\t*\)handle @risklab {#\1handle /risk-lab /risk-lab/* {#' "$here/Caddyfile" > "$tmp/Caddyfile"
  grep -q 'handle /risk-lab /risk-lab/\* {' "$tmp/Caddyfile" || { echo "self-test: could not plant the bad line"; exit 1; }
  if validate "$tmp/Caddyfile" >/dev/null; then echo "self-test: a two-path handle line passed"; exit 1; fi
  validate "$here/Caddyfile" >/dev/null || { echo "self-test: the committed Caddyfile failed"; exit 1; }
  echo "check_caddyfile self-test: ok"; exit 0
fi

file=${1:-$here/Caddyfile}
if ! out=$(validate "$file"); then
  printf '%s\n' "$out" | tail -3
  echo "check_caddyfile: $file is refused by caddy $want; staging would lose its proxy"; exit 1
fi
echo "check_caddyfile: $(basename "$file") valid (caddy $want)"
