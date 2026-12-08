#!/bin/sh
# make stg-db-restore SNAP=<id> CONFIRM=staging: staging's database put back to a snapshot taken by stg-db-reset or by a
# stg-deploy with STG_ALLOW_NEW_MIGRATIONS=1 (deploy/fly/stg_db.sh). The machines stop, the public schema is dropped and
# the dump restored in its place, then the machines start. No deploy runs: if the running image is not the one the
# snapshot's migrations belong to, run make stg-deploy-ci REF=<that commit> after.
set -eu
root=$(cd "$(dirname "$0")/../.." && pwd)
. "$root/deploy/fly/stg_env.sh"
. "$root/deploy/fly/stg_db.sh"
stg_require_staging_app
stg_require_confirm
snap=${SNAP:-}
case "$snap" in
  [0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]T[0-9][0-9][0-9][0-9][0-9][0-9]Z) ;;
  *) echo "stg-db-restore: SNAP=<id> is required, like 20261208T101500Z. Snapshots: $(ls -1 "$stg_snap_dir" 2>/dev/null | sed 's/\.dump$//' | tr '\n' ' ')" >&2; exit 2 ;;
esac
file=$stg_snap_dir/$snap.dump
[ -f "$file" ] || { echo "stg-db-restore: no snapshot $snap in $stg_snap_dir" >&2; exit 2; }

proxy=""
work=$(mktemp -d)
cleanup() { [ -z "$proxy" ] || kill "$proxy" 2>/dev/null || true; rm -rf "$work"; }
trap cleanup EXIT INT TERM

open_db_proxy
echo "stg-db-restore: will drop the public schema of $STG_DB_APP's database and restore snapshot $snap ($(wc -c < "$file" | tr -d ' ') bytes)"
stop_machines
drop_public_sql "$work/drop.sql"
psql -X -q -1 -v ON_ERROR_STOP=1 "$superuser" -f "$work/drop.sql"
stg_pg pg_restore --exit-on-error -d "$(stg_url)" < "$file"
echo "stg-db-restore: snapshot $snap restored"
start_machines
