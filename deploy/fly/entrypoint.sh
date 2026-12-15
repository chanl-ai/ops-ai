#!/bin/sh
# The container's main process: the process host, in the foreground, with the services OPS_ENABLED_SERVICES names.
# Given a command (Fly's release_command, `fly machine run ... <command>`), it runs that instead: Fly passes the release
# command to the image's entrypoint as arguments.
set -eu
. /app/deploy/fly/env.sh
[ "$#" = 0 ] || exec "$@"
: "${OPS_DATABASE_URL:?set OPS_DATABASE_URL, or attach Postgres so DATABASE_URL is set}"
mkdir -p "${OPS_FILES_DIR:-/data/files}" "${OPS_KB_FILES_DIR:-/data/kb-files}"
# The volume holds every customer file and is mounted for the whole machine, so the converter's unprivileged account
# (deploy/fly/processes.toml) cannot be kept off it by an unmount. Root's processes read it; no other account may.
[ ! -d /data ] || { chown root:root /data; chmod 0700 /data; }
# The risk lab's job folder (OPS_RISK_LAB_WORK in processes.toml). The lab makes it 0700 only when it does not exist yet; a
# folder that does keeps the mode of whoever made it, and /tmp is shared with the converter's account.
mkdir -p /tmp/risk-lab && chown root:root /tmp/risk-lab && chmod 0700 /tmp/risk-lab
exec python3 /app/deploy/host/ops_host.py "${OPS_HOST_CONFIG:-/app/deploy/fly/processes.toml}"
