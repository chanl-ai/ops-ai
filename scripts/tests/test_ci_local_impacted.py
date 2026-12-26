"""ci-local runs only what the change touches: a one-service change selects that service's tests and no other's; a
change that selects nothing says so and keeps only the policy checks; an unsure pick says so in the note; ci-local
keeps its own list of changed files, so a moved store file is seen only where it went and uncommitted work is missed;
a base the repository does not have ends in a traceback; a run whose pick left test files out ends on its table of
green jobs and not on a line saying how many test files were not run; a change to a shared file, which keeps the
planned jobs, ends without that line although the planned jobs leave test files out; with no test job planned it
gives the count of a pick that never ran; one shard of a run counts nothing of what the other shards run; the test
files a planned service job runs, whole or one part of a split suite, cannot be asked for; every other planned job
counts as running no test file: a part of the script tests, a pool of package or deploy suites, the SDK checks, the
console's verify and a job whose command is pytest on named files, so a full plan counts the services' tests alone
as run; a rerun of an earlier report builds no job for a red pick or a red SQL Server store job, so it runs nothing,
ends green and leaves both out of the report it writes; a red label that no job of the plan carries is passed over
the same way; a rerun ends without the line saying how many test files were not run."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ci_local  # pyright: ignore[reportMissingImports]
import ci_steps  # pyright: ignore[reportMissingImports]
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


def a_rerun(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    folder: Path,
    *,
    changed: str,
    plan: list[Job],
    earlier: list[Result],
) -> tuple[int, list[list[Job]], str, Path]:
    """(exit code, the jobs each run was handed, everything printed, the report it writes) of a rerun of the report of
    `earlier`, every job passing, when `changed` is the change and `plan` holds the planned jobs."""
    real_run: Any = subprocess.run
    given: list[list[Job]] = []

    def run(cmd: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        if "scripts/ci-plan.sh" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout=PLAN, stderr="")
        if "merge-base" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout="0123456789abcdef\n", stderr="")
        return real_run(cmd, **options)

    def every_job_passes(jobs: list[Job], *_: Any, **__: Any) -> list[Result]:
        given.append(list(jobs))
        return [Result(j, "passed") for j in jobs]

    def changed_files(*_: Any, **__: Any) -> list[str]:
        return [changed]

    def planned_jobs(_workflow: Any, _listed: Any, _plan: Any, only: set[str] | None = None) -> list[Job]:
        return [j for j in plan if not only or j.name in only or j.label in only]

    monkeypatch.setattr(ci_local.subprocess, "run", run)
    monkeypatch.setattr(ci_local, "run_all", every_job_passes)
    monkeypatch.setattr(ci_local, "build_jobs", planned_jobs)
    monkeypatch.setattr(ci_local.impacted_tests, "changed_files", changed_files)
    before, after = folder / "before.json", folder / "after.json"
    # The earlier report, as `--out` writes it.
    before.write_text(json.dumps(ci_local.report(earlier, "origin/develop", "0" * 40, 0.0, ci_local.parse_plan(PLAN))))
    capsys.readouterr()
    try:
        code = ci_local.main(["--rerun", str(before), "--out", str(after)])
    except SystemExit as stop:
        code = stop.code if isinstance(stop.code, int) else 1
    said = capsys.readouterr()
    return code, given, said.out + said.err, after


def test_a_rerun_runs_the_red_pick_and_the_red_sql_server_job_again_and_says_how_many_test_files_were_not_run(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    # A store file of one service: its change picks tests and asks for the SQL Server job, and neither is a job of
    # the plan. Both were red; the policy checks and another service's tests were green.
    changed = "services/kb-service/src/ops_kb/store/fulltext.py"
    plan = [whole_service("files-service"), CHECKS]
    red = [Job("impacted", "impacted tests"), Job("store-mssql", "store-mssql")]
    earlier = [*(Result(j, "failed") for j in red), *(Result(j, "passed") for j in plan)]
    code, given, said, written = a_rerun(monkeypatch, capsys, tmp_path, changed=changed, plan=plan, earlier=earlier)
    assert [sorted(j.label for j in jobs) for jobs in given] == [["impacted tests", "store-mssql"]], (
        "the two red jobs are run again, and no green one"
    )
    commands = {j.label: j.commands for j in given[0]}
    assert commands["impacted tests"] == ["make -s test-impacted BASE=origin/develop"]
    assert commands["store-mssql"][0] == f"{ci_local.MSSQL_REMOTE} up" and len(commands["store-mssql"]) > 1
    assert code == 0, said
    after = {j["label"]: j["status"] for j in json.loads(written.read_text())["jobs"]}
    assert after == dict.fromkeys([r.job.label for r in earlier], "passed"), "the green jobs are carried over"
    # What this run ran: the pick's files. The green service's job is carried over and not started, so its test files
    # count as not run.
    py, node, _ = ci_local.impacted_tests.pick([changed])
    every = set(ci_local.impacted_tests.every_test())
    picked = (set(py) | ci_local.impacted_tests.node_files(node)) & every
    carried_over = set(files_of_service("files-service")) & every
    assert picked and carried_over - picked, "the green service has test files outside the pick"
    lines = said.splitlines()
    summary = max(i for i, line in enumerate(lines) if line.startswith("ci-local:") and " jobs run, " in line)
    assert [line for line in lines[summary + 1 :] if "not run" in line] == [
        NOT_RUN.format(len(every) - len(picked), len(every))
    ]


def test_a_rerun_of_a_report_whose_red_label_no_job_carries_fails_and_names_the_label(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    earlier = [Result(Job("no-such-job", "no such job"), "failed"), Result(CHECKS, "passed")]
    changed = "docs/guide/readme-only.md"
    code, given, said, _ = a_rerun(monkeypatch, capsys, tmp_path, changed=changed, plan=[CHECKS], earlier=earlier)
    assert code != 0, "a red job that was not run again is not green"
    assert "no such job" in said, said
    assert [] not in given, "a run of no job proves nothing"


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


# What the repo job of the hosted run does with its part: the text of its step.
REPO_RUN = """case "$PART" in
  pool-*) make python-pool VERIFY_POOL="$PART" ;;
  checks\\ *) make -k python-lint python-checks CHECKS_PART="${PART#checks }" ;;
  scripts\\ *) make python-scripts SCRIPTS_PART="${PART#scripts }" ;;
  sdk) make sdk-verify changelog-verify ;;
  *) echo "unknown part $PART"; exit 1 ;;
esac"""


def repo_part_runs(part: str) -> set[str]:
    """The test files the planned repo job of one part runs."""
    return set(ci_local.tests_run([Job("repo", f"repo: {part}", commands=[REPO_RUN], env={"PART": part})], []))


def every_test_under(*folders: str) -> set[str]:
    """Every test file of the tree under the given folders."""
    return {t for t in ci_local.impacted_tests.every_test() if t.startswith(tuple(f"{f}/" for f in folders))}


def pool_recipe(pool: str) -> str:
    """The command `make python-pool` runs for one pool."""
    lines = (ROOT / "make/python.mk").read_text(encoding="utf-8").splitlines()
    return lines[lines.index(f"{pool}:") + 1]


def test_a_repo_job_for_one_part_of_the_script_tests_runs_that_parts_files_and_two_parts_are_the_whole_suite() -> None:
    # What `make python-scripts SCRIPTS_PART=1/2` hands to pytest, printed from the scripts folder.
    shard = subprocess.run(
        [sys.executable, "scripts/test_shard.py", "scripts/tests", "1/2"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    first, second = repo_part_runs("scripts 1/2"), repo_part_runs("scripts 2/2")
    assert first == {f"scripts/{f}" for f in shard}
    assert first and second and not first & second, "each test file is in one part only"
    whole = {str(p.relative_to(ROOT)) for p in (ROOT / "scripts/tests").rglob("test_*.py")}
    assert first | second == whole, "the two parts together are every script test"


def test_a_repo_job_for_a_pool_runs_the_test_files_of_the_suites_in_its_recipe_and_the_type_check_pool_none() -> None:
    deploy = ["deploy/database/tests", "deploy/k8s/tests", "deploy/images/converter/tests"]
    suites = {"pool-store": ["packages/ops_store"], "pool-engine": ["packages/ops_engine"], "pool-deploy": deploy}
    for pool, folders in suites.items():
        recipe = pool_recipe(pool)
        assert all(folder in recipe for folder in folders), f"{pool} runs pytest on {folders}: {recipe}"
        expected = every_test_under(*folders)
        assert expected, f"{folders} hold test files"
        assert repo_part_runs(pool) == expected, pool
    assert "pytest" not in pool_recipe("pool-pyright")
    assert repo_part_runs("pool-pyright") == set(), "the type check of the packages' tests runs no test file"


def test_a_repo_job_for_the_packages_pool_runs_each_package_of_its_recipes_loop_and_one_file_of_the_store() -> None:
    recipe = pool_recipe("pool-packages")
    loop = re.search(r"for p in (.+?); do", recipe)
    assert loop, recipe
    packages = [f"packages/{name}" for name in loop.group(1).split()]
    assert len(packages) > 1 and all(every_test_under(p) for p in packages), "each package of the loop holds test files"
    # After the loop the recipe runs one file of the store's suite, which needs no database.
    one = "packages/ops_store/tests/test_schema_version.py"
    assert recipe.endswith("cd packages/ops_store && uv run pytest tests/test_schema_version.py)"), recipe
    assert one in every_test_under("packages/ops_store") and len(every_test_under("packages/ops_store")) > 1
    assert repo_part_runs("pool-packages") == every_test_under(*packages) | {one}


def test_a_repo_job_for_the_sdk_part_runs_the_test_files_of_both_sdks() -> None:
    # `make sdk-verify`: pytest on sdk/python/tests, then the TypeScript package's `test` script.
    recipe = (ROOT / "make/sdk.mk").read_text(encoding="utf-8")
    script = json.loads((ROOT / "sdk/typescript/package.json").read_text(encoding="utf-8"))["scripts"]["test"]
    assert "pytest -q sdk/python/tests\n" in recipe and script.endswith("node --test test/*.test.mjs")
    python = every_test_under("sdk/python/tests")
    node = {str(p.relative_to(ROOT)) for p in (ROOT / "sdk/typescript").glob("test/*.test.mjs")}
    assert python and node
    assert repo_part_runs("sdk") == python | node


def test_the_console_job_runs_the_test_files_of_the_glob_in_the_consoles_verify_script_and_nothing_else() -> None:
    script = json.loads((ROOT / "apps/console/package.json").read_text(encoding="utf-8"))["scripts"]["verify"]
    glob = re.search(r"node --test '([^']+)'$", script)
    assert glob, script
    expected = {str(p.relative_to(ROOT)) for p in (ROOT / "apps/console").glob(glob.group(1))}
    assert expected and expected <= set(ci_local.impacted_tests.every_test())
    console = Job("console", "console", commands=["pnpm verify", "pnpm -C apps/embed check:bundle"])
    assert set(ci_local.tests_run([console], [])) == expected


def test_a_job_whose_command_is_pytest_on_named_files_runs_those_files() -> None:
    named = "deploy/database/tests/test_mssql_ddl.py"
    assert (ROOT / named).is_file()
    job = Job("golden-ddl", "golden-ddl", commands=[f"uv run pytest -q {named}"])
    assert set(ci_local.tests_run([job], [])) == {named}


def test_the_jobs_of_a_full_plan_run_every_test_file_of_the_scripts_store_engine_console_sdk_and_services() -> None:
    base = "origin/develop"
    known = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", base], cwd=ROOT, capture_output=True, check=False
    )
    if known.returncode:
        pytest.skip(f"{base} is not in this repository, and the plan is made against it")
    # The jobs of `ci_local.py --full`, built from the workflow and the plan script as a run builds them.
    plan_text = subprocess.run(
        ["bash", "scripts/ci-plan.sh", base],
        cwd=ROOT,
        env={**os.environ, "CI_FULL": "true"},
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    workflow, listed = ci_steps.load()
    jobs = ci_local.build_jobs(workflow, listed, ci_local.parse_plan(plan_text))
    ran = set(ci_local.tests_run(jobs, []))
    services = {t for t in every_test_under("services") if t.split("/")[2] == "tests"}
    owed = {
        "scripts/tests": every_test_under("scripts/tests"),
        "packages/ops_store": every_test_under("packages/ops_store"),
        "packages/ops_engine": every_test_under("packages/ops_engine"),
        "apps/console/src": every_test_under("apps/console/src"),
        "sdk/python/tests": every_test_under("sdk/python/tests"),
        "services/*/tests": services,
    }
    assert all(owed.values()), "each of these folders holds test files"
    assert len({t.split("/")[1] for t in services}) > 1
    missed = {folder: len(files - ran) for folder, files in owed.items() if files - ran}
    assert not missed, f"test files a full plan runs and that count as not run, by folder: {missed}"
