# Sourced (after stg_env.sh) by stg_deploy.sh, stg_db_reset.sh and stg_db_restore.sh: the staging database's one set of
# helpers. A script that sources it owns `proxy` and `superuser` and kills `proxy` in its own cleanup.
#
# Snapshots are pg_dump files (custom format) in $stg_conf/staging-snapshots, newest three kept. Chosen over Fly volume
# snapshots: a dump restores into the running cluster with one command and is the same on a throwaway local Postgres
# (the proof in docs/deploy/fly-staging.md), while a volume snapshot restores only into a new volume, which means a new
# Postgres machine and a new attach URL. pg_dump and pg_restore run in the cluster's own major version (docker), since
# a client older than the server refuses to dump it.
stg_pg_image=${STG_PG_IMAGE:-pgvector/pgvector:pg18}
stg_snap_keep=${STG_SNAP_KEEP:-3}
stg_snap_dir=$stg_conf/staging-snapshots

# The prefix check in stg_env.sh admits any app named like staging, and a value already in the environment wins over
# the file. Destructive commands accept only the names the file itself holds.
stg_require_staging_app() {
  file_app=$(grep '^STG_APP=' "$stg_file" | tail -1 | cut -d= -f2-)
  file_db=$(grep '^STG_DB_APP=' "$stg_file" | tail -1 | cut -d= -f2-)
  if [ "$STG_APP" != "$file_app" ] || [ "$STG_DB_APP" != "$file_db" ]; then
    echo "staging: STG_APP and STG_DB_APP must be exactly the names in $stg_file; refusing '$STG_APP' / '$STG_DB_APP'" >&2
    exit 2
  fi
  case "$STG_APP $STG_DB_APP" in
    *[Pp][Rr][Oo][Dd]*) echo "staging: refusing an app whose name says prod" >&2; exit 2 ;;
  esac
}

stg_require_confirm() {
  [ "${CONFIRM:-}" = staging ] || { echo "staging: this changes the staging database; rerun with CONFIRM=staging" >&2; exit 2; }
}

# Sets `proxy` (pid, empty when none) and `superuser` (the attach's URL pointed at the proxy). STG_DB_DIRECT_URL names a
# database to use as is, so the snapshot and restore can be proved on a local throwaway Postgres.
open_db_proxy() {
  if [ -n "${STG_DB_DIRECT_URL:-}" ]; then
    superuser=$STG_DB_DIRECT_URL
    return 0
  fi
  proxy_port=${STG_PROXY_PORT:-15433}
  fly proxy "$proxy_port:5432" -a "$STG_DB_APP" >/dev/null 2>&1 &
  proxy=$!
  for _ in $(seq 30); do nc -z 127.0.0.1 "$proxy_port" 2>/dev/null && break; sleep 1; done
  # The attach's URL with the proxy's address; read from the file, never echoed.
  superuser=$(sed -E "s#@[^/]+/#@127.0.0.1:$proxy_port/#; s#\?.*##" "$stg_conf/staging-db-url.txt")
}

# The same URL as a container reaches it: the host's loopback is host.docker.internal there.
stg_url() { printf %s "$superuser" | sed -E 's#@(127\.0\.0\.1|localhost):#@host.docker.internal:#'; }
stg_pg() { docker run --rm -i --add-host=host.docker.internal:host-gateway "$stg_pg_image" "$@"; }

# Takes a snapshot into $stg_snap_dir, prunes to the newest $stg_snap_keep, sets snap_id. Needs `superuser`.
snapshot_take() {
  mkdir -p "$stg_snap_dir" && chmod 700 "$stg_snap_dir"
  snap_id=$(date -u +%Y%m%dT%H%M%SZ)
  part="$stg_snap_dir/$snap_id.dump.part"
  if ! stg_pg pg_dump -Fc "$(stg_url)" >"$part" || [ ! -s "$part" ]; then
    rm -f "$part"; echo "staging: the snapshot failed; nothing was changed" >&2; return 1
  fi
  chmod 600 "$part"; mv "$part" "$stg_snap_dir/$snap_id.dump"
  total=$(ls -1 "$stg_snap_dir" | grep -c '\.dump$' || true)
  if [ "$total" -gt "$stg_snap_keep" ]; then
    ls -1 "$stg_snap_dir" | grep '\.dump$' | sort | sed -n "1,$((total - stg_snap_keep))p" | while read -r old; do
      rm -f "$stg_snap_dir/$old"
    done
  fi
  echo "staging: snapshot $snap_id saved (last $stg_snap_keep kept); undo with make stg-db-restore SNAP=$snap_id CONFIRM=staging"
}

# Empties the database's public schema, which holds every service's tables and the vector extension.
drop_public_sql() {
  cat >"$1" <<'SQL'
DROP SCHEMA public CASCADE;
CREATE SCHEMA public;
GRANT USAGE ON SCHEMA public TO PUBLIC;
SQL
}

stop_machines() { for m in $(fly machine list -a "$STG_APP" -q); do fly machine stop "$m" -a "$STG_APP" >/dev/null || true; done; }
start_machines() { for m in $(fly machine list -a "$STG_APP" -q); do fly machine start "$m" -a "$STG_APP" >/dev/null 2>&1 || true; done; }
