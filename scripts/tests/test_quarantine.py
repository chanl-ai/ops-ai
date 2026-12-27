"""The skip list's dates, by failure mode: a date that passes at midnight fails every pull request and queue run, so
the queue cannot merge the change that renews it; an entry past its date stops covering its test, so a known flake
drops reviewed work; the nightly run, the one place that enforces dates, says nothing before a date passes."""

from __future__ import annotations

import datetime as dt
import json
import subprocess
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import quarantine

ROOT = Path(__file__).resolve().parents[2]

TODAY = dt.date.today()


def _check(tmp_path: Path, expires: dt.date, *flags: str) -> subprocess.CompletedProcess[str]:
    listed = tmp_path / "quarantine.json"
    entry = {
        "id": "uc-12",
        "owner": "maya",
        "expires": str(expires),
        "reason": "flaky",
        "added": str(TODAY),
        "issue": 760,
    }
    listed.write_text(json.dumps({"entries": [entry]}), encoding="utf-8")
    return subprocess.run(
        [sys.executable, "scripts/quarantine.py", "--file", str(listed), "check", *flags],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


def test_a_passed_date_fails_the_plain_check_and_only_the_check_list_opts_out(tmp_path: Path) -> None:
    # Plain `check` is dated: main's nightly workflow calls it without a flag, and must not stop enforcing dates.
    yesterday = TODAY - dt.timedelta(days=1)
    plain = _check(tmp_path, yesterday)
    assert plain.returncode == 1 and "uc-12: expired" in plain.stdout, plain.stdout + plain.stderr
    shape = _check(tmp_path, yesterday, "--shape")
    assert shape.returncode == 0, shape.stdout + shape.stderr


def test_the_dated_check_warns_three_days_ahead_without_failing(tmp_path: Path) -> None:
    # The command reads the clock itself, so its dates stay a day away from the limit: a run may pass midnight.
    soon = _check(tmp_path, TODAY + dt.timedelta(days=2), "--dates")
    assert soon.returncode == 0 and "uc-12: expires" in soon.stdout, soon.stdout
    later = _check(tmp_path, TODAY + dt.timedelta(days=5), "--dates")
    assert later.returncode == 0 and "uc-12: expires" not in later.stdout, later.stdout
    listed = {"entries": [{"id": "uc-12", "owner": "maya", "expires": "2026-12-04"}]}
    assert ["in 3 days" in line for line in quarantine.due_soon(listed, dt.date(2026, 12, 1))] == [True]
    assert quarantine.due_soon(listed, dt.date(2026, 11, 30)) == []


def test_an_entry_past_its_date_covers_nothing_so_its_test_gates_again() -> None:
    old = {"entries": [{"id": "uc-12", "owner": "maya", "expires": "2026-12-01", "added": "2026-11-26", "issue": 700}]}
    assert quarantine.active(old, today=dt.date(2026, 12, 2)) == set()
    assert quarantine.active(old, today=dt.date(2026, 12, 1)) == {"uc-12"}  # the date itself still holds


def test_a_layer_entry_covers_only_its_layer_and_a_bare_run_is_not_covered_by_it() -> None:
    held = {"uc-30:ui"}
    assert quarantine.covers(held, "uc-30:ui")
    assert not quarantine.covers(held, "uc-30:api")
    assert not quarantine.covers(held, "uc-30"), (
        "a bare run names no layer, so a ui entry must not hide its failing api layer"
    )
    assert quarantine.covers({"uc-30"}, "uc-30:api"), "an entry for the whole use case covers each of its layers"


def test_an_entry_names_the_github_issue_that_tracks_it(tmp_path: Path) -> None:
    today = dt.date(2026, 12, 21)
    entry = {"id": "uc-12", "owner": "maya", "expires": "2026-12-28", "added": "2026-12-21"}
    assert any("issue" in p for p in quarantine.problems({"entries": [entry]}, today))
    assert any("issue" in p for p in quarantine.problems({"entries": [{**entry, "issue": "none"}]}, today))
    assert quarantine.problems({"entries": [{**entry, "issue": 760}]}, today) == []
    listed = tmp_path / "quarantine.json"
    listed.write_text(json.dumps({"entries": []}), encoding="utf-8")
    add = [sys.executable, "scripts/quarantine.py", "--file", str(listed), "add", "uc-9", "--owner", "maya", "--until"]
    until = str(dt.date.today() + dt.timedelta(days=3))
    refused = subprocess.run([*add, until, "--why", "flaky"], cwd=ROOT, capture_output=True, text=True, check=False)
    assert refused.returncode != 0 and "--issue" in refused.stderr, refused.stderr
    named = subprocess.run(
        [*add, until, "--why", "flaky", "--issue", "760"], cwd=ROOT, capture_output=True, text=True, check=False
    )
    assert named.returncode == 0, named.stdout + named.stderr
    assert json.loads(listed.read_text(encoding="utf-8"))["entries"][0]["issue"] == 760


def test_the_nightly_enforces_the_dates_and_the_check_list_does_not() -> None:
    nightly = yaml.safe_load((ROOT / ".github/workflows/nightly-usecases.yml").read_text(encoding="utf-8"))
    runs = " ".join(s.get("run", "") for s in nightly["jobs"]["quarantine"]["steps"])
    assert "scripts/quarantine.py check --dates" in runs, runs
    checks = (ROOT / "make/checks.mk").read_text(encoding="utf-8")
    line = next(x for x in checks.splitlines() if x.startswith("check-run.quarantine ="))
    assert line.rstrip().endswith("check --shape"), line
