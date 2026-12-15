#!/bin/sh
# make stg-model-keys: gives staging's services model keys models-service knows. Rebuilding models-service's database
# drops every issued key while the Fly secrets stay, so chat, knowledge embedding and document reads answer 401
# invalid_key although every process is up. It
#   1 uploads connect_model.py and check_model_keys.py from this checkout to the machine (the running image may predate
#     them) and runs `connect_model.py --keys-only` there: it issues, or rotates, the keys of the purposes whose secrets
#     models-service does not accept and writes OPS_MODELS_KEY_AGENTS, _KB (agents' value) and _DOCUMENTS as NAME=value
#     lines to a mode-600 file, which the same ssh call reads back into this script's temporary file and removes
#   2 sets exactly those secrets from stdin with `fly secrets import`, which restarts the app, and writes them into
#     $stg_conf/staging-models.env (mode 600) so a later `one-secrets` does not restore the dead ones
#   3 waits for every process, then checks each key against models-service on the machine
# No value is printed, logged or put on a command line, and of what the machine prints only lines of a known shape are
# shown. BUDGET (default 25) is each new key's spending cap; a rotated key keeps the budget and spend it had.
# `sh stg_model_keys.sh check` runs only step 3, uploading check_model_keys.py first: stg_deploy.sh runs it before its
# smoke check, and the image it just deployed may be one that has no such script.
# `sh stg_model_keys.sh gateway` (make model-key-create ENV=staging NAME= CAP= RATE=) issues one key for a client of the
# model gateway and saves its value only to $stg_conf/model-key-staging (mode 600): no secret is set and nothing
# restarts. `sh stg_model_keys.sh revoke` (make model-key-revoke NAME=) ends such a key's secret at once.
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

# Shows only the lines of a known-safe shape from what the machine printed: connect_model.py's status lines, and a
# failed request's status with its plain-word reason or, for a JSON body, its error code. Every other line is dropped,
# including a secret glued to other text, and so is any line that holds `mk_`: a deny pattern shows what it forgot.
safe_lines() {
  status='key (purpose|outside):[A-Za-z0-9_.-]+: [A-Za-z0-9 ,;.-]+'
  refused='model key refused: [A-Za-z0-9 ,;.:_-]+'
  failed='(POST|GET|PUT) /v1/[A-Za-z0-9/:._-]+: [0-9]{3}( [A-Za-z0-9 ,.:_-]*)?'
  silent='models-service at [A-Za-z0-9.:/_-]+ did not answer \([A-Za-z]+\)'
  tr -d '\r' <"$1" | grep -E "^($status|$refused|$failed|$silent)\$" | grep -v 'mk_' || true
  tr -d '\r' <"$1" | sed -n -E 's/^((POST|GET|PUT) \/v1\/[A-Za-z0-9\/:._-]+: [0-9]{3}) \{.*"code": ?"([a-z_]+)".*$/\1 \3/p' | grep -v 'mk_' || true
}

# The machine auto-stops when idle and ssh never wakes it.
wake() { for m in $(fly machine list -a "$app" -q); do fly machine start "$m" -a "$app" >/dev/null 2>&1 || true; done; }
drop_remote() { fly ssh console -a "$app" -C "rm -rf $remote" >/dev/null 2>&1 || true; }
upload() {
  fly ssh console -a "$app" -C "sh -c 'rm -rf $remote && mkdir -p $remote'" >/dev/null
  for f in "$@"; do fly ssh sftp put "$root/deploy/fly/$f" "$remote/$f" -a "$app" -q >/dev/null; done
}

if [ "$mode" = check ]; then
  # This checkout's copy, not the image's: a deploy can run an older image (a rollback) that has no such script.
  upload check_model_keys.py
  ok=0
  check "$remote" || ok=1
  drop_remote
  [ "$ok" = 0 ] || {
    echo "stg-deploy: model keys failed: models-service does not accept a key $app presents (the FAIL lines name the secrets); the owner runs: make stg-model-keys" >&2
    exit 1
  }
  exit 0
fi

if [ "$mode" = gateway ] || [ "$mode" = revoke ]; then
  # make model-key-create / model-key-revoke: one key for a client of the model gateway (a local stack, an outside
  # agent), made and ended on the machine. Every request is checked here, before fly is called.
  name=${NAME:-} cap=${CAP:-5} rate=${RATE:-60} days=${EXPIRES_DAYS:-7} where=${ENV:-staging}
  refuse() { echo "stg-model-keys: $*" >&2; exit 2; }
  [ "$where" = staging ] || refuse "ENV must be staging, not '$where': the model gateway is on staging only"
  case "$name" in '' | [!a-z0-9]* | *[!a-z0-9-]*) refuse "NAME is the key's name: lowercase letters, digits and hyphens, e.g. NAME=acme-agent" ;; esac
  [ "${#name}" -ge 2 ] && [ "${#name}" -le 41 ] || refuse "NAME must be 2 to 41 characters long"
  keyfile="$stg_conf/model-key-$where"
  if [ "$mode" = gateway ]; then
    case "$cap" in '' | *[!0-9.]* | *.*.*) refuse "CAP is the key's spending cap in dollars, a number, not '$cap'" ;; esac
    case "$cap" in *[1-9]*) ;; *) refuse "CAP must be more than zero: a key with no cap would spend without limit" ;; esac
    case "$rate" in '' | *[!0-9]*) refuse "RATE is calls a minute, a whole number, not '$rate'" ;; esac
    [ "${#rate}" -le 6 ] && [ "$rate" -ge 1 ] || refuse "RATE must be at least 1 call a minute"
    case "$days" in '' | *[!0-9]*) refuse "EXPIRES_DAYS is a whole number of days, not '$days'" ;; esac
    [ "${#days}" -le 3 ] && [ "$days" -ge 1 ] && [ "$days" -le 90 ] || refuse "EXPIRES_DAYS is 1 to 90: every gateway key ends"
    [ ! -e "$keyfile" ] || [ "${REPLACE:-}" = 1 ] ||
      refuse "$keyfile already holds a key. Replacing it loses that key's value: revoke it (make model-key-revoke) and run again with REPLACE=1"
  fi
  echo "stg-model-keys: $app, key outside:$name"
  wake
  upload connect_model.py check_model_keys.py
  secrets=$remote/secrets.env
  signing="OPS_SERVICE_SIGNING_KEY=\$OPS_SVC_KEY_AGENTS OPS_SERVICE_SIGNING_KID=svc-agents-1 /app/.venv/bin/python $remote/connect_model.py --keys-only --models-url http://127.0.0.1:8730"
  if [ "$mode" = gateway ]; then
    # The value is written to a mode-600 file on the machine and read back in the same call, so it travels in the ssh
    # stream into $work/connect.raw and nowhere else; it is never an argument and never an app secret.
    connect="sh -c '$signing --gateway-key $name --budget $cap --rate-limit $rate --expires-days $days --secrets-file $secrets; rc=\$?; [ \$rc = 0 ] && cat $secrets; rm -f $secrets; exit \$rc'"
  else
    connect="sh -c '$signing --revoke-gateway-key $name'"
  fi
  rc=0
  fly ssh console -a "$app" -C "$connect" >"$work/connect.raw" 2>&1 || rc=$?
  tr -d '\r' <"$work/connect.raw" >"$work/connect.txt"
  safe_lines "$work/connect.txt"
  drop_remote
  if [ "$rc" != 0 ]; then
    echo "stg-model-keys: $mode failed ($rc); no key file was written and no secret was set on $app" >&2
    exit 1
  fi
  if [ "$mode" = revoke ]; then
    grep -Eq "^key outside:$name: revoked" "$work/connect.txt" || { echo "stg-model-keys: the machine did not say the key was revoked" >&2; exit 1; }
    [ ! -e "$keyfile" ] || echo "stg-model-keys: $keyfile may hold that key's value; delete it: rm $keyfile"
    exit 0
  fi
  grep -E '^OPS_MODEL_KEY=mk_[A-Za-z0-9_-]+$' "$work/connect.txt" >"$work/key.env" || true
  if ! grep -Eq "^key outside:$name: issued" "$work/connect.txt" || [ "$(wc -l <"$work/key.env" | tr -d ' ')" != 1 ]; then
    echo "stg-model-keys: the key was issued but its value could not be read from the machine's answer; no key file was written. Revoke it with make model-key-revoke NAME=$name and use another NAME." >&2
    exit 1
  fi
  mkdir -p "$stg_conf"
  sed 's/^OPS_MODEL_KEY=//' "$work/key.env" >"$keyfile.new"
  chmod 600 "$keyfile.new"
  mv -f "$keyfile.new" "$keyfile"
  echo "stg-model-keys: saved the key for outside:$name in $keyfile (mode 600); it is not shown. Use it as the API key of an OpenAI client at https://$app.fly.dev/api/models/v1/models, or run: make demo-model VIA=staging"
  exit 0
fi

echo "stg-model-keys: $app"
wake
upload connect_model.py check_model_keys.py
# kb-service shares agents' key; the signing key is the one agents-service signs its own calls with. connect_model.py
# writes the values to a mode-600 file; the same call reads it back (only after a clean exit) and removes it, so the
# values travel in the ssh stream into $work/connect.raw and nowhere else.
secrets=$remote/secrets.env
connect="sh -c 'OPS_SERVICE_SIGNING_KEY=\$OPS_SVC_KEY_AGENTS OPS_SERVICE_SIGNING_KID=svc-agents-1 /app/.venv/bin/python $remote/connect_model.py --keys-only --budget $budget --models-url http://127.0.0.1:8730 --secrets-file $secrets; rc=\$?; [ \$rc = 0 ] && cat $secrets; rm -f $secrets; exit \$rc'"
rc=0
fly ssh console -a "$app" -C "$connect" >"$work/connect.raw" 2>&1 || rc=$?
tr -d '\r' <"$work/connect.raw" >"$work/connect.txt"
safe_lines "$work/connect.txt"
if [ "$rc" != 0 ]; then
  drop_remote
  echo "stg-model-keys: issuing the keys failed ($rc); nothing was set on $app. A second run repairs a key the first one issued." >&2
  exit 1
fi
grep -E '^OPS_MODELS_KEY_(AGENTS|KB|DOCUMENTS)=mk_[A-Za-z0-9_-]+$' "$work/connect.txt" >"$work/secrets.env" || true

# What the machine says it issued or rotated must all have come back as a readable line: a status line with no secret
# behind it, or a secret line that does not match, means the old value is dead and nothing holds the new one.
want=""
grep -Eq '^key purpose:agents: (issued|rotated)' "$work/connect.txt" && want="OPS_MODELS_KEY_AGENTS OPS_MODELS_KEY_KB"
grep -Eq '^key purpose:documents: (issued|rotated)' "$work/connect.txt" && want="$want OPS_MODELS_KEY_DOCUMENTS"
missing=""
for n in $want; do grep -q "^$n=" "$work/secrets.env" || missing="$missing $n"; done
mentioned=$(grep -c 'OPS_MODELS_KEY_' "$work/connect.txt" || true)
readable=$(wc -l <"$work/secrets.env" | tr -d ' ')
if [ -n "$missing" ] || [ "$mentioned" != "$readable" ]; then
  drop_remote
  echo "stg-model-keys: keys were issued but their secrets could not be read from the machine's answer; nothing was set on $app. A second run rotates them and tries again." >&2
  exit 1
fi

if [ -s "$work/secrets.env" ]; then
  echo "stg-model-keys: BUDGET $budget caps each key issued; a rotated key keeps the budget and spend it had"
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
elif grep -Eq '^key purpose:[a-z]+: left alone' "$work/connect.txt"; then
  # Only when the machine said so for a key; an answer with no key in it is not that.
  echo "stg-model-keys: every key the machine holds already works; nothing set"
else
  drop_remote
  echo "stg-model-keys: the machine's answer named no key it issued or left alone; nothing was set on $app" >&2
  exit 1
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
drop_remote
echo "stg-model-keys: every model key on $app is known to models-service"
