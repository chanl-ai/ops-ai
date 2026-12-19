#!/usr/bin/env bash
# Takes a story's videos one at a time:  take.sh STORY [N...]   (every video of the story when no N is given)
# For each: delete what an earlier take left on the team, scrub (fail if any row outside the seed and the story's own would
# be filmed), record, delete again whatever the outcome, then check the files and print the video's findings count
# (check_video.py, which also fails on a bug or privacy finding the story does not list as known). `make video` runs
# this after its rehearsal gate. VIDEO_PY is the python command, VIDEO_HEADED=1 shows the browser, VIDEO_ORIGIN picks another console,
# VIDEO_BRAND=<file> draws the captions, outline, logo and names in that brand (scripts/videos/brands/ops-ai.json is the example);
# its appName and logo also go in the console header and team avatar. VIDEO_PLAIN=1 draws no caption, outline or corner logo.
set -uo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
PY=${VIDEO_PY:-python3}
RUN=${VIDEO_RUN_DIR:?take.sh: VIDEO_RUN_DIR is not set; run it through make video}
STORY=${1:?usage: take.sh STORY [N...]}
shift

team() { $PY "$HERE/demo_team.py" --run-dir "$RUN" ${VIDEO_ORIGIN:+--origin "$VIDEO_ORIGIN"} "$@"; }
record() {
  node "$HERE/record.mjs" "$STORY" --video "$1" --out "$OUT" ${VIDEO_HEADED:+--headed} ${VIDEO_ORIGIN:+--origin "$VIDEO_ORIGIN"} ${VIDEO_BRAND:+--brand "$VIDEO_BRAND"} ${VIDEO_PLAIN:+--plain}
}

# A brand file that is missing or wrong stops the run here, before anything on the team is cleaned or recorded.
if [ -n "${VIDEO_BRAND:-}" ]; then node "$HERE/record.mjs" --check-brand "$VIDEO_BRAND" || exit 1; fi

numbers=("$@")
if [ ${#numbers[@]} -eq 0 ] || [ -z "${numbers[0]}" ]; then
  read -ra numbers <<<"$($PY "$HERE/story.py" numbers "$STORY")"
fi
[ ${#numbers[@]} -gt 0 ] || { echo "take: $STORY lists no videos" >&2; exit 1; }
OUT=$RUN/$($PY "$HERE/story.py" plan "$STORY" "${numbers[0]}" | $PY -c 'import json,sys; print(json.load(sys.stdin)["series"])')

# An interrupted take still removes what it made.
trap 'team clean "$STORY" --confirm >/dev/null 2>&1; exit 130' INT TERM

status=0
for n in "${numbers[@]}"; do
  echo "== video $n of $STORY"
  team clean "$STORY" --confirm || { echo "FAIL video $n: clean before the take failed" >&2; status=1; continue; }
  team scrub "$STORY" || { echo "FAIL video $n: scrub found rows the video would show" >&2; status=1; continue; }
  record "$n"
  recorded=$?
  team clean "$STORY" --confirm || echo "WARN clean after video $n failed; run make video-clean STORY=$STORY CONFIRM=1" >&2
  if [ "$recorded" -ne 0 ]; then
    status=1
    continue
  fi
  $PY "$HERE/check_video.py" "$STORY" --run-dir "$RUN" --n "$n" || status=1
done
exit $status
