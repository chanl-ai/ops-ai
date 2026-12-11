#!/bin/sh
# make stg-db-snapshot: a pg_dump copy of staging's database into ~/.config/ops-ai/staging-snapshots, newest 3 kept
# (deploy/fly/stg_db.sh). stg-db-reset and a stg-deploy with STG_ALLOW_NEW_MIGRATIONS=1 take one on their own.
set -eu
root=$(cd "$(dirname "$0")/../.." && pwd)
. "$root/deploy/fly/stg_env.sh"
. "$root/deploy/fly/stg_db.sh"
stg_require_staging_app
proxy=""
trap '[ -z "$proxy" ] || kill "$proxy" 2>/dev/null || true' EXIT INT TERM
open_db_proxy
snapshot_take
