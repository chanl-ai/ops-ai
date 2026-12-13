#!/usr/bin/env bash
# Runs a command that fetches over the network until it succeeds: the one retry owner of the pipeline, so one outage
# clears for every step alike (scripts/check_network_retries.py fails a workflow step that fetches without it). On
# 2026-12-11 packages.microsoft.com answered apt with 403 for minutes at a time and Docker Hub answered pulls with 500
# and token timeouts. Any failure is retried, since apt exits 100 and docker 1 whatever went wrong; the HTTP status in
# the command's output is only named in the log line, so a reader sees which outage it was without opening the log.
#
#   retry-network.sh [-n TRIES] [-s STEP] [-t LIMIT] [-l LABEL] -- command [args...]
#
# Waits STEP, 2*STEP, ... seconds between tries. Each try may run LIMIT seconds; then every process it started is
# stopped (see "The limit" below) and the try counts as failed. OPS_RETRY_TRY_TIMEOUT_S, when set, replaces every LIMIT,
# so a test can end a hang in seconds. The command's standard input is empty. Prints a ::warning:: per failed try and,
# after the last, one "::error::infrastructure: <step> failed after N tries" line with the status or "timed out after
# Ns", so a reader sees at once that the outage and not the change failed the job, and exits 1.
#
# No apt-get on the host. A command whose program is `apt-get` (alone or behind `sudo`) on a host with none, which is a
# Mac running `make ci-local`, is not run and not retried: one ::notice:: line names the step and the command, and the
# script exits 0, since the tools the step installs come from the host's own package manager there. Every other command
# that is missing still fails the step, and a host that has apt-get is unchanged.
#
# The limit. A stalled apt or a Docker Hub token timeout never exits. `timeout` signals one process group, and a child
# that left it (its own session, a daemon, the command sudo runs) went on holding the output pipe, so the step waited
# for it: 15 s on a 3 s limit. So a watchdog reads the process table once a second, remembers every descendant of the
# try wherever its group or session is, and at the limit sends it TERM, waits up to 3 s, then KILL. Only `ps`, `awk`
# and `sleep` are used, the same on the Ubuntu runner and on macOS (which has no setsid). sudo relays TERM to its
# command; if a root-owned process outlives KILL, `sudo -n kill` ends it.
#
# One step holds a job for at most TRIES*(LIMIT+3) + STEP*(1+2+...+TRIES-1) seconds. The defaults (4 tries, 15 s, 60 s)
# are 4*63 + 90 = 342 s. store-mssql has three retried steps and a 30 minute limit; each passes what its fetch needs:
#   compose pull of OPA and the mail servers  -n 4 -t 40   4*43 + 90  = 262 s
#   the SQL Server image pull                 defaults              = 342 s
#   the ODBC driver install                   -n 6 -s 20 -t 40  6*43 + 300 = 558 s
# 1162 s in all, 19.4 minutes, if every try of all three ran to its limit. An outage answers at once and costs the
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
case "$limit" in
  '' | *[!0-9]* | 0) echo "retry-network.sh: the limit must be a whole number of seconds above 0, not '$limit'" >&2; exit 2 ;;
esac

# An apt step has nothing to do on a host with no apt-get. `make ci-local` runs the workflow's own step text on a Mac, where
# `sudo apt-get update` asked for a password and ended in "infrastructure: apt update failed after 4 tries"; the tools the
# step installs (pandoc, Tesseract) come from the host's own package manager there. The program is the first word that is
# not `sudo`, an option of it or a NAME=value; a `bash -c` that runs apt inside is not looked into. Any other missing
# command is a failure like any other, and where apt-get exists nothing here changes. Under GITHUB_ACTIONS nothing is
# skipped: a runner without apt-get has lost the packages its job installs, and the step must fail there.
program=""
for word in "$@"; do
  case "$word" in
    sudo | -* | *=*) ;;
    *) program=$word; break ;;
  esac
done
if [ "$program" = apt-get ] && [ "${GITHUB_ACTIONS:-}" != true ] && ! command -v apt-get >/dev/null 2>&1; then
  echo "::notice::$label skipped: apt-get is not on this host, so $* is not run; its packages come from this host's own package manager"
  exit 0
fi

# The watchdog's clock sleeps by path: tests put a stand-in `sleep` on PATH that returns at once (the wait between tries
# uses it), and `command -p sleep` never finishes in a background job under the bash 3.2 that macOS ships.
nap=/bin/sleep
[ -x "$nap" ] || nap=/usr/bin/sleep

log=$(mktemp)
hit="$log.limit"
trap 'rm -f "$log" "$hit"' EXIT

# The pids below $1 (not $1), one per line, from one snapshot of the process table. A process that left the try's group
# or session is still its parent's child here.
below() {
  ps -A -o pid= -o ppid= | awk -v root="$1" '
    { kids[$2] = kids[$2] " " $1 }
    END {
      queue[1] = root; n = 1
      for (i = 1; i <= n; i++) {
        m = split(kids[queue[i]], k, " ")
        for (j = 1; j <= m; j++) { queue[++n] = k[j]; print k[j] }
      }
    }'
}

# Of the pids given, those still running. `ps -p` sees a root-owned process that `kill -0` is refused for; a zombie is
# dead (its parent has not collected it yet).
running() {
  local p state
  for p in "$@"; do
    state=$(ps -p "$p" -o stat= 2>/dev/null)
    if [ -n "$state" ] && [ "${state#Z}" = "$state" ]; then echo "$p"; fi
  done
}

# Ends the try at the limit and everything it started. $1 is the try's own pid; `hit` is the file whose existence tells
# the caller that the limit was reached. Its output goes nowhere, so the `sleep` it leaves behind when the try ends
# first holds no pipe of the step.
watchdog() {
  local seen=$1 p left
  for _ in $(seq "$limit"); do
    "$nap" 1
    seen=$(printf '%s\n%s\n' "$seen" "$(below "$1")" | sort -u)
  done
  : > "$hit"
  # shellcheck disable=SC2086 # one pid per word
  {
    kill -TERM $seen 2>/dev/null
    for _ in 1 2 3; do
      [ -z "$(running $seen)" ] && return 0
      "$nap" 1
    done
    left=$(running $seen)
    for p in $left; do left="$left $(below "$p")"; done
    kill -KILL $left 2>/dev/null
    left=$(running $left)
    [ -z "$left" ] || sudo -n kill -KILL $left 2>/dev/null
  }
  return 0
}

for try in $(seq "$tries"); do
  rm -f "$hit"
  # The try's output is shown as it comes and kept in $log, which names the HTTP status when the try fails.
  ( "$@" 2>&1 | tee "$log"; exit "${PIPESTATUS[0]}" ) &
  pid=$!
  watchdog "$pid" >/dev/null 2>&1 &
  watching=$!
  wait "$pid" 2>/dev/null
  rc=$?
  # A watchdog that has begun stopping the try is let finish, since its KILL round is what ends a try that ignored TERM.
  if [ ! -e "$hit" ]; then kill "$watching" 2>/dev/null; fi
  wait "$watching" 2>/dev/null
  [ "$rc" -eq 0 ] && exit 0
  status=$(grep -aoE '(^|[^0-9])[45][0-9]{2} +[A-Z][a-z]+( [A-Z][a-z]+)*' "$log" | tail -1 | sed -E 's/^[^0-9]+//' | tr -s ' ')
  if [ -e "$hit" ]; then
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
