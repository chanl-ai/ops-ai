"""Checks a story's video before anyone watches it: what a viewer could read in it, and a contact sheet to look at.

    check_video.py STORY [--n N] [--text-only] [--run-dir DIR] [--publish DIR]

The text a viewer can read is scanned for a home path, this machine's host name and user name (and any word in
VIDEO_FORBIDDEN, comma separated), `[test] ` rows and other test leftovers, and local addresses. It comes from the
story's captions and typed or pasted text and, unless --text-only, from the page text the recorder dumped beside each
frame.
Unless --text-only, each video's mp4 is also turned into one frame per second, tiled into contact sheets
(<series>/<n>-<name>.contact-01.png, ...), which are read by eye, and its findings are written beside it and counted
(findings.py): a bug or privacy finding the story does not list as known fails the check.
"""

from __future__ import annotations

import argparse
import getpass
import os
import re
import shutil
import socket
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE))

import findings  # noqa: E402
import story as stories  # noqa: E402

DEFAULT_RUN_DIR = Path(os.environ.get("VIDEO_RUN_DIR") or ROOT / ".run" / "videos")
# Built from parts so this file holds no path of its own.
HOME_PATH = re.compile("/(" + "Users" + "|" + "home" + ")/[A-Za-z]|~/" + "Projects")
# Placeholder words, a failed render, and another run's leftovers (docs/usecases/lib/capture_demo.mjs).
LEFTOVER = re.compile(
    r"\b(foo|lorem|ipsum|undefined|NaN|probe|seed walk|uc-?\d{3})\b"
    r"|Something went wrong|\bError:|IMAP intake [0-9a-f]{8}",
    re.IGNORECASE,
)
LOCAL = re.compile(r"localhost|127\.0\.0\.1")


def words(extra: str) -> list[tuple[str, str]]:
    """(kind, word) this machine and the caller name: its host name, its user name, and anything in VIDEO_FORBIDDEN."""
    out: list[tuple[str, str]] = []
    host = socket.gethostname()
    for name in {host, host.split(".")[0]}:
        if len(name) >= 4 and name.lower() != "localhost":
            out.append(("host name", name))
    user = getpass.getuser()
    if len(user) >= 3:
        out.append(("user name", user))
    out += [("host name", w.strip()) for w in extra.split(",") if w.strip()]
    home = str(Path.home())
    if home not in ("", "/"):
        out.append(("home path", home))
    return out


def scan(where: str, text: str, forbidden: list[tuple[str, str]], frames: bool) -> list[str]:
    found: list[str] = []

    def add(kind: str, hit: str) -> None:
        found.append(f"FAIL {kind}: {where}: {hit[:80]!r}")

    if match := HOME_PATH.search(text):
        add("home path", match.group(0))
    for kind, word in forbidden:
        if re.search(re.escape(word), text, re.IGNORECASE):
            add(kind, word)
    if "[test] " in text.lower():
        add("test leftover", "[test] ")
    if match := LEFTOVER.search(text):
        add("test leftover", match.group(0))
    if frames and (match := LOCAL.search(text)):
        add("local address", match.group(0))
    return found


def video_files(story: dict, n: int | None, where: Path) -> list[tuple[int, str, Path, Path]]:
    out = []
    for v in sorted(story.get("videos") or [], key=lambda v: v["n"]):
        if n is not None and v["n"] != n:
            continue
        stem = f"{v['n']}-{v['name']}"
        out.append((v["n"], stem, where / f"{stem}.mp4", where / f"{stem}.frames"))
    return out


def contact_sheet(mp4: Path, stem: str, where: Path) -> list[Path]:
    for old in where.glob(f"{stem}.contact-*.png"):
        old.unlink()
    pattern = where / f"{stem}.contact-%02d.png"
    done = subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-i", str(mp4), "-vf", "fps=1,scale=360:-1,tile=5x4", str(pattern)],
        capture_output=True,
        check=False,
        text=True,
        timeout=300,
    )
    if done.returncode != 0:
        raise SystemExit(f"FAIL contact sheet for {mp4.name}: {done.stderr.strip()[:200]}")
    return sorted(where.glob(f"{stem}.contact-*.png"))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("story")
    ap.add_argument("--n", type=int)
    ap.add_argument("--text-only", action="store_true")
    ap.add_argument("--run-dir", type=Path, default=DEFAULT_RUN_DIR)
    ap.add_argument("--publish", type=Path, help="copy the checked mp4s to DIR/<series>-<n>-<name>.mp4")
    args = ap.parse_args()
    story = stories.load(args.story)
    forbidden = words(os.environ.get("VIDEO_FORBIDDEN", ""))
    problems: list[str] = []
    for where, text in stories.shown_texts(story):
        problems += scan(where, text, forbidden, frames=False)
    if not args.text_only:
        where = args.run_dir / story["series"]
        if not shutil.which("ffmpeg"):
            raise SystemExit(
                "check_video: ffmpeg is not installed; install it (brew install ffmpeg) to make contact sheets"
            )
        for n, stem, mp4, frames in video_files(story, args.n, where):
            if not mp4.exists() or mp4.stat().st_size == 0:
                problems.append(f"FAIL missing video: {mp4.name} was not recorded")
                continue
            for dump in sorted(frames.glob("*.txt")):
                problems += scan(f"{stem} frame {dump.stem}", dump.read_text(), forbidden, frames=True)
            for sheet in contact_sheet(mp4, stem, where):
                print(f"contact sheet {sheet}")
            shown, failed = findings.report(args.story, story, n, stem, where)
            for line in shown:
                print(line)
            problems += failed
    for line in problems:
        print(line)
    if problems:
        return 1
    print("check: no path, host, user or test row on screen, and no bug or privacy finding the story does not list")
    if args.publish and not args.text_only:
        args.publish.mkdir(parents=True, exist_ok=True)
        for _, stem, mp4, _frames in video_files(story, args.n, args.run_dir / story["series"]):
            target = args.publish / f"{story['series']}-{stem}.mp4"
            shutil.copyfile(mp4, target)
            print(f"published {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
