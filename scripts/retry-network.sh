#!/usr/bin/env bash
# Runs a command that fetches over the network until it succeeds: the one retry owner of the pipeline, so one outage
# clears for every step alike (scripts/check_network_retries.py fails a workflow step that fetches without it). On
# 2026-12-11 packages.microsoft.com answered apt with 403 for minutes at a time and Docker Hub answered pulls with 500
# and token timeouts. Any failure is retried, since apt exits 100 and docker 1 whatever went wrong; the HTTP status in
# the command's output is only named in the log line, so a reader sees which outage it was without opening the log.
#
#   retry-network.sh [-n TRIES] [-s STEP] [-t LIMIT] [-l LABEL] -- command [args...]
#
# Waits STEP, 2*STEP, ... seconds between tries. Each try may run LIMIT seconds; then `timeout` stops it and its whole
# process group (a stalled apt or a Docker Hub token timeout never exits) and the try counts as failed. OPS_RETRY_TRY_
# TIMEOUT_S, when set, replaces every LIMIT (a test sets it to 1). Prints a ::warning:: per failed try and, after the
# last, one "::error::infrastructure: <step> failed after N tries" line with the status or "timed out after Ns", so a
# reader sees at once that the outage and not the change failed the job, and exits 1.
#
# One step holds a job for at most TRIES*LIMIT + STEP*(1+2+...+TRIES-1) seconds. The defaults (4 tries, 15 s, 60 s) are
# 4*60 + 90 = 330 s. store-mssql has three retried steps and a 30 minute limit; each passes what its fetch needs:
#   compose pull of OPA and the mail servers  -n 4 -t 40   4*40 + 90  = 250 s
#   the SQL Server image pull                 defaults              = 330 s
#   the ODBC driver install                   -n 6 -s 20 -t 40  6*40 + 300 = 540 s
# 1120 s in all, 18.7 minutes, if every try of all three ran to its limit. An outage answers at once and costs the
# waits only: 90 + 90 + 300 s. When every try fails, the last ::error:: line comes inside the job's 30 minutes, so the
# failure is named and not cancelled. The slowest unit's own work is about 13 minutes, so an outage that clears at the
# last try of all three steps leaves that unit past 30 minutes; the other units take 2 to 7 minutes and fit.
set -uo pipefail

tries=4
step=15
limit=60
label=""
while getopts "n:s:t:l:" opt; do
  case "$opt" in
    n) tries=$OPTARG ;;
    s) step=$OPTARG ;;
    t) limit=$OPTARG ;;
    l) label=$OPTARG ;;
    *) echo "usage: retry-network.sh [-n TRIES] [-s STEP] [-t LIMIT] [-l LABEL] -- command [args...]" >&2; exit 2 ;;
  esac
done
shift $((OPTIND - 1))
[ $# -gt 0 ] || { echo "retry-network.sh: no command given" >&2; exit 2; }
label=${label:-$*}
limit=${OPS_RETRY_TRY_TIMEOUT_S:-$limit}

# GNU coreutils: `timeout` on the runner, `gtimeout` where Homebrew installed it as that. Without --foreground it puts
# itself in its own process group and signals all of it, so a child of the command does not outlive the try.
stop=$(command -v timeout || command -v gtimeout) || { echo "retry-network.sh: needs timeout (coreutils)" >&2; exit 2; }

log=$(mktemp)
trap 'rm -f "$log"' EXIT

for try in $(seq "$tries"); do
  started=$SECONDS
  "$stop" --kill-after=5 "$limit" "$@" 2>&1 | tee "$log"
  rc=${PIPESTATUS[0]}
  [ "$rc" -eq 0 ] && exit 0
  # The code must not follow another digit (an address or a size such as 1500 Bytes is not a status); the character
  # that bounds it on the left is part of grep's match, so sed drops it.
  status=$(grep -aoE '(^|[^0-9])[45][0-9]{2} +[A-Z][a-z]+( [A-Z][a-z]+)*' "$log" | tail -1 | sed -E 's/^[^0-9]+//' | tr -s ' ')
  # 124 is the limit; 137 is the KILL that follows it when the command ignored the first signal, and counts as the limit
  # only after the whole limit has passed (a command killed by the kernel for memory exits 137 too).
  if [ "$rc" -eq 124 ] || { [ "$rc" -eq 137 ] && [ $((SECONDS - started)) -ge "$limit" ]; }; then
    reason="timed out after ${limit}s"
  elif [ -n "$status" ]; then
    reason="exit $rc, HTTP $status"
  else
    reason="exit $rc, no HTTP status"
  fi
  if [ "$try" -lt "$tries" ]; then
    delay=$((try * step))
    echo "::warning::$label failed (try $try of $tries, $reason); retrying in ${delay}s"
    sleep "$delay"
  else
    echo "::error::infrastructure: $label failed after $tries tries ($reason)"
    exit 1
  fi
done
