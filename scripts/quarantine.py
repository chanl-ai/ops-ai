#!/usr/bin/env python3
"""The flaky-test quarantine: a checked-in list (config/quarantine.json) CI reads.

    python3 scripts/quarantine.py list
    python3 scripts/quarantine.py add <id> --owner NAME --until YYYY-MM-DD --why TEXT --issue NUMBER
    python3 scripts/quarantine.py remove <id>
    python3 scripts/quarantine.py check          # exit 1 on a bad entry or one past its date; warn 3 days before
    python3 scripts/quarantine.py check --shape  # only the entries' shape, never a date (make checks)
    python3 scripts/quarantine.py --self-test

An id is a use case (`uc-123`), one of its layers (`uc-123:ui`), or a Gherkin story
(`story-uc-123`, `story-sanity`). A quarantined use case still runs, but its
failure does not fail the run (scripts/ci_usecases.py). An entry names the GitHub issue that tracks its fix (`issue`, a
number: the repository is public, so no tracker id). A whole-use-case entry covers every layer; a layer entry covers
only that layer, and a run that names no layer is not covered by it (CI runs such a use case one layer at a time). An
entry covers its test until its `expires` date has passed, and not after: the test gates again, so a date cannot be
forgotten.

A pull request that edits a quarantined use case's script runs it ungated, unless its entry sets
`"keep_when_touched": true` (a known red with its own fix) and names that fix in `"card"` (the card's title; the
repository is public, so no tracker id). Such an entry stays held whatever the diff touched, but only until its
expiry date: past it, the pull request's own edit gates it again. The expiry date
is enforced by the nightly run (plain `check`, which files an issue); make checks, which every pull request and queue
run runs, passes --shape, since a date checked there turned red at midnight for all of them, including the change that
renews it. Stdlib only.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
import tempfile
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import atomic_json

ROOT = Path(__file__).resolve().parents[1]
FILE = ROOT / "config/quarantine.json"
# A use case or one of its layers, or a Gherkin story (scripts/ci_usecases.py), which runs all its layers as one.
ID = re.compile(r"^(uc-[a-z0-9]+(-[a-z0-9]+)*(:[a-z]+)?|story-(sanity|uc-[a-z0-9]+(-[a-z0-9]+)*))$")
MAX_DAYS = 30
WARN_DAYS = 3


def load(path: Path = FILE) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def save(data: dict[str, Any], path: Path = FILE) -> None:
    atomic_json.write_json(path, data)


def problems(data: dict[str, Any], today: dt.date, dates: bool = False) -> list[str]:
    """What is wrong with the list; with `dates`, an entry past its date is wrong too."""
    out: list[str] = []
    seen: set[str] = set()
    for e in data.get("entries", []):
        uid = str(e.get("id", ""))
        if not ID.match(uid):
            out.append(f"{uid or '(no id)'}: not a use case id (uc-123 or uc-123:layer)")
        if uid in seen:
            out.append(f"{uid}: listed twice")
        seen.add(uid)
        if not str(e.get("owner", "")).strip():
            out.append(f"{uid}: no owner")
        try:
            until = dt.date.fromisoformat(str(e.get("expires", "")))
        except ValueError:
            out.append(f"{uid}: expires is not a YYYY-MM-DD date")
            continue
        if not has_issue(e):
            out.append(f"{uid}: no issue (the number of the GitHub issue that tracks the fix)")
        added = str(e.get("added", ""))
        since = dt.date.fromisoformat(added) if re.fullmatch(r"\d{4}-\d{2}-\d{2}", added) else today
        if (until - since).days > MAX_DAYS:
            out.append(f"{uid}: expires {until} is more than {MAX_DAYS} days after {since}")
        if keeps(e) and not str(e.get("card", "")).strip():
            out.append(f"{uid}: keep_when_touched needs the card (its title) that fixes the test")
        if dates and until < today:
            out.append(f"{uid}: expired {until} (owner {e.get('owner')}); fix the test and remove the entry")
    return out


def due_soon(data: dict[str, Any], today: dt.date) -> list[str]:
    """Entries whose date falls within WARN_DAYS, so the owner renews or fixes before the nightly turns red."""
    out: list[str] = []
    for e in data.get("entries", []):
        try:
            left = (dt.date.fromisoformat(str(e.get("expires", ""))) - today).days
        except ValueError:
            continue
        if 0 <= left <= WARN_DAYS:
            out.append(f"{e['id']}: expires {e['expires']}, in {left} days (owner {e.get('owner')})")
    return out


def has_issue(entry: dict[str, Any]) -> bool:
    """The entry's `issue` is a positive GitHub issue number, as a number or the digits of one."""
    issue = entry.get("issue")
    if isinstance(issue, bool):
        return False
    return (isinstance(issue, int) and issue > 0) or (isinstance(issue, str) and issue.isdigit() and int(issue) > 0)


def active(data: dict[str, Any], today: dt.date | None = None) -> set[str]:
    """Ids that do not gate a run: the entries whose `expires` date is today or later. An entry past its date, or with
    no readable date, covers nothing, so its test gates again and the date is enforced on every run without a check
    that turns red at midnight (`check --shape` never reads a date)."""
    day = today or dt.date.today()
    out: set[str] = set()
    for e in data.get("entries", []):
        try:
            if dt.date.fromisoformat(str(e.get("expires", ""))) >= day:
                out.add(e["id"])
        except ValueError:
            continue
    return out


def keeps(entry: dict[str, Any]) -> bool:
    """The entry's keep_when_touched, read as a flag: true, or the string "true"; "false" and anything else is off."""
    flag = entry.get("keep_when_touched")
    return flag is True or (isinstance(flag, str) and flag.strip().lower() == "true")


def kept_when_touched(data: dict[str, Any], today: dt.date | None = None) -> set[str]:
    """Ids that stay held even when a pull request touches their use case: a known red whose fix has its own card,
    so an unrelated edit to the script does not make every pull request that touches it red. Only while the entry
    is in date (expires on or after `today`): an expired keep would hide a regression for ever."""
    day = today or dt.date.today()
    out: set[str] = set()
    for e in data.get("entries", []):
        try:
            until = dt.date.fromisoformat(str(e.get("expires", "")))
        except ValueError:
            continue
        if keeps(e) and until >= day:
            out.add(norm(str(e["id"])))
    return out


def norm(item: str) -> str:
    """The registry pads numbers (`uc-012`), a quarantine entry may not (`uc-12`): both name the same use case."""
    return re.sub(r"^uc-0+(\d)", r"uc-\1", item)


def covers(ids: set[str], item: str) -> bool:
    """`uc-1` quarantines every layer of uc-1; `uc-1:ui` only that layer. A run that names no layer (`uc-1`) is covered
    by the whole-use-case entry alone: a layer entry would hide a failing layer it never named, so CI runs a use case
    that has layer entries one layer at a time (scripts/ci_usecases.py by_layer)."""
    held = {norm(i) for i in ids}
    item = norm(item)
    return item in held or item.partition(":")[0] in held


def add(data: dict[str, Any], uid: str, who: tuple[str, str, str], today: dt.date, issue: int) -> None:
    """`who` is (owner, until, why); `issue` is the GitHub issue number that tracks the fix."""
    owner, until, why = who
    if issue < 1:
        raise SystemExit("quarantine: ISSUE is the number of the GitHub issue that tracks the fix")
    if not ID.match(uid):
        raise SystemExit(f"quarantine: '{uid}' is not a use case id (uc-123 or uc-123:layer)")
    when = dt.date.fromisoformat(until)
    if when < today or (when - today).days > MAX_DAYS:
        raise SystemExit(
            f"quarantine: UNTIL must be within the next {MAX_DAYS} days ({today} to {today + dt.timedelta(MAX_DAYS)})"
        )
    if not owner.strip() or not why.strip():
        raise SystemExit("quarantine: OWNER and WHY are required")
    data["entries"] = [e for e in data.get("entries", []) if e["id"] != uid]
    data["entries"].append(
        {"id": uid, "owner": owner, "expires": until, "reason": why, "issue": issue, "added": str(today)}
    )


def remove(data: dict[str, Any], uid: str) -> bool:
    before = len(data.get("entries", []))
    data["entries"] = [e for e in data.get("entries", []) if e["id"] != uid]
    return len(data["entries"]) < before


def self_test() -> int:
    today = dt.date(2026, 11, 26)
    data: dict[str, Any] = {"entries": []}
    add(data, "uc-12", ("maya", "2026-12-10", "times out on a cold runner"), today, 700)
    add(data, "uc-30:ui", ("lee", "2026-12-01", "screenshot race"), today, 701)
    ok = [
        problems(data, today) == [],
        active(data, today) == {"uc-12", "uc-30:ui"},
        covers({"uc-12"}, "uc-012"),  # a padded registry id is the same use case
        problems(
            {"entries": [{"id": "uc-1", "owner": "a", "expires": "2027-06-01", "added": "2026-11-26", "issue": 5}]},
            today,
        )
        == ["uc-1: expires 2027-06-01 is more than 30 days after 2026-11-26"],
        ID.match("uc-workflows-1:api") is not None,
        covers({"uc-12"}, "uc-12:api") and covers({"uc-30:ui"}, "uc-30:ui") and not covers({"uc-30:ui"}, "uc-30:api"),
        not covers({"uc-30:ui"}, "uc-30"),  # a layer entry never covers a run that names no layer
        # An entry past its date covers nothing, so its test gates again; the dated check reports it too.
        active(data, dt.date(2026, 12, 2)) == {"uc-12"},
        not any("expired" in p for p in problems(data, dt.date(2026, 12, 2))),
        any("expired" in p for p in problems(data, dt.date(2026, 12, 2), dates=True)),
        due_soon(data, dt.date(2026, 11, 28)) == ["uc-30:ui: expires 2026-12-01, in 3 days (owner lee)"],
        problems({"entries": [{"id": "uc-1", "owner": "", "expires": "2026-12-01", "issue": 5}]}, today)
        == ["uc-1: no owner"],
        any("not a YYYY" in p for p in problems({"entries": [{"id": "uc-1", "owner": "a", "issue": 5}]}, today)),
        any(
            "no issue" in p
            for p in problems({"entries": [{"id": "uc-1", "owner": "a", "expires": "2026-12-01"}]}, today)
        ),
        remove(data, "uc-12") and not remove(data, "uc-12"),
    ]
    for bad in (("uc-9", "a", "2027-06-01", "w"), ("uc-9", "", "2026-12-01", "w"), ("x", "a", "2026-12-01", "w")):
        try:
            add(data, bad[0], bad[1:], today, 5)
            ok.append(False)
        except SystemExit:
            ok.append(True)
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "q.json"
        save(data, p)
        ok.append(load(p) == data)
    print("quarantine self-test: " + ("ok" if all(ok) else f"FAILED {ok}"))
    return 0 if all(ok) else 1


def main(argv: list[str]) -> int:
    if "--self-test" in argv:
        return self_test()
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", type=Path, default=FILE, help="the list to read (default config/quarantine.json)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    c = sub.add_parser("check")
    c.add_argument("--shape", action="store_true", help="check only the entries' shape, never a date (make checks)")
    # Dated is the default, so a caller that names nothing (main's nightly) keeps enforcing dates.
    c.add_argument("--dates", action="store_true", help=argparse.SUPPRESS)
    a = sub.add_parser("add")
    a.add_argument("id")
    a.add_argument("--owner", required=True)
    a.add_argument("--until", required=True)
    a.add_argument("--why", required=True)
    a.add_argument("--issue", required=True, type=int, help="the number of the GitHub issue that tracks the fix")
    r = sub.add_parser("remove")
    r.add_argument("id")
    args = ap.parse_args(argv)
    today = dt.date.today()
    data = load(args.file)
    if args.cmd == "list":
        for e in data["entries"]:
            print(f"{e['id']:12} {e['expires']}  #{e.get('issue', '?'):<4} {e['owner']}  {e.get('reason', '')}")
        print(f"{len(data['entries'])} quarantined")
        return 0
    if args.cmd == "check":
        dated = not args.shape
        found = problems(data, today, dates=dated)
        for p in found:
            print(f"quarantine: {p}")
        for w in due_soon(data, today) if dated else []:
            print(f"quarantine: warning: {w}")
        print(f"quarantine: {len(data['entries'])} entries, {len(found)} problems")
        return 1 if found else 0
    if args.cmd == "add":
        add(data, args.id, (args.owner, args.until, args.why), today, args.issue)
        save(data, args.file)
        print(f"quarantine: {args.id} until {args.until}, owner {args.owner}")
        return 0
    if not remove(data, args.id):
        print(f"quarantine: {args.id} is not listed", file=sys.stderr)
        return 1
    save(data, args.file)
    print(f"quarantine: {args.id} removed")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
