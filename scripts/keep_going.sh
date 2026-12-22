#!/usr/bin/env bash
# One verify check, run so that a failure is recorded instead of stopping the run: python-verify runs every
# check through this and fails at the end listing each one that failed, so one red never hides the reds after it.
#
#   scripts/keep_going.sh <list-file> <command> [args...]   run a check; on failure append it to <list-file>
#   scripts/keep_going.sh --report <list-file>              print every failed check and exit 1 if there was one
#
# On GitHub Actions a failed check is also written as an annotation of the job and, at --report, to the job summary:
# the log of a failed run is not always readable (`gh run view --log-failed` printed nothing for 2 of 2 failed queue
# runs tried), while annotations are read through the API and shown on the run page.
set -uo pipefail

# A workflow command carries its message on one line, with % and line breaks written as escapes.
workflow_escape() {
  local s=$1
  s=${s//'%'/'%25'}
  s=${s//$'\r'/'%0D'}
  s=${s//$'\n'/'%0A'}
  printf '%s' "$s"
}

if [ "${1:-}" = "--report" ]; then
  list="$2"
  if [ -s "$list" ]; then
    echo "verify: $(wc -l <"$list" | tr -d ' ') check(s) failed:"
    sed 's/^/  - /' "$list"
    if [ "${GITHUB_ACTIONS:-}" = true ] && [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
      {
        echo "### $(wc -l <"$list" | tr -d ' ') check(s) failed"
        # A backtick in a command would end its code span, so it is shown as an apostrophe.
        while IFS= read -r line; do printf -- '- `%s`\n' "${line//\`/\'}"; done <"$list"
      } >>"$GITHUB_STEP_SUMMARY"
    fi
    rm -f "$list"
    exit 1
  fi
  rm -f "$list"
  echo "verify: every check passed"
  exit 0
fi
list="$1"
shift
"$@"
code=$?
if [ "$code" -ne 0 ]; then
  entry="$* (exit $code) [in $PWD]"
  echo "$entry" >>"$list"
  if [ "${GITHUB_ACTIONS:-}" = true ]; then
    echo "::error title=Check failed::$(workflow_escape "$entry")"
  fi
fi
exit 0
