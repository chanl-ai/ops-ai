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

# Prints the migration files at commit $1 that origin/develop, origin/main and origin/release/* lack (the caller sets
# `root`), and returns 3 with nothing printed when origin/develop is not fetched. Staging has one database, and a
# prototype app shares it, so stg_deploy.sh and stg_prototype.sh both refuse a commit this prints anything for.
stg_migration_files() { git -C "$root" ls-tree -r --name-only "$1" | { grep '/migrations/versions/.*\.py$' || true; }; }
stg_new_migrations() {
  stg_nm_trunks=$(git -C "$root" for-each-ref --format='%(refname)' refs/remotes/origin/develop refs/remotes/origin/main 'refs/remotes/origin/release/*')
  case "$stg_nm_trunks" in *origin/develop*) ;; *) return 3 ;; esac
  stg_nm_known=$(mktemp)
  for stg_nm_t in $stg_nm_trunks; do stg_migration_files "$stg_nm_t" >> "$stg_nm_known"; done
  stg_migration_files "$1" | { grep -vxFf "$stg_nm_known" || true; }
  rm -f "$stg_nm_known"
}

stg_require_confirm() {
  [ "${CONFIRM:-}" = staging ] || { echo "staging: this changes the staging database; rerun with CONFIRM=staging" >&2; exit 2; }
}

# A script that has no dry run would do the real thing for a caller who asked to see it first.
stg_refuse_dry() {
  case "${DRY:-0}" in 0) ;; *) echo "$1: DRY=$DRY is refused: this has no dry run, and nothing was changed" >&2; exit 2 ;; esac
}

# psql reads these when the URL leaves a field out, and PGHOSTADDR and PGSERVICE can send the connection to an address the
# URL does not name. Refused like STG_DB_DIRECT_URL, not unset: a caller who set one expects that server, and unsetting
# it would send the statements to a different one than they asked for. Set but empty counts: the check is `set`, not
# `non-empty`. Takes no config, so stg_deploy.sh also runs it before the build. pg_dump and pg_restore run in docker,
# which passes none of these through.
stg_refuse_pg_env() {
  for stg_pg_var in PGHOST PGHOSTADDR PGPORT PGDATABASE PGUSER PGPASSWORD PGPASSFILE PGSERVICE PGSERVICEFILE PGSSLMODE PGOPTIONS; do
    if eval "[ -n \"\${$stg_pg_var+set}\" ]"; then
      echo "staging: $stg_pg_var is set in the environment, and psql would read it and could reach a server the database URL file does not name; unset it and rerun" >&2
      exit 2
    fi
  done
}

# Sets `pin`: the commit an open release PR pins staging to, empty when there is no pin file. A pin file that exists but
# cannot be read (a dangling link counts) may hold one, so the run stops rather than reading it as no pin.
stg_read_pin() {
  pin=""
  stg_pin_file=$stg_conf/staging-pin
  if [ -e "$stg_pin_file" ] || [ -L "$stg_pin_file" ]; then
    pin=$(cat "$stg_pin_file") || {
      echo "staging: $stg_pin_file exists but cannot be read; fix its permissions before a run" >&2; exit 2; }
  fi
}

# Every path to the database goes through here, so this is the one check of which database it is: the app names from
# staging.env and the attach URL from the same folder. A database URL from the environment is refused, not ignored: a
# caller who set one expects that database, and would otherwise drop staging's.
stg_require_staging_db() {
  stg_require_staging_app
  stg_refuse_pg_env
  if [ -n "${STG_DB_DIRECT_URL:-}" ]; then
    echo "staging: STG_DB_DIRECT_URL is not read; the database is the attach of $STG_DB_APP named in $stg_file. Unset it" >&2
    exit 2
  fi
  # psql given an empty or broken URL falls back to the local default database, so the drop would land there.
  stg_db_url_file=$stg_conf/staging-db-url.txt
  stg_db_name=""
  [ ! -f "$stg_db_url_file" ] || stg_db_name=$(sed -nE \
    '1s#^postgres(ql)?://[^@/[:space:]]+@[^@/[:space:]]+/([A-Za-z0-9_-]+)(\?[^[:space:]]*)?$#\2#p' "$stg_db_url_file")
  if [ -z "$stg_db_name" ] || [ "$(grep -c . "$stg_db_url_file")" != 1 ]; then
    echo "staging: $stg_db_url_file is missing, empty or not one postgres://user:password@host/database line; nothing was opened" >&2
    exit 2
  fi
}

# Sets `proxy` (pid, empty when none) and `superuser` (the attach's URL pointed at the proxy). Fails, and the caller's
# cleanup runs, when the port already answers before the proxy starts (another process would take every statement),
# when `fly proxy` exits before the port answers, or when the port never answers.
open_db_proxy() {
  stg_require_staging_db
  proxy_port=${STG_PROXY_PORT:-15433}
  if python3 -c 'import socket,sys; socket.create_connection(("127.0.0.1", int(sys.argv[1])), 1)' "$proxy_port" 2>/dev/null; then
    echo "staging: port $proxy_port already answers, so it is not fly proxy's; stop what holds it or set STG_PROXY_PORT" >&2
    return 1
  fi
  fly proxy "$proxy_port:5432" -a "$STG_DB_APP" >/dev/null 2>&1 &
  proxy=$!
  up=0
  for _ in $(seq 30); do
    if nc -z 127.0.0.1 "$proxy_port" 2>/dev/null; then up=1; break; fi
    if ! kill -0 "$proxy" 2>/dev/null; then
      rc=0; wait "$proxy" || rc=$?
      proxy=""
      echo "staging: fly proxy to $STG_DB_APP exited ($rc) before port $proxy_port answered" >&2
      return 1
    fi
    sleep 1
  done
  if [ "$up" != 1 ]; then
    echo "staging: fly proxy to $STG_DB_APP never answered on port $proxy_port in 30 seconds" >&2
    return 1
  fi
  # The attach's URL with the proxy's address; read from the file, never echoed.
  superuser=$(sed -E "s#@[^/]+/#@127.0.0.1:$proxy_port/#; s#\?.*##" "$stg_db_url_file")
  case "$superuser" in
    postgres*://*@127.0.0.1:"$proxy_port"/"$stg_db_name") ;;
    *) echo "staging: the database URL does not point at the proxy on port $proxy_port and database $stg_db_name; nothing was changed" >&2
       return 1 ;;
  esac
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

# Guards the drop: a machine still running keeps connections and writes into a schema being dropped, so a failed list
# or stop ends the run before anything is dropped. A list that succeeds with no machine ids also ends it: an app with
# none looks the same as a list that came back empty by mistake, and nothing would have been stopped.
stop_machines() {
  machines=$(fly machine list -a "$STG_APP" -q) || {
    echo "staging: could not list $STG_APP's machines; nothing was dropped" >&2; return 1; }
  case $machines in
    *[![:space:]]*) ;;
    *) echo "staging: $STG_APP lists no machines, so nothing would be stopped before the drop; nothing was dropped. Check the app name, or deploy it first with make stg-deploy" >&2
       return 1 ;;
  esac
  for m in $machines; do
    fly machine stop "$m" -a "$STG_APP" >/dev/null || {
      echo "staging: machine $m of $STG_APP did not stop; nothing was dropped. Start any that did stop with: fly machine start <id> -a $STG_APP" >&2
      return 1
    }
  done
}
start_machines() { for m in $(fly machine list -a "$STG_APP" -q); do fly machine start "$m" -a "$STG_APP" >/dev/null 2>&1 || true; done; }
