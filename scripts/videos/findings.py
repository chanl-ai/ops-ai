"""What a take showed that a viewer could trip on: one line per finding, written next to the mp4.

    findings.py check STORY [--n N] [--run-dir DIR]

Three files feed a video's findings:
  <series>/<n>-<name>.findings.json   the recorder's scripted checks: console errors, failed requests, raw ids and
                                      placeholders on screen, clipped or off-screen text, a red error, a slow step
  <series>/<n>-<name>.review.yaml     what a person reading the contact sheets added (confusing wording and the like)
  <story>.known.yaml                  findings the story accepts, each with a reason; it sits beside the story file and
                                      does not void the rehearsal stamp
Each is a list of {t, kind, severity, what}; a known entry is {video, match, kind, why} with `video` and `kind` optional
and `match` a case-insensitive part of the line. The result is <n>-<name>.findings.md, a line per finding:
`- 0:03 [bug, high] what a person sees`. A bug or privacy finding that is not known fails the check; a UX finding
never does.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import story as stories  # noqa: E402

DEFAULT_RUN_DIR = Path(os.environ.get("VIDEO_RUN_DIR") or HERE.parent.parent / ".run" / "videos")
KINDS = {"bug": "bug", "privacy": "privacy", "ux": "UX"}
FAILS = {"bug", "privacy"}
ORDER = ["bug", "privacy", "UX"]


def stamp(t: float) -> str:
    whole = int(t)
    return f"{whole // 60}:{whole % 60:02d}"


def _rows(path: Path, stem: str) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    loaded = yaml.safe_load(path.read_text()) or []  # JSON is YAML
    if not isinstance(loaded, list):
        raise SystemExit(f"FAIL findings {stem}: {path.name} must be a list")
    out = []
    for row in loaded:
        kind = KINDS.get(str(row.get("kind", "")).lower())
        if kind is None or not row.get("what"):
            raise SystemExit(
                f"FAIL findings {stem}: {path.name} has an entry without a kind (bug, UX, privacy) or a line: {row}"
            )
        out.append(
            {
                "t": float(row.get("t") or 0),
                "kind": kind,
                "severity": str(row.get("severity") or "medium"),
                "what": str(row["what"]),
            }
        )
    return out


def known_for(story_path: Path) -> list[dict[str, Any]]:
    stem = story_path.name.removesuffix(".yaml").removesuffix(".yml")
    path = story_path.with_name(f"{stem}.known.yaml")
    entries = yaml.safe_load(path.read_text()) if path.exists() else []
    out = []
    for entry in entries or []:
        if not entry.get("match") or not entry.get("why"):
            raise SystemExit(f"FAIL {path.name}: a known finding needs `match` and `why`: {entry}")
        out.append(entry)
    return out


def report(story_arg: str, story: dict[str, Any], n: int, stem: str, where: Path) -> tuple[list[str], list[str]]:
    """(lines to print, failures) for one video. Writes <stem>.findings.md beside the mp4."""
    raw = where / f"{stem}.findings.json"
    if not raw.exists():
        return [], [f"FAIL findings {stem}: the recorder wrote no {raw.name}; record the video again"]
    rows = sorted(_rows(raw, stem) + _rows(where / f"{stem}.review.yaml", stem), key=lambda r: r["t"])
    known = [k for k in known_for(stories.path_of(story_arg)) if k.get("video") in (None, n)]
    used: set[int] = set()
    fails: list[str] = []
    lines = []
    counts: dict[str, int] = {}
    accepted = 0
    for row in rows:
        counts[row["kind"]] = counts.get(row["kind"], 0) + 1
        why = None
        for i, entry in enumerate(known):
            if (
                entry["match"].lower() in row["what"].lower()
                and entry.get("kind", row["kind"]).lower() == row["kind"].lower()
            ):
                used.add(i)
                why = entry["why"]
                break
        line = f"{stamp(row['t'])} [{row['kind']}, {row['severity']}] {row['what']}"
        if why:
            accepted += 1
            line += f" (known: {why})"
        elif row["kind"].lower() in FAILS:
            fails.append(f"FAIL finding {stem} {line}")
        lines.append(f"- {line}")
    sheet = [f"# Findings: {stem}", "", "Time in the video, [kind, severity], what a person sees.", ""]
    sheet += lines or ["No findings."]
    (where / f"{stem}.findings.md").write_text("\n".join(sheet) + "\n")
    kinds = ", ".join(f"{k} {counts[k]}" for k in [*ORDER, *sorted(set(counts) - set(ORDER))] if k in counts) or "none"
    out = [f"findings {stem}: {len(rows)} ({kinds}; known {accepted})"]
    for i, entry in enumerate(known):
        if i not in used and entry.get("video") == n:
            out.append(f"WARN known finding matches nothing in {stem}: {entry['match']!r}; delete it")
    return out, fails


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    check = sub.add_parser(
        "check", help="write <n>-<name>.findings.md and fail on a bug or privacy finding that is not known"
    )
    check.add_argument("story")
    check.add_argument("--n", type=int)
    check.add_argument("--run-dir", type=Path, default=DEFAULT_RUN_DIR)
    args = ap.parse_args()
    story = stories.load(args.story)
    where = args.run_dir / story["series"]
    failed = False
    for v in sorted(story.get("videos") or [], key=lambda v: v["n"]):
        if args.n is not None and v["n"] != args.n:
            continue
        lines, fails = report(args.story, story, v["n"], f"{v['n']}-{v['name']}", where)
        for line in [*lines, *fails]:
            print(line)
        failed = failed or bool(fails)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
