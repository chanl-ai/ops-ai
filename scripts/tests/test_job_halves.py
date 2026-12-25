"""`checks` and `script tests` each run as two CI jobs, by failure mode: a check or a test file in neither half or in
both, a half picked by a part that does not exist (which would pass with nothing run), a new check no half takes, a job
that runs half the list, and a test-part count that stops following the seconds table."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import test_seconds  # noqa: E402
import test_shard  # noqa: E402

CLEAN_ENV = {k: v for k, v in os.environ.items() if k not in ("MAKEFLAGS", "MFLAGS", "MAKELEVEL", "CHECKS_PART")}
CI: dict[str, Any] = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())


def make(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["make", "-s", *args], cwd=ROOT, env=CLEAN_ENV, capture_output=True, text=True, check=False)


def run_by(*args: str) -> list[str]:
    """The checks `make checks <args>` would start, in order."""
    done = make("-n", "checks", *args)
    assert done.returncode == 0, done.stderr
    return re.findall(r'echo "== ([\w.-]+)"', done.stdout)


def listed() -> list[str]:
    done = make("checks-list")
    assert done.returncode == 0, done.stderr
    return [line.split("\t")[0] for line in done.stdout.splitlines()]


def test_the_two_halves_are_exactly_the_list_and_keep_its_order() -> None:
    every = listed()
    one, two = run_by("CHECKS_PART=1/2"), run_by("CHECKS_PART=2/2")
    assert one and two
    assert sorted(one + two) == sorted(every), (set(every) - set(one + two), set(one) & set(two))
    for half in (one, two):
        assert half == [name for name in every if name in half]
    # Without a part, `make checks` is the whole list, as on a laptop.
    assert run_by() == every


def test_a_check_no_table_has_measured_still_lands_in_one_half() -> None:
    names = [*listed(), "planted-new-check"]
    halves = [run_by(f"CHECKS_PART={i}/2", f"CHECKS={' '.join(names)}") for i in (1, 2)]
    assert sum(half.count("planted-new-check") for half in halves) == 1, halves


@pytest.mark.parametrize("part", ["0/2", "3/2", "1", "half"])
def test_a_part_that_does_not_exist_fails_instead_of_running_nothing(part: str) -> None:
    # A dry run: with the part ignored, a real run would be the whole list.
    done = make("-n", "checks", f"CHECKS_PART={part}")
    assert done.returncode != 0 and 'echo "== ' not in done.stdout, (part, done.returncode, done.stdout[:200])


def test_the_halves_are_divided_by_the_measured_seconds() -> None:
    table = test_shard.check_seconds()
    assert table, "scripts/test_seconds.json has no seconds per check"
    loads = [sum(table.get(n, test_shard.UNMEASURED_CHECK) for n in run_by(f"CHECKS_PART={i}/2")) for i in (1, 2)]
    assert abs(loads[0] - loads[1]) <= max(table.values()), loads


def test_the_script_test_halves_are_exactly_the_script_tests() -> None:
    tests = ROOT / "scripts/tests"
    every = sorted(tests.rglob("test_*.py"))
    assert not list(tests.rglob("*_test.py")), "a file named *_test.py is in neither half"
    halves = [test_shard.shards(tests, 2)[i] for i in (0, 1)]
    assert all(halves) and sorted(halves[0] + halves[1]) == every


@pytest.mark.parametrize(("job", "part_of"), [("checks", "CHECKS_PART"), ("script-tests", "SCRIPTS_PART")])
def test_the_job_runs_both_halves_and_nothing_can_skip_one(job: str, part_of: str) -> None:
    body = CI["jobs"][job]
    assert body["strategy"] == {"fail-fast": False, "matrix": {"half": [1, 2]}}
    assert body["name"].endswith("${{ matrix.half }}/2")
    step = next(s for s in body["steps"] if f"{part_of}=${{{{ matrix.half }}}}/2" in s.get("run", ""))
    assert "if" not in step and "continue-on-error" not in step and "continue-on-error" not in body
    assert "matrix" not in body["if"]
    assert job in CI["jobs"]["ci-ok"]["needs"] and job in CI["jobs"]["ready"]["needs"]


def test_a_test_part_count_follows_the_seconds_and_stops_at_the_limit(tmp_path: Path) -> None:
    table = tmp_path / "seconds.json"
    each = test_shard.PART_SECONDS
    for files, want in (({"a": 1}, 1), ({"a": each, "b": 1}, 2), ({"a": each * 100}, test_shard.MAX_PARTS)):
        suite = {f"tests/test_{name}.py": seconds for name, seconds in files.items()}
        table.write_text(json.dumps({"suites": {"x-service": suite}}))
        tests = tmp_path / "x-service" / "tests"
        tests.mkdir(parents=True, exist_ok=True)
        for old in tests.glob("*.py"):
            old.unlink()
        for name in suite:
            (tmp_path / "x-service" / name).write_text("def test_one():\n    pass\n")
        assert test_shard.parts(tests, table) == want, files


def test_a_run_red_in_a_use_case_alone_still_gives_the_times_of_its_green_test_jobs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A full run of develop is often red in one use case; its test jobs' times are as good as a green run's. It also
    names the check list and the script tests whole, as a run from before the halves does."""
    jobs = [
        ("kb-service test 1/1", "success"),
        ("repo checks", "success"),
        ("repo scripts", "success"),
        ("usecases (1)", "failure"),
        ("agents-service test 1/2", "success"),
        ("agents-service test 2/2", "failure"),
    ]

    def gh(path: str) -> str:
        if "/workflows/" in path:
            runs = [] if "status=success" in path else [{"id": 0, "html_url": "run0"}]
            return json.dumps({"workflow_runs": runs})
        if path.endswith("per_page=100"):
            return json.dumps({"jobs": [{"id": i, "name": n, "conclusion": c} for i, (n, c) in enumerate(jobs)]})
        job = int(path.split("/jobs/")[1].split("/", maxsplit=1)[0])
        if job == 1:
            return "2026-12-25T21:00:00Z == lint\n2026-12-25T21:00:09Z verify: every check passed\n"
        return f"2026-12-25T21:00:00Z 2.00s call     scripts/tests/test_{job}.py::test_x\n"

    monkeypatch.setattr(test_seconds, "gh", gh)
    monkeypatch.setattr(test_seconds, "sharded", lambda: {"kb-service": 1, "agents-service": 2})
    # A suite with a red part is left out: the table keeps what it had.
    assert test_seconds.newest()[1] == {
        "kb-service": {"tests/test_0.py": 2.0},
        "checks": {"lint": 9.0},
        "scripts": {"tests/test_2.py": 2.0},
    }


def test_the_refresh_reads_the_halves_jobs_of_a_full_run(monkeypatch: pytest.MonkeyPatch) -> None:
    names = ["repo checks 1/2", "repo checks 2/2", "repo scripts 1/2", "repo scripts 2/2"]

    def gh(path: str) -> str:
        if "/workflows/" in path:
            return json.dumps({"workflow_runs": [{"id": 0, "html_url": "run0"}]})
        if path.endswith("per_page=100"):
            return json.dumps({"jobs": [{"id": i, "name": n, "conclusion": "success"} for i, n in enumerate(names)]})
        half = int(path.split("/jobs/")[1].split("/", maxsplit=1)[0])
        if half < 2:
            stamps = [(0, f"== check-{half}"), (3, "noise"), (7, "verify: every check passed")]
            return "\n".join(f"2026-12-25T21:00:{at:02d}.5Z {text}" for at, text in stamps)
        return f"2026-12-25T21:00:00Z 2.00s call     scripts/tests/test_{half}.py::test_x\n"

    monkeypatch.setattr(test_seconds, "gh", gh)
    monkeypatch.setattr(test_seconds, "sharded", dict)
    assert test_seconds.newest()[1] == {
        "checks": {"check-0": 7.0, "check-1": 7.0},
        "scripts": {"tests/test_2.py": 2.0, "tests/test_3.py": 2.0},
    }
