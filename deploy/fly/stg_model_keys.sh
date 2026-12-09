#!/bin/sh
# make stg-model-keys: gives staging's services model keys models-service knows. Rebuilding models-service's database
# drops every issued key while the Fly secrets stay, so chat, knowledge embedding and document reads answer 401
# invalid_key although every process is up. It
#   1 uploads connect_model.py and check_model_keys.py from this checkout to the machine (the running image may predate
#     them) and runs `connect_model.py --keys-only` there: it issues, or rotates, the keys of the purposes whose secrets
#     models-service does not accept and prints OPS_MODELS_KEY_AGENTS, _KB (agents' value) and _DOCUMENTS as NAME=value
#   2 sets exactly those secrets from stdin with `fly secrets import`, which restarts the app, and writes them into
#     $stg_conf/staging-models.env (mode 600) so a later `one-secrets` does not restore the dead ones
#   3 waits for every process, then checks each key against models-service on the machine
# No value is printed, logged or put on a command line. BUDGET (default 25) is each new key's spending cap.
# `sh stg_model_keys.sh check` runs only step 3, uploading check_model_keys.py first: stg_deploy.sh runs it before its
# smoke check, and the image it just deployed may be one that has no such script.
# It changes the live staging app. Runbook: docs/deploy/fly-staging.md.
set -eu
umask 077
root=$(cd "$(dirname "$0")/../.." && pwd)
. "$root/deploy/fly/stg_env.sh"
app=$STG_APP
mode=${1:-issue}
budget=${BUDGET:-25}
case "$budget" in '' | *[!0-9.]*) echo "stg-model-keys: BUDGET must be a number, not '$budget'" >&2; exit 2 ;; esac
names="OPS_MODELS_KEY_AGENTS OPS_MODELS_KEY_KB OPS_MODELS_KEY_DOCUMENTS"
remote=/tmp/stg-model-keys
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT INT TERM

# Prints the ok lines and returns 0 only when every key is confirmed; a swallowed exit status or an empty answer is a fail.
check() {
  rc=0
  fly ssh console -a "$app" -C "python3 $1/check_model_keys.py $names" >"$work/check.raw" 2>&1 || rc=$?
  tr -d '\r' <"$work/check.raw" | grep -E '^(ok|FAIL) model key' || true
  [ "$rc" = 0 ] && [ "$(tr -d '\r' <"$work/check.raw" | grep -c '^ok model key')" = "$(echo "$names" | wc -w | tr -d ' ')" ]
}

# The machine auto-stops when idle and ssh never wakes it.
wake() { for m in $(fly machine list -a "$app" -q); do fly machine start "$m" -a "$app" >/dev/null 2>&1 || true; done; }
upload() {
  fly ssh console -a "$app" -C "sh -c 'rm -rf $remote && mkdir -p $remote'" >/dev/null
  for f in "$@"; do fly ssh sftp put "$root/deploy/fly/$f" "$remote/$f" -a "$app" -q >/dev/null; done
}

if [ "$mode" = check ]; then
  # This checkout's copy, not the image's: a deploy can run an older image (a rollback) that has no such script.
  upload check_model_keys.py
  ok=0
  check "$remote" || ok=1
  fly ssh console -a "$app" -C "rm -rf $remote" >/dev/null 2>&1 || true
  [ "$ok" = 0 ] || {
    echo "stg-deploy: model keys failed: models-service does not accept a key $app presents (the FAIL lines name the secrets); the owner runs: make stg-model-keys" >&2
    exit 1
  }
  exit 0
fi

echo "stg-model-keys: $app"
wake
upload connect_model.py check_model_keys.py
# kb-service shares agents' key; the signing key is the one agents-service signs its own calls with.
connect="sh -c 'OPS_SERVICE_SIGNING_KEY=\$OPS_SVC_KEY_AGENTS OPS_SERVICE_SIGNING_KID=svc-agents-1 /app/.venv/bin/python $remote/connect_model.py --keys-only --budget $budget --models-url http://127.0.0.1:8730'"
rc=0
fly ssh console -a "$app" -C "$connect" >"$work/connect.raw" 2>&1 || rc=$?
tr -d '\r' <"$work/connect.raw" >"$work/connect.txt"
# Secret lines never go to the terminal, whatever else the machine printed.
grep -vE '^OPS_MODELS_KEY_[A-Z]+=' "$work/connect.txt" || true
if [ "$rc" != 0 ]; then
  echo "stg-model-keys: issuing the keys failed ($rc); nothing was set on $app. A second run repairs a key the first one issued." >&2
  exit 1
fi
grep -E '^OPS_MODELS_KEY_(AGENTS|KB|DOCUMENTS)=mk_[A-Za-z0-9_-]+$' "$work/connect.txt" >"$work/secrets.env" || true

if [ -s "$work/secrets.env" ]; then
  # The names that were set, never the values.
  echo "stg-model-keys: setting $(cut -d= -f1 "$work/secrets.env" | tr '\n' ' ')and restarting $app"
  fly secrets import -a "$app" <"$work/secrets.env" >/dev/null
  models="$stg_conf/staging-models.env"
  : >"$work/models.env"
  if [ -f "$models" ]; then
    while IFS= read -r line || [ -n "$line" ]; do
      grep -q "^${line%%=*}=" "$work/secrets.env" || printf '%s\n' "$line" >>"$work/models.env"
    done <"$models"
  fi
  cat "$work/secrets.env" >>"$work/models.env"
  mv -f "$work/models.env" "$models"
  chmod 600 "$models"
  for n in $names; do grep -q "^$n=" "$models" || echo "stg-model-keys: $models has no $n: a later one-secrets would not set it" >&2; done
else
  echo "stg-model-keys: every key the machine holds already works; nothing set"
fi

health="python3 /app/deploy/host/ops_host.py --check /app/deploy/fly/processes.toml"
deadline=$(( $(date +%s) + ${STG_HEALTH_TIMEOUT:-300} ))
wake
until fly ssh console -a "$app" -C "$health" >"$work/health.txt" 2>&1; do
  wake
  if [ "$(date +%s)" -ge "$deadline" ]; then cat "$work/health.txt"; echo "stg-model-keys: $app did not come back up" >&2; exit 1; fi
  sleep 5
done
# A restart gives the machine a fresh root file system, so the uploaded copy is gone.
upload check_model_keys.py
check "$remote" || { echo "stg-model-keys: models-service still refuses a key (lines above)" >&2; exit 1; }
fly ssh console -a "$app" -C "rm -rf $remote" >/dev/null 2>&1 || true
echo "stg-model-keys: every model key on $app is known to models-service"
