#!/bin/sh
# make stg-db-reset CONFIRM=staging: staging's database emptied and rebuilt at origin/develop, in one command. For after
# a pull request head with new migrations ran there (stg_deploy.sh, STG_ALLOW_NEW_MIGRATIONS=1), whose revisions no
# develop image can find. Staging's data is throwaway (decided 2026-12-08), and a snapshot is taken first anyway.
#   1 refuse   unless STG_APP and STG_DB_APP are exactly the names in staging.env and CONFIRM=staging
#   2 plan     prints what it will drop
#   3 snapshot make stg-db-restore SNAP=<id> puts it back; the last 3 are kept
#   4 drop     the machines stop, then the public schema (every service's tables, version tables and the vector
#              extension) is dropped and recreated in one transaction
#   5 rebuild  stg_deploy.sh at origin/develop: the release command migrates every chain and makes the first admin, then
#              grants.sql, health, role accounts and walk run as in any deploy, with its smoke check held back
#              (SKIP_SMOKE=1) and its model key check left out (STG_SKIP_MODEL_KEY_CHECK=1; the drop took every key's
#              hash, so the check would stop it before the role seed). The roles teams' ids in staging-roles.env belong
#              to the dropped database, so they are set aside and the seed makes the teams again.
#   6 leave    what the next deploy needs, whether step 5 ended red or not: new model keys for the services
#              (stg_model_keys.sh, then its check), the account's model provider key saved again (the drop took it, and
#              the smoke check's chat turn needs it), then the smoke check on its own, then the court order demo set up
#              again (staging/mailbox_demo.py setup), then the STAGING_ROLES_ENV secret replaced with the new
#              staging-roles.env. The exit status is the first failure.
# Runbook: docs/deploy/fly-staging.md, "Reset the database".
set -eu
root=$(cd "$(dirname "$0")/../.." && pwd)
. "$root/deploy/fly/stg_env.sh"
. "$root/deploy/fly/stg_db.sh"
# Before the drop: stg_deploy.sh, which rebuilds after it, refuses DRY too and would leave the database empty.
stg_refuse_dry stg-db-reset
stg_require_staging_app
stg_require_confirm

proxy=""
work=$(mktemp -d)
cleanup() { [ -z "$proxy" ] || kill "$proxy" 2>/dev/null || true; rm -rf "$work"; }
trap cleanup EXIT INT TERM

git -C "$root" fetch -q origin develop 2>/dev/null || echo "stg-db-reset: could not fetch origin/develop; using the local copy" >&2
sha=$(git -C "$root" rev-parse --short=8 origin/develop 2>/dev/null) || { echo "stg-db-reset: origin/develop not found" >&2; exit 2; }
stg_read_pin
if [ -n "$pin" ] && [ "$pin" != "$sha" ] && [ "${STG_UNPIN:-0}" != 1 ]; then
  echo "stg-db-reset: staging is pinned to $pin for an open release PR; merge it first or set STG_UNPIN=1" >&2; exit 2
fi

open_db_proxy
dbname=$stg_db_name
tables=$(psql -X -At -v ON_ERROR_STOP=1 "$superuser" \
  -c "select relname from pg_class where relnamespace = 'public'::regnamespace and relkind = 'r' order by 1")
chains=$(git -C "$root" show origin/develop:deploy/images/chains | grep -v '^#' | tr '\n' ' ')
echo "stg-db-reset: will drop the public schema of database '$dbname' on $STG_DB_APP, which $STG_APP uses:"
echo "stg-db-reset:   $(printf '%s\n' "$tables" | grep -c . || true) tables: $(printf '%s' "$tables" | tr '\n' ' ')"
echo "stg-db-reset: then migrate the chains $chains at origin/develop ($sha) and re-seed the first admin and the roles teams"

snapshot_take
echo "stg-db-reset: stopping $STG_APP"
stop_machines
drop_public_sql "$work/drop.sql"
psql -X -q -1 -v ON_ERROR_STOP=1 "$superuser" -f "$work/drop.sql"
kill "$proxy" 2>/dev/null || true
proxy=""

roles=$stg_conf/staging-roles.env
if [ -f "$roles" ]; then
  cp -p "$roles" "$roles.before-reset"
  grep -v '^STG_ROLES_TEAM' "$roles.before-reset" > "$roles" || true
  chmod 600 "$roles"
  echo "stg-db-reset: roles team ids cleared from $roles (copy kept as staging-roles.env.before-reset); the STAGING_ROLES_ENV secret is replaced after the deploy"
fi
echo "stg-db-reset: deploying origin/develop ($sha)"
# The first failure ends the run, but every step after it still runs: the schema is already dropped, and the next deploy
# needs the key and the new team ids whatever this run's verdict was.
status=0
first_failure() { [ "$status" != 0 ] || status=$1; }
# The deploy leaves out its model key check (STG_SKIP_MODEL_KEY_CHECK=1, set for this one call): the drop took the hash of
# every key models-service held, so the check would stop the deploy before the role seed. The keys are issued next.
REF=origin/develop STG_SEED_GENERATE=1 STG_ALLOW_NEW_MIGRATIONS= SKIP_SMOKE=1 STG_SKIP_MODEL_KEY_CHECK=1 sh "$root/deploy/fly/stg_deploy.sh" || first_failure $?
# New keys for the services (stg_model_keys.sh: issues them, sets the OPS_MODELS_KEY_* secrets, restarts and waits), then
# the check the deploy left out. Both before the provider key is saved and the smoke check runs; either failing fails the run.
echo "stg-db-reset: issuing the model keys on $STG_APP"
keys_status=0
sh "$root/deploy/fly/stg_model_keys.sh" && sh "$root/deploy/fly/stg_model_keys.sh" check || keys_status=$?
[ "$keys_status" = 0 ] || {
  echo "stg-db-reset: the model keys were not issued or models-service does not accept them; chat and document reads will answer 401 until make stg-model-keys succeeds" >&2
  first_failure "$keys_status"
}
# install_api.py saves the key as the first admin. The machine's own shell reads the key and the password from its Fly
# secrets (they are withheld from the processes, not from this shell), so neither reaches this computer or a log.
echo "stg-db-reset: saving the model provider key OPENAI_API_KEY on $STG_APP"
fly ssh console -a "$STG_APP" -C "sh -c 'OPS_INSTALL_ADMIN_EMAIL=\$OPS_BOOTSTRAP_ADMIN_EMAIL OPS_INSTALL_ADMIN_PASSWORD=\$OPS_BOOTSTRAP_ADMIN_PASSWORD OPS_INSTALL_SECRET_NAME=OPENAI_API_KEY OPS_INSTALL_SECRET_VALUE=\$OPENAI_API_KEY /app/.venv/bin/python /app/deploy/install/install_api.py secret'" || first_failure $?
# A red deploy or a failed key save leaves nothing for the smoke check to prove.
[ "$status" != 0 ] || sh "$root/deploy/fly/stg_smoke.sh" || first_failure $?
# The drop took the court order demo's team, workflows, mailbox and bank tools. The setup prints a line per step and is the
# one make court-order-demo starts with, so a second run only repairs what is still missing.
echo "stg-db-reset: setting up the court order demo"
uv run --quiet --project "$root" python "$root/deploy/fly/staging/mailbox_demo.py" setup --env staging || {
  first_failure $?
  echo "stg-db-reset: the court order demo is not set up (its FAIL line is above); run: make court-order-demo ENV=staging SETUP_ONLY=1" >&2
}
# A deploy that stopped before the role seed leaves the file without team ids; the secret would then lose them too.
if [ -f "$roles" ] && ! grep -q '^STG_ROLES_TEAM' "$roles"; then
  echo "stg-db-reset: $roles holds no STG_ROLES_TEAM lines (the role seed did not run), so the STAGING_ROLES_ENV secret was left as it was; after a green make stg-deploy, run: gh secret set STAGING_ROLES_ENV --env staging < $roles" >&2
elif [ -f "$roles" ]; then
  # The value goes in on stdin, never on a command line, and gh prints none of it.
  gh secret set STAGING_ROLES_ENV --env staging < "$roles" || {
    first_failure $?
    echo "stg-db-reset: the STAGING_ROLES_ENV secret was not updated; run: gh secret set STAGING_ROLES_ENV --env staging < $roles" >&2
  }
fi
exit "$status"
