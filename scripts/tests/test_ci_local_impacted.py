"""ci-local runs only what the change touches: a one-service change selects that service's tests and no other's; a
change that selects nothing says so and keeps only the policy checks; an unsure pick says so in the note; ci-local
keeps its own list of changed files, so a moved store file is seen only where it went and uncommitted work is missed;
a base the repository does not have ends in a traceback; a run whose pick left test files out ends on its table of
green jobs and not on a line saying how many test files were not run; a change to a shared file, which keeps the
planned jobs, ends without that line although the planned jobs leave test files out; with no test job planned it
gives the count of a pick that never ran; one shard of a run counts nothing of what the other shards run; the test
files a planned service job runs, whole or one part of a split suite, cannot be asked for."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ci_local  # pyright: ignore[reportMissingImports]
from ci_local import Job, Result, apply_impacted  # pyright: ignore[reportMissingImports]

ROOT = Path(__file__).resolve().parents[2]


def planned() -> list[Job]:
    return [
        Job("checks", "checks", commands=["make -s checks"]),
        Job("service", "service: kb-service verify", commands=["make python-verify"]),
        Job("service", "service: tools-service verify", commands=["make python-verify"]),
    ]


def test_a_change_to_one_service_selects_only_that_services_tests() -> None:
    jobs, note = apply_impacted(planned(), ["services/kb-service/src/ops_kb/files.py"], "origin/develop")
    commands = [c for j in jobs for c in j.commands]
    assert [j.name for j in jobs] == ["checks", "impacted"]
    assert any("test-impacted" in c for c in commands) and not any("tools-service" in c for c in commands)
    assert "kb-service" in note and "tools-service" not in note


def test_a_change_that_selects_nothing_says_so_and_runs_the_policy_checks_only() -> None:
    jobs, note = apply_impacted(planned(), ["docs/guide/readme-only.md"], "origin/develop")
    assert [j.name for j in jobs] == ["checks"]
    assert "no test is affected" in note and "policy checks only" in note


def test_an_unsure_pick_is_printed_and_says_every_python_test() -> None:
    _, note = apply_impacted(planned(), ["builtin-plugins/ops_plugin_confluence/pages.py"], "origin/develop")
    assert "unsure" in note and "every Python test" in note and "every test" not in note, note


# What the plan script prints for a change that touches no service: the outputs ci.yml's conditions read.
PLAN = """full=false
heavy=true
repo_jobs=[]
release=false
repo_pool=
services=[]
packages=[]
console=false
docs=false
scripts=false
code=true
checklist=false
usecases=true
mssql=false
mssql_jobs=[]
store=false
service_jobs=[]
cache_keys={}
reused={}
"""


def test_ci_local_takes_its_changed_files_from_the_pick_so_a_moved_store_file_counts_where_it_was(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # A store file moved out of the store: only the place it left is a store path, so only that place asks for the
    # SQL Server job.
    moved = ["services/kb-service/src/ops_kb/rows.py", "services/kb-service/src/ops_kb/store/rows.py"]
    ran: list[list[str]] = []
    given: list[list[str]] = []

    def run(cmd: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        ran.append(cmd)
        out = PLAN if "scripts/ci-plan.sh" in cmd else "0123456789abcdef\n" if "merge-base" in cmd else ""
        return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")

    def changed_files(*_: Any, **__: Any) -> list[str]:
        return list(moved)

    def record(jobs: list[Job], changed: list[str], base: str) -> tuple[list[Job], str]:
        given.append(changed)
        return jobs, f"ci-local: {base}"

    monkeypatch.setattr(ci_local.subprocess, "run", run)
    monkeypatch.setattr(ci_local.impacted_tests, "changed_files", changed_files)
    monkeypatch.setattr(ci_local, "apply_impacted", record)
    assert ci_local.main(["--plan"]) == 0
    assert given == [moved], "the pick's own list of changed files reaches the choice of tests"
    assert "[store-mssql]" in capsys.readouterr().out, "the place the file left is a store path"
    assert not [cmd for cmd in ran if cmd[:2] == ["git", "diff"]], "ci-local keeps no second list of changed files"


def test_a_base_the_repository_does_not_have_stops_ci_local_with_one_line_naming_it_and_exit_code_2(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def run(cmd: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        if "merge-base" in cmd and "no-such-ref" in cmd:
            if options.get("check"):
                raise subprocess.CalledProcessError(128, cmd, output="", stderr="fatal: Not a valid object name")
            return subprocess.CompletedProcess(cmd, 128, stdout="", stderr="fatal: Not a valid object name")
        return subprocess.CompletedProcess(cmd, 0, stdout=PLAN if "scripts/ci-plan.sh" in cmd else "", stderr="")

    def changed_files(base: str, *_: Any, **__: Any) -> list[str]:
        raise ci_local.impacted_tests.UnknownBaseError(base)

    monkeypatch.setattr(ci_local.subprocess, "run", run)
    monkeypatch.setattr(ci_local.impacted_tests, "changed_files", changed_files)
    try:
        code = ci_local.main(["--plan", "--base", "no-such-ref"])
    except SystemExit as stop:
        code = stop.code
    said = capsys.readouterr().err.strip().splitlines()
    assert code == 2, said
    assert len(said) == 1 and "no-such-ref" in said[0], said


def test_a_run_whose_pick_left_test_files_out_says_how_many_after_its_table_and_a_full_run_does_not(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def run(cmd: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        out = PLAN if "scripts/ci-plan.sh" in cmd else "0123456789abcdef\n" if "merge-base" in cmd else ""
        return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")

    def every_job_passes(jobs: list[Job], *_: Any, **__: Any) -> list[Result]:
        return [Result(j, "passed") for j in jobs]

    def changed_files(*_: Any, **__: Any) -> list[str]:
        return ["docs/guide/readme-only.md"]

    def not_run_after_the_table(*args: str) -> list[str]:
        capsys.readouterr()
        assert ci_local.main(list(args)) == 0
        lines = capsys.readouterr().out.splitlines()
        summary = max(i for i, line in enumerate(lines) if line.startswith("ci-local:") and " jobs run, " in line)
        return [line for line in lines[summary + 1 :] if "not run" in line]

    monkeypatch.setattr(ci_local.subprocess, "run", run)
    monkeypatch.setattr(ci_local, "run_all", every_job_passes)
    monkeypatch.setattr(ci_local.impacted_tests, "changed_files", changed_files)
    # A page no test names picks nothing, so every test file of the tree was left out.
    every = len(ci_local.impacted_tests.every_test())
    assert not_run_after_the_table() == [
        f"ci-local: {every} of {every} test files not run: not proof that the change is safe"
    ]
    assert not not_run_after_the_table("--full"), "a full run leaves no test file out"


NOT_RUN = "ci-local: {} of {} test files not run: not proof that the change is safe"
CHECKS = Job("checks", "checks", commands=["make -s checks"])


def whole_service(name: str) -> Job:
    """The planned job that runs every test of one service."""
    return Job(
        "service",
        f"service: {name} verify",
        commands=[f"make -C services/{name} verify"],
        env={"SERVICE": name, "PART": "verify"},
    )


def files_of_service(service: str) -> list[str]:
    return [t for t in ci_local.impacted_tests.every_test() if t.startswith(f"services/{service}/")]


def not_run_after_the_table(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    changed: str,
    plan: list[Job],
    *args: str,
) -> list[str]:
    """What a green run of `plan` says about test files not run, after its table, when `changed` is the change."""
    real_run: Any = subprocess.run

    def run(cmd: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        if "scripts/ci-plan.sh" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout=PLAN, stderr="")
        if "merge-base" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout="0123456789abcdef\n", stderr="")
        # The list of the tree's files is the real one, so the counts are those of this tree.
        return real_run(cmd, **options)

    def every_job_passes(jobs: list[Job], *_: Any, **__: Any) -> list[Result]:
        return [Result(j, "passed") for j in jobs]

    def changed_files(*_: Any, **__: Any) -> list[str]:
        return [changed]

    def planned_jobs(*_: Any, **__: Any) -> list[Job]:
        return list(plan)

    monkeypatch.setattr(ci_local.subprocess, "run", run)
    monkeypatch.setattr(ci_local, "run_all", every_job_passes)
    monkeypatch.setattr(ci_local, "build_jobs", planned_jobs)
    monkeypatch.setattr(ci_local.impacted_tests, "changed_files", changed_files)
    capsys.readouterr()
    assert ci_local.main(list(args)) == 0
    lines = capsys.readouterr().out.splitlines()
    summary = max(i for i, line in enumerate(lines) if line.startswith("ci-local:") and " jobs run, " in line)
    return [line for line in lines[summary + 1 :] if "not run" in line]


def test_a_shared_file_change_that_keeps_one_planned_service_says_after_its_table_how_many_test_files_that_left_out(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # A service's pyproject.toml keeps the planned jobs: one service's tests run, and no other test file of the tree.
    said = not_run_after_the_table(
        monkeypatch, capsys, "services/files-service/pyproject.toml", [whole_service("files-service"), CHECKS]
    )
    every, ran = len(ci_local.impacted_tests.every_test()), len(files_of_service("files-service"))
    assert 0 < ran < every
    assert said == [NOT_RUN.format(every - ran, every)], "the count is of the planned jobs, which are what ran"


def test_a_shared_file_change_with_no_test_job_planned_counts_every_test_file_as_not_run_not_what_a_pick_leaves_out(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # A workflow file keeps the planned jobs, and here the plan holds the policy checks alone: no test file ran,
    # whatever a pick of that file would have run.
    said = not_run_after_the_table(monkeypatch, capsys, ".github/workflows/nightly.yml", [CHECKS])
    every = len(ci_local.impacted_tests.every_test())
    assert said == [NOT_RUN.format(every, every)], "no pick ran, so its count is not this run's"


def test_one_shard_of_a_run_counts_as_run_only_the_test_files_of_the_jobs_that_shard_keeps(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Two planned services, split in two: the second shard runs the second service alone.
    said = not_run_after_the_table(
        monkeypatch,
        capsys,
        "services/files-service/pyproject.toml",
        [whole_service("files-service"), whole_service("tools-service")],
        "--shard",
        "2",
        "--shards",
        "2",
    )
    every, ran = len(ci_local.impacted_tests.every_test()), len(files_of_service("tools-service"))
    assert 0 < ran < every and ran != len(files_of_service("files-service"))
    assert said == [NOT_RUN.format(every - ran, every)], "the other shard's service did not run here"


def test_a_planned_service_job_runs_the_test_files_of_its_part_of_a_split_suite_and_its_checks_part_runs_none() -> None:
    tests_run: Any = getattr(ci_local, "tests_run", None)
    assert tests_run is not None, "ci_local.tests_run(jobs, changed) gives the test files the given jobs run"
    service = "kb-service"

    def part(text: str) -> set[str]:
        job = Job(
            "service", f"service: {service} {text}", commands=["make test"], env={"SERVICE": service, "PART": text}
        )
        return set(tests_run([job], []))

    # What the hosted run hands to pytest for the first of two parts.
    shard = subprocess.run(
        [sys.executable, "scripts/test_shard.py", f"services/{service}/tests", "1/2"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    first, second = part("test 1/2"), part("test 2/2")
    assert first == {f"services/{service}/{f}" for f in shard}
    assert first and second and not first & second, "each test file is in one part only"
    whole = {str(p.relative_to(ROOT)) for p in (ROOT / "services" / service / "tests").rglob("test_*.py")}
    assert first | second == whole, "the two parts together are the service's whole suite"
    assert part("checks") == set(), "the checks part runs no test file"
