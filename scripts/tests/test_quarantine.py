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
    entry = {"id": "uc-12", "owner": "maya", "expires": str(expires), "reason": "flaky", "added": str(TODAY)}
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
    soon = _check(tmp_path, TODAY + dt.timedelta(days=3), "--dates")
    assert soon.returncode == 0 and "uc-12: expires" in soon.stdout and "in 3 days" in soon.stdout, soon.stdout
    later = _check(tmp_path, TODAY + dt.timedelta(days=4), "--dates")
    assert later.returncode == 0 and "in 4 days" not in later.stdout, later.stdout


def test_an_entry_past_its_date_still_covers_its_test_until_it_is_removed() -> None:
    old = {"entries": [{"id": "uc-12", "owner": "maya", "expires": "2026-12-01", "added": "2026-11-26"}]}
    assert quarantine.active(old) == {"uc-12"}


def test_the_nightly_enforces_the_dates_and_the_check_list_does_not() -> None:
    nightly = yaml.safe_load((ROOT / ".github/workflows/nightly-usecases.yml").read_text(encoding="utf-8"))
    runs = " ".join(s.get("run", "") for s in nightly["jobs"]["quarantine"]["steps"])
    assert "scripts/quarantine.py check --dates" in runs, runs
    checks = (ROOT / "make/checks.mk").read_text(encoding="utf-8")
    line = next(x for x in checks.splitlines() if x.startswith("check-run.quarantine ="))
    assert line.rstrip().endswith("check --shape"), line
