#!/bin/sh
# Whether the release before can run on the database this deploy left: sh rollback_safe.sh <release before> <this deploy>.
# Exit 0 when no migration file differs between the two commits; 1, printing the files, when one does; 2 when the
# commits cannot be compared. Read by deploy-staging.yml before it swaps the machine back.
#
# Migrations do not roll back, and a service refuses to start on a database that records none of its build's revisions
# (ops_store.schema_version.require_current_schema). Swapping to the older image after a migration leaves its services
# restarting in a loop, which is worse than the failed deploy it was meant to undo.
set -eu
[ $# = 2 ] || { echo "usage: rollback_safe.sh <release before> <this deploy>" >&2; exit 2; }
changed=$(git diff --name-only "$1" "$2" -- ':(glob)**/migrations/versions/*.py') \
  || { echo "rollback_safe: cannot compare $1 with $2" >&2; exit 2; }
[ -z "$changed" ] || { printf '%s\n' "$changed"; exit 1; }
