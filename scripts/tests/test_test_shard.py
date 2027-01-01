"""CI's test shards (scripts/test_shard.py), by failure mode: a test file runs in no shard or in two, so a red test is
never run or a shard repeats another's work; the shards are uneven, so the run waits on the longest; a bad shard
number runs nothing and passes."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import test_seconds  # noqa: E402
import test_shard  # noqa: E402


def write(tests: Path, name: str, count: int) -> None:
    tests.joinpath(name).write_text("".join(f"def test_{i}() -> None:\n    pass\n\n" for i in range(count)))


def test_every_file_runs_in_exactly_one_shard_for_each_long_suite() -> None:
    for svc, n in (("agents-service", 6), ("tools-service", 5), ("platform-service", 3), ("kb-service", 2)):
        tests = ROOT / "services" / svc / "tests"
        shards = test_shard.shards(tests, n)
        placed = [f for s in shards for f in s]
        assert sorted(placed) == sorted(tests.rglob("test_*.py")), svc
        assert len(placed) == len(set(placed)), svc


def test_the_sql_server_shards_hold_each_of_the_services_files_once() -> None:
    def files(*args: str) -> list[str]:
        run = subprocess.run(
            [sys.executable, "scripts/mssql_store_tests.py", "files", *args],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        return run.stdout.split()

    for service in ("platform-service", "kb-service"):
        parts = [files(service, f"{i}/3") for i in (1, 2, 3)]
        assert all(parts) and sorted(f for p in parts for f in p) == sorted(files(service)), (service, parts)
    assert files("platform-service", "4/3") == [] and files("kb-service", "1/2") == []


def test_shards_differ_by_no_more_than_the_heaviest_file(tmp_path: Path) -> None:
    for name, count in (("test_a.py", 40), ("test_b.py", 3), ("test_c.py", 25), ("test_d.py", 25), ("test_e.py", 7)):
        write(tmp_path, name, count)
    loads = [sum(test_shard.weigh(f) for f in s) for s in test_shard.shards(tmp_path, 2)]
    assert max(loads) - min(loads) <= 40, loads


def test_a_shard_number_outside_the_count_is_refused() -> None:
    run = subprocess.run(
        [sys.executable, "scripts/test_shard.py", "services/tools-service/tests", "4/3"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert run.returncode == 2 and run.stdout == "", run


def suite(tmp_path: Path, files: dict[str, int], seconds: dict[str, float] | None) -> tuple[Path, Path]:
    """A service's tests folder holding `files` (name: tests in it), and a table of seconds for it."""
    tests = tmp_path / "x-service" / "tests"
    tests.mkdir(parents=True)
    for name, count in files.items():
        write(tests, name, count)
    table = tmp_path / "seconds.json"
    if seconds is not None:
        table.write_text(json.dumps({"suites": {"x-service": {f"tests/{n}": s for n, s in seconds.items()}}}))
    return tests, table


def names(shards: list[list[Path]]) -> list[list[str]]:
    return [[f.name for f in s] for s in shards]


def test_a_slow_file_of_few_tests_is_placed_by_its_seconds_not_its_tests(tmp_path: Path) -> None:
    files = {"test_slow.py": 1, "test_a.py": 30, "test_b.py": 30, "test_c.py": 30}
    tests, table = suite(tmp_path, files, {"test_slow.py": 300, "test_a.py": 60, "test_b.py": 60, "test_c.py": 60})
    assert names(test_shard.shards(tests, 2, table)) == [["test_slow.py"], ["test_a.py", "test_b.py", "test_c.py"]]


def test_a_file_the_table_lacks_runs_weighed_by_its_tests_and_a_deleted_files_entry_counts_for_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # 2 seconds a test in the known file, so the new file of 50 tests weighs 100 and goes alone.
    files = {"test_old.py": 10, "test_new.py": 50, "test_tiny.py": 1}
    tests, table = suite(tmp_path, files, {"test_old.py": 20, "test_tiny.py": 2, "test_gone.py": 999})
    assert names(test_shard.shards(tests, 2, table)) == [["test_new.py"], ["test_old.py", "test_tiny.py"]]
    assert capsys.readouterr() == ("", "test_shard: 1 of 3 files are not in seconds.json\n")


def test_no_table_or_a_broken_one_still_runs_every_file(tmp_path: Path) -> None:
    tests, table = suite(tmp_path, {"test_a.py": 3, "test_b.py": 2}, None)
    wrong_shapes = ("null", '{"suites": []}', '{"suites": {"x-service": null}}')
    wrong_values = ('{"suites": {"x-service": {"tests/test_a.py": "slow"}}}',)
    for content in (None, "not json", "{}", *wrong_shapes, *wrong_values):
        if content is not None:
            table.write_text(content)
        assert names(test_shard.shards(tests, 2, table)) == [["test_a.py"], ["test_b.py"]], content


def test_every_runner_computes_the_same_split_wherever_the_checkout_is(tmp_path: Path) -> None:
    files = {f"test_{c}.py": 2 for c in "abcdefg"}
    tests, table = suite(tmp_path / "one", files, dict.fromkeys(files, 5))
    shutil.copytree(tmp_path / "one", tmp_path / "another" / "deeper")
    there = tmp_path / "another" / "deeper"
    assert names(test_shard.shards(tests, 3, table)) == names(
        test_shard.shards(there / "x-service" / "tests", 3, there / "seconds.json")
    )


def test_the_committed_table_places_every_file_of_the_real_suites_once() -> None:
    assert test_shard.seconds(), "scripts/test_seconds.json is not read"
    for svc, n in test_seconds.sharded().items():
        tests = ROOT / "services" / svc / "tests"
        placed = [f for s in test_shard.shards(tests, n) for f in s]
        assert sorted(placed) == sorted(tests.rglob("test_*.py")), svc


def test_the_refresh_adds_up_setup_call_and_teardown_by_file_from_a_jobs_log() -> None:
    log = "\n".join(
        [
            "2026-12-25T21:25:30.05Z 12.50s setup    tests/api/test_a.py::test_x[postgresql]",
            "2026-12-25T21:25:30.06Z 1.25s call     tests/api/test_a.py::test_x[postgresql]",
            "2026-12-25T21:25:30.07Z 0.25s teardown tests/api/test_a.py::test_x[postgresql]",
            "2026-12-25T21:25:30.08Z 3.00s call     tests/test_b.py::test_y",
            "2026-12-25T21:25:30.09Z PASSED tests/test_b.py::test_y",
            # Every test under pytest's 5 ms floor, or skipped: no duration line, so the file is weighed as nothing.
            "2026-12-25T21:25:30.10Z PASSED tests/test_quick.py::test_z",
            "2026-12-25T21:25:30.11Z SKIPPED [2] scripts/tests/test_off.py:8: needs a server",
        ]
    )
    assert test_seconds.read(log) == {
        "tests/api/test_a.py": 14.0,
        "tests/test_b.py": 3.0,
        "tests/test_quick.py": 0.0,
        "tests/test_off.py": 0.0,
    }


def github(monkeypatch: pytest.MonkeyPatch, *runs: list[str]) -> None:
    """Stands in for the GitHub API: the runs, newest first, each a list of green job names. A job's log holds one
    file named after its run and part, so the result says where it came from."""
    jobs = [(r, name) for r, names_ in enumerate(runs) for name in names_]

    def gh(path: str) -> str:
        if "/workflows/" in path:
            return json.dumps({"workflow_runs": [{"id": r, "html_url": f"run{r}"} for r in range(len(runs))]})
        if found := re.search(r"/runs/(\d+)/jobs", path):
            listed = [
                {"id": i, "name": name, "conclusion": "success"}
                for i, (r, name) in enumerate(jobs)
                if r == int(found[1])
            ]
            return json.dumps({"jobs": listed})
        r, name = jobs[int(path.split("/jobs/")[1].split("/", maxsplit=1)[0])]
        part = name.split()[-1].split("/")[0]
        return f"2026-12-25T21:25:30Z 1.00s call     tests/test_run{r}_part{part}.py::test_x\n"

    monkeypatch.setattr(test_seconds, "gh", gh)
    monkeypatch.setattr(test_seconds, "sharded", lambda: {"kb-service": 2, "agents-service": 1})


def test_the_refresh_takes_a_service_only_from_a_run_that_holds_all_its_parts(monkeypatch: pytest.MonkeyPatch) -> None:
    # A develop run leaves out a part whose stored result it reuses.
    github(
        monkeypatch,
        ["kb-service test 1/2", "agents-service test 1/1"],
        ["kb-service test 1/2", "kb-service test 2/2"],
    )
    assert test_seconds.newest()[1]["kb-service"] == {"tests/test_run1_part1.py": 1.0, "tests/test_run1_part2.py": 1.0}


def test_the_refresh_looks_further_back_for_a_service_the_newest_run_lacks(monkeypatch: pytest.MonkeyPatch) -> None:
    github(
        monkeypatch,
        ["kb-service test 1/2", "kb-service test 2/2"],
        ["agents-service test 1/1", "kb-service test 1/2", "kb-service test 2/2"],
    )
    url, suites = test_seconds.newest()
    assert url == "run0 run1" and suites["agents-service"] == {"tests/test_run1_part1.py": 1.0}, (url, suites)
    assert sorted(suites["kb-service"]) == ["tests/test_run0_part1.py", "tests/test_run0_part2.py"]


def test_ci_prints_the_durations_the_refresh_reads() -> None:
    ci = (ROOT / ".github/workflows/ci.yml").read_text()
    assert "--durations=0" in next(line for line in ci.splitlines() if line.strip().startswith("PYTEST_ADDOPTS:"))
