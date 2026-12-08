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
#              grants.sql, health, role accounts, walk and smoke run as in any deploy. The roles teams' ids in
#              staging-roles.env belong to the dropped database, so they are set aside and the seed makes the teams again.
# Runbook: docs/deploy/fly-staging.md, "Reset the database".
set -eu
root=$(cd "$(dirname "$0")/../.." && pwd)
. "$root/deploy/fly/stg_env.sh"
. "$root/deploy/fly/stg_db.sh"
stg_require_staging_app
stg_require_confirm

proxy=""
work=$(mktemp -d)
cleanup() { [ -z "$proxy" ] || kill "$proxy" 2>/dev/null || true; rm -rf "$work"; }
trap cleanup EXIT INT TERM

git -C "$root" fetch -q origin develop 2>/dev/null || echo "stg-db-reset: could not fetch origin/develop; using the local copy" >&2
sha=$(git -C "$root" rev-parse --short=8 origin/develop 2>/dev/null) || { echo "stg-db-reset: origin/develop not found" >&2; exit 2; }
pin=$(cat "$stg_conf/staging-pin" 2>/dev/null || true)
if [ -n "$pin" ] && [ "$pin" != "$sha" ] && [ "${STG_UNPIN:-0}" != 1 ]; then
  echo "stg-db-reset: staging is pinned to $pin for an open release PR; merge it first or set STG_UNPIN=1" >&2; exit 2
fi

open_db_proxy
dbname=$(sed -E 's#^[^@]*@[^/]*/([^?]*).*#\1#' "$stg_conf/staging-db-url.txt")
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
  echo "stg-db-reset: roles team ids cleared from $roles (copy kept as staging-roles.env.before-reset); update the STAGING_ROLES_ENV secret after the deploy"
fi
echo "stg-db-reset: deploying origin/develop ($sha)"
REF=origin/develop STG_SEED_GENERATE=1 STG_ALLOW_NEW_MIGRATIONS= sh "$root/deploy/fly/stg_deploy.sh"
