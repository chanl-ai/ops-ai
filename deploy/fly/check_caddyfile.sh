#!/usr/bin/env bash
# Validates a Caddyfile with the Caddy the staging image runs, so a config Caddy refuses fails here and not on a
# replaced machine (a refused Caddyfile stops the proxy and every route with it). Uses caddy on PATH when it is the
# image's version, else the image's pinned caddy under docker. The file is checked twice: as the proxy image runs it
# (no extra routes) and as the staging machine runs it, with OPS_PROXY_LAB_ROUTES and OPS_PROXY_GATEWAY_ROUTES naming
# risk-lab.caddy and model-gateway.caddy beside it (the gateway's account is set to a stand-in).
#   check_caddyfile.sh [file]     default deploy/fly/Caddyfile
#   check_caddyfile.sh --self-test   proves a two-path handle line is refused, the committed files pass, and /risk-lab
#                                    and the model gateway's completions route are present only when their variables
#                                    are set
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
pin=$(sed -n 's/^FROM \${IMAGE_REGISTRY}\(caddy:[^ ]*\) AS caddy-image$/\1/p' "$here/Dockerfile")
[ -n "$pin" ] || { echo "check_caddyfile: no caddy-image line in deploy/fly/Dockerfile"; exit 2; }
want=${pin#caddy:}; want=${want%%@*}

# caddy_on <validate|adapt> <file> <routes: 0|1>; with 1, the risk-lab.caddy and model-gateway.caddy next to the file
# are imported, as env.sh does on the staging machine.
caddy_on() {
  local verb=$1 file dir routes=$3
  file=$(cd "$(dirname "$2")" && pwd)/$(basename "$2")
  dir=$(dirname "$file")
  if command -v caddy >/dev/null && caddy version | grep -q "^v$want "; then
    if [ "$routes" = 1 ]; then
      OPS_PROXY_LAB_ROUTES="$dir/risk-lab.caddy" OPS_PROXY_GATEWAY_ROUTES="$dir/model-gateway.caddy" \
        OPS_GATEWAY_ACCOUNT=gateway-check caddy "$verb" --config "$file" --adapter caddyfile 2>&1
    else
      env -u OPS_PROXY_LAB_ROUTES -u OPS_PROXY_GATEWAY_ROUTES -u OPS_GATEWAY_ACCOUNT \
        caddy "$verb" --config "$file" --adapter caddyfile 2>&1
    fi
  else
    local envs=()
    [ "$routes" = 1 ] && envs=(-e OPS_PROXY_LAB_ROUTES=/cfg/risk-lab.caddy -e OPS_PROXY_GATEWAY_ROUTES=/cfg/model-gateway.caddy
      -e OPS_GATEWAY_ACCOUNT=gateway-check)
    docker run --rm ${envs[@]+"${envs[@]}"} -v "$dir:/cfg:ro" "$pin" caddy "$verb" --config "/cfg/$(basename "$file")" \
      --adapter caddyfile 2>&1
  fi
}
validate() { caddy_on validate "$1" "$2" | grep -v '"level":"info"'; }
# Exit 0 when the adapted config sends some request to the lab's port.
routes_lab() { caddy_on adapt "$1" "$2" | grep -q '8790'; }
# Exit 0 when the adapted config routes the model gateway's completions path.
routes_gateway() { caddy_on adapt "$1" "$2" | grep -q 'chat/completions'; }

if [ "${1:-}" = --self-test ]; then
  tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
  cp "$here/Caddyfile" "$tmp/Caddyfile"
  sed 's#^\(\t*\)handle @risklab {#\1handle /risk-lab /risk-lab/* {#' "$here/risk-lab.caddy" > "$tmp/risk-lab.caddy"
  grep -q 'handle /risk-lab /risk-lab/\* {' "$tmp/risk-lab.caddy" || { echo "self-test: could not plant the bad line"; exit 1; }
  if validate "$tmp/Caddyfile" 1 >/dev/null; then echo "self-test: a two-path handle line passed"; exit 1; fi
  validate "$here/Caddyfile" 0 >/dev/null || { echo "self-test: the committed Caddyfile failed without lab routes"; exit 1; }
  validate "$here/Caddyfile" 1 >/dev/null || { echo "self-test: the committed Caddyfile failed with lab routes"; exit 1; }
  if routes_lab "$here/Caddyfile" 0; then echo "self-test: /risk-lab is routed with OPS_PROXY_LAB_ROUTES unset"; exit 1; fi
  routes_lab "$here/Caddyfile" 1 || { echo "self-test: /risk-lab is not routed with OPS_PROXY_LAB_ROUTES set"; exit 1; }
  if routes_gateway "$here/Caddyfile" 0; then echo "self-test: completions are routed with OPS_PROXY_GATEWAY_ROUTES unset"; exit 1; fi
  routes_gateway "$here/Caddyfile" 1 || { echo "self-test: completions are not routed with OPS_PROXY_GATEWAY_ROUTES set"; exit 1; }
  echo "check_caddyfile self-test: ok"; exit 0
fi

file=${1:-$here/Caddyfile}
for routes in 0 1; do
  if ! out=$(validate "$file" "$routes"); then
    printf '%s\n' "$out" | tail -3
    echo "check_caddyfile: $file (extra routes $routes) is refused by caddy $want; staging would lose its proxy"; exit 1
  fi
done
echo "check_caddyfile: $(basename "$file") valid with and without the lab and gateway routes (caddy $want)"
