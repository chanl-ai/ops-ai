#!/bin/sh
# make stg-deploy: staging from one image on one Fly app (deploy/fly/fly.toml), in one command. From `git archive REF`
# (default HEAD), so other builders' uncommitted files never reach the image. Before the build it refuses a REF whose
# migrations develop lacks, an app without the OPENAI_API_KEY secret, and an app that lacks any other variable
# processes.toml names (check_staging_env.py, names only):
#   1 build   the runtime image on Fly's remote builder, pushed as registry.fly.io/<app>:<sha>
#   2 deploy  the release command migrates every chain as the superuser, then the machine is replaced in place
#   3 grants  grants.sql from `make db-ddl` at REF (a throwaway local PostgreSQL), applied through `fly proxy`, so a table
#             the migrations just added reaches its service's runtime login; then forget_replaced_instances.sql removes the
#             heartbeat rows of the instance just replaced, which would otherwise read as a stopped server for an hour
#   4 health  every process the host runs (ops_host.py --check on the machine), then OCR (check_ocr.py), the plugins, and that
#             models-service knows each OPS_MODELS_KEY_* secret (stg_model_keys.sh check; repair: make stg-model-keys).
#             STG_SKIP_MODEL_KEY_CHECK=1 leaves out only that check; stg_db_reset.sh sets it for its own deploy and nothing else should
#   5 signed in  the first admin signs in and lists agents through the public origin (platform issues, agents verifies)
#   5b roles    role_accounts.py invites the member-role accounts the install lacks (staging-roles.env), then each
#             signs in and must hold its role
#   6 walk    docs/usecases/lib/stg_click_walk.mjs signs in and opens every console page and the first row of each list;
#             SKIP_WALK=1 leaves out this step and the smoke check after it
#   7 smoke   deploy/fly/smoke.mjs makes, publishes and runs things through the public origin as the roles team's admin
#             (STG_ROLE_ADMIN in staging-roles.env) in STG_ROLES_TEAM, and removes them, ending on one `smoke:` line; SKIP_SMOKE=1 leaves out only this step. A failed
#             smoke check fails the deploy, and the GitHub job then rolls the machine back (deploy-staging.yml)
# STG_ROLLBACK=1 (make stg-rollback) is a different run: REF's image is already pushed, so it only replaces the machine
# with it (step 2, `fly machine update`, so the release command does not run) and waits for every process (step 4). No grants, OCR, plugin, sign-in or walk step: grants for an older ref are already applied. Migrations do not roll back and
# an older image refuses to start on a database whose revisions it does not know (ops_store.schema_version). So before
# the machine is touched the database itself is asked, through `fly proxy` and reading only: rollback_check.py puts the
# revisions it records and REF's own chains to that same rule, and one chain that may not start refuses the rollback. A
# database that cannot be reached or a REF whose chains cannot be read refuses it too. STG_ROLLBACK_UNCHECKED=1 leaves the
# check out: only when the database is known to be at REF's revisions, as after make stg-db-restore to a snapshot of then.
# DRY=1 stops a rollback after the check, with each chain printed and nothing changed; any other run, one with
# STG_ROLLBACK_UNCHECKED=1 included, refuses DRY.
# Each step prints its seconds; any failure exits non-zero. App names come from ~/.config/ops-ai/staging.env
# (template deploy/fly/staging.env.example); secrets are read from the same directory and never printed.
# Runbook: docs/deploy/fly-staging.md.
set -eu
root=$(cd "$(dirname "$0")/../.." && pwd)
# App names come from staging.env (stg_env.sh), which also refuses an app outside STG_APP_PREFIX.
. "$root/deploy/fly/stg_env.sh"
. "$root/deploy/fly/stg_db.sh"
app=$STG_APP
ref=${REF:-HEAD}
rollback=${STG_ROLLBACK:-0}
conf=$stg_conf
[ "$rollback" = 1 ] || stg_refuse_dry stg-deploy
[ "${STG_ROLLBACK_UNCHECKED:-0}" != 1 ] || stg_refuse_dry "stg-rollback with STG_ROLLBACK_UNCHECKED=1"
sha=$(git -C "$root" rev-parse --verify --short=8 "$ref^{commit}") || {
  echo "stg-deploy: $ref is not a commit in this checkout, so nothing was changed; run git fetch origin" >&2
  exit 2
}
# An open release PR pins staging to its build so it can be tested and rolled back to before merge.
# repo.sh snapshot writes the pin and repo.sh merge clears it; STG_UNPIN=1 deploys another build anyway.
stg_read_pin
if [ -n "$pin" ] && [ "$pin" != "$sha" ] && [ "${STG_UNPIN:-0}" != 1 ]; then
  echo "stg-deploy: staging is pinned to $pin for an open release PR; merge it first or set STG_UNPIN=1"; exit 2
fi
# The grants step reaches the database with psql after the machine was replaced, and refuses a PG* variable then; refuse
# it before the build instead. A rollback runs no psql.
[ "$rollback" = 1 ] || stg_refuse_pg_env
origin="https://$app.fly.dev"
image="registry.fly.io/$app:$sha"
work=$(mktemp -d)
ddl_db="ops-stg-ddl-$$"
proxy=""
cleanup() {
  [ -z "$proxy" ] || kill "$proxy" 2>/dev/null || true
  [ "$rollback" = 1 ] || docker rm -f "$ddl_db" >/dev/null 2>&1 || true
  rm -rf "$work"
}
trap cleanup EXIT
# A trap that only cleans up lets the script go on after the signal, here to replacing the machine; with no trap for
# HUP, dash ends without the cleanup and the proxy stays open.
trap 'exit 130' HUP INT TERM
step() { now=$(date +%s); echo "stg-deploy: $1 took $((now - started))s"; started=$now; }

# Staging has one database. A commit that carries a migration develop, main and the release branches lack (a lab or
# feature branch) would stamp it with a revision no later develop image can find, and every develop deploy would then
# fail its migrate step with "Can't locate revision". Refused before the build; a rollback runs no migration.
# STG_ALLOW_NEW_MIGRATIONS=1 is for the owner, for a migration that is about to merge.
if [ "$rollback" != 1 ] && [ "${STG_ALLOW_NEW_MIGRATIONS:-0}" != 1 ]; then
  extra=$(stg_new_migrations "$sha") || { echo "stg-deploy: origin/develop not found to compare migrations with; run git fetch origin" >&2; exit 2; }
  if [ -n "$extra" ]; then
    echo "stg-deploy: $sha has migrations that develop, main and release/* do not, and staging's database is shared:" >&2
    echo "$extra" >&2
    echo "stg-deploy: merge them to develop first, or give this deploy its own database (a lab or preview app)" >&2
    exit 2
  fi
fi

# Chat calls a real model through the Fly secret OPENAI_API_KEY (fly.toml, OPS_PROVIDER_KEY_ENV); without it models-service
# stops at start-up, so refuse here, before the build, and never fall back to the fake. A rollback keeps the machine's secrets.
if [ "$rollback" != 1 ]; then
  # The table flyctl prints has box-drawing columns, so read the Name field from --json; flyctl's own error (no login,
  # no such app) stops the script here with its message, not a misleading "not set".
  names=$(fly secrets list -a "$app" --json)
  if ! printf '%s' "$names" | python3 -c 'import json,sys; sys.exit(0 if any((s.get("Name") or s.get("name")) == "OPENAI_API_KEY" for s in json.load(sys.stdin)) else 1)'; then
    echo "stg-deploy: the Fly secret OPENAI_API_KEY is not set on $app, so chat has no model; the owner sets it with: fly secrets set OPENAI_API_KEY=... -a $app" >&2
    exit 2
  fi
  # The host refuses to start while a ${NAME} in processes.toml is unset; name each one now, from the same secret list,
  # instead of after the build. The three files are REF's, read by the host's own reader (check_staging_env.py).
  mkdir -p "$work/envcheck"
  git -C "$root" archive "$sha" deploy/fly/processes.toml deploy/fly/fly.toml deploy/fly/env.sh | tar -x -C "$work/envcheck"
  printf '%s' "$names" | python3 "$root/deploy/fly/check_staging_env.py" --root "$work/envcheck" --fly-secrets - --config-dir "$conf" \
    || { echo "stg-deploy: refused, nothing built" >&2; exit 2; }
fi

# A head with new migrations is about to change the shared database: keep a copy first (make stg-db-restore). After the
# secret check, so a deploy that is refused takes no copy.
if [ "$rollback" != 1 ] && [ "${STG_ALLOW_NEW_MIGRATIONS:-0}" = 1 ]; then
  open_db_proxy
  snapshot_take
  [ -z "$proxy" ] || kill "$proxy" 2>/dev/null || true
  proxy=""
fi

mkdir -p "$work/src"
git -C "$root" archive "$sha" | tar -x -C "$work/src"

if [ "$rollback" = 1 ]; then
  unchecked="STG_ROLLBACK_UNCHECKED=1 leaves this check out, only when the database is known to be at $sha's revisions (after make stg-db-restore to a snapshot of then)"
  if [ "${STG_ROLLBACK_UNCHECKED:-0}" = 1 ]; then
    echo "stg-rollback: STG_ROLLBACK_UNCHECKED=1: the database was not asked whether $sha may start on it"
  else
    # Its guards end the script by themselves, so they run in a subshell first: the refusal then says what to do.
    { (stg_require_staging_db) && open_db_proxy; } || {
      echo "stg-rollback: the database could not be asked whether $sha may start on it, so nothing was changed; $unchecked" >&2; exit 2; }
    rc=0
    OPS_DATABASE_URL="postgresql+asyncpg://${superuser#*://}" uv run --quiet --project "$root" \
      python "$root/deploy/fly/rollback_check.py" "$work/src" || rc=$?
    kill "$proxy" 2>/dev/null || true
    proxy=""
    case "$rc" in
      0) echo "stg-rollback: $sha may start on the database" ;;
      1) echo "stg-rollback: $sha may not start on the database, so nothing was changed; deploy a fix forward. $unchecked" >&2; exit 1 ;;
      *) echo "stg-rollback: it is not known whether $sha may start on the database, so nothing was changed; $unchecked" >&2; exit 2 ;;
    esac
  fi
  case "${DRY:-0}" in 0) ;; *) echo "stg-rollback: DRY=$DRY, nothing was changed"; exit 0 ;; esac
fi
# Pages baked by experiments/bake-plans.sh are ignored by git, so they join the build context here.
[ ! -d "$root/experiments/plans" ] || [ ! -d "$work/src/experiments" ] || cp -R "$root/experiments/plans" "$work/src/experiments/plans"
# fly.toml names the app and its public URLs as <your-app>; fill them in from staging.env in the archive copy.
sed -i.bak "s/<your-app>/$app/g" "$work/src/deploy/fly/fly.toml" && rm -f "$work/src/deploy/fly/fly.toml.bak"
# A prototype app (stg_prototype.sh) is deployed with the time it expires, which fly writes onto its machine as metadata
# for `make stg-prototype-down EXPIRED=1` to read. fly.toml holds no [metadata] table of its own, so one is added.
if [ -n "${STG_PROTO_EXPIRES:-}" ]; then
  ! grep -q '^\[metadata\]' "$work/src/deploy/fly/fly.toml" || { echo "stg-deploy: fly.toml already has a [metadata] table" >&2; exit 2; }
  printf '\n[metadata]\n  proto_expires = "%s"\n' "$STG_PROTO_EXPIRES" >> "$work/src/deploy/fly/fly.toml"
fi
echo "stg-deploy: $app at $sha"
started=$(date +%s)
begin=$started

if [ "${SKIP_BUILD:-0}" != 1 ] && [ "$rollback" != 1 ]; then
  # A Caddyfile Caddy refuses stops the proxy on the new machine, and every route with it; refuse before building.
  bash "$root/deploy/fly/check_caddyfile.sh" "$work/src/deploy/fly/Caddyfile" || { echo "stg-deploy: refused, nothing built"; exit 2; }
  # What's new shows the release tag on a tagged commit, else the commit (next.config.ts); the archive has no .git.
  tag=$(git -C "$root" describe --tags --exact-match --match 'v*' "$sha" 2>/dev/null || true)
  fly deploy "$work/src" -c "$work/src/deploy/fly/fly.toml" -a "$app" --remote-only --build-only --push \
    --image-label "$sha" --build-arg OPS_VERSION="$tag" --build-arg OPS_COMMIT="$sha" \
    --build-arg OPS_BRANCH="$(git -C "$root" rev-parse --abbrev-ref "$ref" 2>/dev/null | grep -vx HEAD || true)"
  step build
fi

# From here the running machine changes; deploy-staging.yml reads this line to decide whether a failure needs a rollback.
replaced=$(date +%s)
echo "stg-deploy: replacing the machine with $image"
if [ "$rollback" = 1 ]; then
  # A machine-level update keeps each machine's config and never runs the release command: migrate on an older image
  # against a database at a newer revision fails ("Can't locate revision"). It starts the machine and waits for Fly's checks.
  machines=$(fly machine list -a "$app" -q)
  [ -n "$machines" ] || { echo "stg-deploy: rollback: $app has no machines"; exit 1; }
  for m in $machines; do
    fly machine update "$m" -a "$app" --image "$image" --yes --wait-timeout 600
  done
  step "rollback (machines updated)"
else
  fly deploy "$work/src" -c "$work/src/deploy/fly/fly.toml" -a "$app" --image "$image" --ha=false \
    --wait-timeout 10m
  step "deploy (release command and machine)"
fi

if [ "$rollback" != 1 ]; then
  # grants.sql at REF, built on a throwaway server of the cluster's major version.
  docker run -d --rm --name "$ddl_db" -e POSTGRES_PASSWORD=ddl -p 127.0.0.1::5432 pgvector/pgvector:pg18 >/dev/null
  ddl_port=$(docker port "$ddl_db" 5432/tcp | head -1 | sed 's/.*://')
  until docker exec "$ddl_db" pg_isready -U postgres -q 2>/dev/null; do sleep 1; done
  make -s -C "$root" db-ddl SERVER="postgresql://postgres:ddl@127.0.0.1:$ddl_port/postgres" REF="$sha" OUT="$work/ddl" \
    >"$work/ddl.log" 2>&1 || { tail -20 "$work/ddl.log"; exit 1; }
  open_db_proxy
  psql -q -v ON_ERROR_STOP=1 "$superuser" -f "$work/ddl/grants.sql" >"$work/grants.log" 2>&1 \
    || { tail -20 "$work/grants.log"; exit 1; }
  # The replaced instance's heartbeat rows would read as a stopped server for an hour and fail the health step below.
  psql -q -v ON_ERROR_STOP=1 -v replaced="$replaced" "$superuser" -f "$root/deploy/fly/forget_replaced_instances.sql" \
    >"$work/forget.log" 2>&1 || { tail -20 "$work/forget.log"; exit 1; }
  kill "$proxy" 2>/dev/null || true
  proxy=""
  step "grants, and the replaced instance's heartbeats forgotten"
fi

# `fly deploy` returns once the machine starts; the host then starts each process in turn. Wait for all of them.
health="python3 /app/deploy/host/ops_host.py --check /app/deploy/fly/processes.toml"
deadline=$(( $(date +%s) + ${STG_HEALTH_TIMEOUT:-300} ))
# The machine auto-stops when idle (fly.toml min_machines_running = 0) and can stop between steps; ssh never wakes it.
wake() { for m in $(fly machine list -a "$app" -q); do fly machine start "$m" -a "$app" >/dev/null 2>&1 || true; done; }
wake
until fly ssh console -a "$app" -C "$health" >"$work/health.txt" 2>&1; do
  wake
  if [ "$(date +%s)" -ge "$deadline" ]; then cat "$work/health.txt"; exit 1; fi
  sleep 5
done
grep -E '^(ok|DOWN)' "$work/health.txt"
step "health (every process up)"
if [ "$rollback" = 1 ]; then
  echo "stg-deploy: rollback: $app runs $sha again, every process up in $(( $(date +%s) - begin ))s"
  exit 0
fi
# Scanned files read only where Tesseract works and documents-service sees it; without it every scan fails quietly.
fly ssh console -a "$app" -C "python3 /app/deploy/fly/check_ocr.py" >"$work/ocr.txt" 2>&1 || { cat "$work/ocr.txt"; exit 1; }
grep -E '^(ok|FAIL) ocr' "$work/ocr.txt"
step "OCR available"
# The page converter runs as its own account with no machine secrets and no way into /data (processes.toml, entrypoint.sh);
# read from the live process, so a deploy that lost any of it fails here and not only in a test of the files.
fly ssh console -a "$app" -C "python3 /app/deploy/fly/check_converter_lockdown.py" >"$work/lockdown.txt" 2>&1 || { cat "$work/lockdown.txt"; exit 1; }
cat "$work/lockdown.txt"
step "converter locked down"
# A 200 for /login proves nothing if the page is a cached copy from the previous build: check that a script it names exists.
python3 - "$origin" <<'PY' || { echo "stg-deploy: /login references scripts this build does not serve"; exit 1; }
import re, sys, urllib.request
o = sys.argv[1]
html = urllib.request.urlopen(o + "/login", timeout=120).read().decode()
src = re.findall(r"/_next/static/[^\"'\s]+[.]js", html)
assert src, "no scripts on /login"
for s in src[:5]:
    assert urllib.request.urlopen(o + s, timeout=60).status == 200, s
PY
step "login page assets"

# The plugins the running app loads must be exactly the ones deploy/plugins.json pins, by id and version. Checked on the
# machine against OPS_PLUGINS_DIR, the folder tools-service and kb-service load from.
fly ssh console -a "$app" -C "sh -c '/app/.venv/bin/python /app/deploy/images/bake_plugins.py --check \"\$OPS_PLUGINS_DIR\"'" \
  >"$work/plugins.txt" 2>&1 || { cat "$work/plugins.txt"; echo "stg-deploy: the app's plugins differ from deploy/plugins.json"; exit 1; }
grep -E '^ok plugins' "$work/plugins.txt"
step "plugins match deploy/plugins.json"

# Every model key the services present must be one models-service knows. A rebuilt models database loses them while the
# secrets stay: every process is then up, and chat, knowledge embedding and document reads answer 401 invalid_key. One
# call per key that spends nothing (check_model_keys.py), so the smoke check never starts on a key that cannot work.
# STG_SKIP_MODEL_KEY_CHECK=1, exactly, leaves the check out: only stg_db_reset.sh sets it, for its own deploy, because the
# drop it just made took every key's hash and it issues the keys right after. Any other value runs the check.
if [ "${STG_SKIP_MODEL_KEY_CHECK:-}" = 1 ]; then
  echo "stg-deploy: model key check skipped (STG_SKIP_MODEL_KEY_CHECK=1); the caller issues and checks the keys"
else
  sh "$root/deploy/fly/stg_model_keys.sh" check
fi
step "model keys known to models-service"

pair() { grep "^$1=" "$conf/staging-admin.env" | cut -d= -f2-; }
# The smoke check acts as the roles team's admin, not the workspace admin: least privilege, in a test team.
rpair() { grep "^$1=" "$conf/staging-roles.env" | cut -d= -f2-; }
# One signed-in request through the public origin: platform issues the session, agents-service verifies it and reads
# its own tables, so a broken signing key, JWKS or runtime login fails here even when the walk is skipped.
STG_EMAIL=$(pair OPS_BOOTSTRAP_ADMIN_EMAIL) STG_PASSWORD=$(pair OPS_BOOTSTRAP_ADMIN_PASSWORD) python3 - "$origin" <<'PY' \
  || { echo "stg-deploy: the signed-in request failed"; exit 1; }
import json, os, sys, urllib.request
o = sys.argv[1]
def call(path, body=None, headers=None):
    req = urllib.request.Request(o + path, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", **(headers or {})})
    return json.load(urllib.request.urlopen(req, timeout=120))["data"]
s = call("/api/platform/v1/auth/sign-in", {"email": os.environ["STG_EMAIL"], "password": os.environ["STG_PASSWORD"]})
# A person in several teams signs in with no current team (teamId null); the request names the first of teamIds.
team = s["principal"].get("teamId") or s["principal"]["teamIds"][0]
agents = call("/api/agents/v1/agents", headers={"Authorization": "Bearer " + s["token"], "X-Team-Id": team})
assert isinstance(agents.get("data"), list), agents
print("ok signed in to", team, "and listed", len(agents["data"]), "agents")
PY
step "signed-in request"
# One account per member role (staging-roles.env): the accounts this install lacks are invited, then each signs in
# through the public origin and must hold its role, so a role walk can run on every deploy. Before the SKIP_WALK exit.
platform="$origin/api/platform"
uv run --quiet --project "$root" python "$root/deploy/fly/role_accounts.py" seed --platform "$platform" \
  --admin-env "$conf/staging-admin.env" ${STG_SEED_GENERATE:+--generate} \
  || { echo "stg-deploy: role accounts are not ready (fix lines above; docs/deploy/fly-staging.md, Role accounts)"; exit 1; }
step "role accounts seeded and signed in"

if [ "${SKIP_WALK:-0}" = 1 ]; then
  echo "stg-deploy: click walk and smoke check skipped (SKIP_WALK=1)"
  echo "stg-deploy: $app at $sha in $(( $(date +%s) - begin ))s; $origin"
  exit 0
fi
# The walk imports workspace packages, so a fresh checkout (a throwaway worktree) needs them installed first.
[ -d "$root/node_modules/@ops-ai/usecase-runner" ] || pnpm -C "$root" install --frozen-lockfile --ignore-scripts >"$work/pnpm.log" 2>&1 \
  || { tail -20 "$work/pnpm.log"; exit 1; }
# Counted through tee, so a walk that crashes after some OK lines would pass; its exit status becomes a FAIL line.
{
  OPS_USECASE_STAGING_HOST="$app.fly.dev" STG_ORIGIN="$origin" STG_EMAIL=$(pair OPS_BOOTSTRAP_ADMIN_EMAIL) STG_PASSWORD=$(pair OPS_BOOTSTRAP_ADMIN_PASSWORD) \
    node "$root/docs/usecases/lib/stg_click_walk.mjs" || echo "FAIL click walk exited $?"
} | tee "$work/walk.txt"
ok=$(grep -c '^OK' "$work/walk.txt" || true)
fail=$(grep -c '^FAIL' "$work/walk.txt" || true)
step "click walk ($ok OK, $fail FAIL)"
smoke_ok=0
if [ "${SKIP_SMOKE:-0}" = 1 ]; then
  echo "stg-deploy: smoke skipped (SKIP_SMOKE=1)"
  smoke_ok=1
else
  # The smoke walk renews its session through the SDK's transport, which runs from its build.
  pnpm -C "$root/sdk/typescript" build >"$work/sdk-build.log" 2>&1 || { tail -20 "$work/sdk-build.log"; exit 1; }
  # Counted from its last line, like the walk: a crash before that line is a FAIL line of its own.
  # The risk lab's user and key come from their own file (staging-risk-lab.env.example), the one the Fly secrets are set from.
  labconf() { sed -n "s/^$1=//p" "$conf/staging-risk-lab.env" 2>/dev/null | head -1; }
  {
    OPS_RISK_LAB_USER="$(labconf OPS_RISK_LAB_USER)" OPS_RISK_LAB_KEY="$(labconf OPS_RISK_LAB_KEY)" OPS_SMOKE_EMAIL=$(rpair STG_ROLE_ADMIN_EMAIL) OPS_SMOKE_PASSWORD=$(rpair STG_ROLE_ADMIN_PASSWORD) \
      OPS_SMOKE_TEAM="${OPS_SMOKE_TEAM:-$(rpair STG_ROLES_TEAM)}" node "$root/deploy/fly/smoke.mjs" "$origin" || echo "FAIL smoke exited $?"
  } | tee "$work/smoke.txt"
  if grep -q '^smoke: [0-9]* passed, 0 failed' "$work/smoke.txt" && ! grep -q '^FAIL smoke exited' "$work/smoke.txt"; then smoke_ok=1; fi
  step "smoke"
fi
echo "stg-deploy: $app at $sha in $(( $(date +%s) - begin ))s; $origin"
[ "$fail" = 0 ] && [ "$ok" -gt 0 ] && [ "$smoke_ok" = 1 ]
