#!/bin/sh
# Whether the release before can run on the database this deploy left: sh rollback_safe.sh <release before> <this deploy>.
# Exit 0 when this deploy added no migration file the release before lacks; 1, printing the files, when it did; 2 when
# the commits cannot be compared. Read by deploy-staging.yml before it swaps the machine back. The files are compared
# before the database is asked because that needs no connection and names the files for the job's summary; it sees only
# these two commits, so make stg-rollback then asks the database itself, which holds what any other deploy left too.
#
# Migrations do not roll back, and a service refuses to start on a database that records none of its build's revisions
# (ops_store.schema_version.require_current_schema). Swapping to the older image after a migration leaves its services
# restarting in a loop, which is worse than the failed deploy it was meant to undo. Only files this deploy added count:
# a deploy of an older commit over a newer one carries fewer migrations, and the newer image is the one that runs.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
case "${1:-}${2:-}" in
  ""|-*|*[!0-9A-Za-z._/-]*) echo "usage: rollback_safe.sh <release before> <this deploy>" >&2; exit 2 ;;
esac
[ $# = 2 ] || { echo "usage: rollback_safe.sh <release before> <this deploy>" >&2; exit 2; }
root=$(git rev-parse --show-toplevel)
# stg_db.sh holds the one list of migration files (stg_migration_files); it reads stg_conf only to name a snapshot folder.
stg_conf=unused
. "$here/stg_db.sh"
# A commit that does not resolve would list no files at all, which reads as safe.
before=$(git rev-parse --verify -q "$1^{commit}") && now=$(git rev-parse --verify -q "$2^{commit}") \
  || { echo "rollback_safe: cannot compare $1 with $2" >&2; exit 2; }
known=$(mktemp)
trap 'rm -f "$known"' EXIT
stg_migration_files "$before" > "$known"
added=$(stg_migration_files "$now" | { grep -vxFf "$known" || true; })
[ -z "$added" ] || { printf '%s\n' "$added"; exit 1; }
