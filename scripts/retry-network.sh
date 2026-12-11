#!/usr/bin/env bash
# Runs a command that fetches over the network until it succeeds, for the outages a runner cannot avoid: on 2026-12-11
# packages.microsoft.com answered apt with 403 for minutes at a time and Docker Hub answered pulls with 500 and token
# timeouts. Any failure is retried, since apt exits 100 and docker 1 whatever went wrong; the HTTP status in the
# command's output is only named in the log line, so a reader sees which outage it was without opening the log above.
#
#   retry-network.sh [-n TRIES] [-s STEP] [-l LABEL] -- command [args...]
#
# It waits STEP, 2*STEP, ... seconds between tries: the defaults (6 tries, 20s) wait 5 minutes in all, which a job with
# a 20 minute limit (store-mssql) can afford beside the minute or so each try takes. Prints a ::warning:: per failed try
# and, after the last, one ::error:: line with the status, and exits 1.
set -uo pipefail

tries=6
step=20
label=""
while getopts "n:s:l:" opt; do
  case "$opt" in
    n) tries=$OPTARG ;;
    s) step=$OPTARG ;;
    l) label=$OPTARG ;;
    *) echo "usage: retry-network.sh [-n TRIES] [-s STEP] [-l LABEL] -- command [args...]" >&2; exit 2 ;;
  esac
done
shift $((OPTIND - 1))
[ $# -gt 0 ] || { echo "retry-network.sh: no command given" >&2; exit 2; }
label=${label:-$*}

log=$(mktemp)
trap 'rm -f "$log"' EXIT

for try in $(seq "$tries"); do
  "$@" 2>&1 | tee "$log"
  rc=${PIPESTATUS[0]}
  [ "$rc" -eq 0 ] && exit 0
  status=$(grep -aoE '[45][0-9]{2} +[A-Z][a-z]+( [A-Z][a-z]+)*' "$log" | tail -1 | tr -s ' ')
  if [ -n "$status" ]; then reason="exit $rc, HTTP $status"; else reason="exit $rc, no HTTP status"; fi
  if [ "$try" -lt "$tries" ]; then
    delay=$((try * step))
    echo "::warning::$label failed (try $try of $tries, $reason); retrying in ${delay}s"
    sleep "$delay"
  else
    echo "::error::$label failed after $tries tries ($reason)"
    exit 1
  fi
done
