"""verify-full.yml is `make verify` spread over jobs: nothing it runs may drop out, and the job that sums them
up is red unless every one of them succeeded."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
CI = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
JOBS = yaml.safe_load((ROOT / ".github/workflows/verify-full.yml").read_text())["jobs"]
SQL_SERVER = yaml.safe_load((ROOT / ".github/actions/store-mssql/action.yml").read_text())["runs"]["steps"]


def step(job: dict, name: str) -> dict:
    return next(s for s in job["steps"] if s.get("name") == name)


def run_step(run: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    # GitHub runs a step that names no shell with `bash -e`, without pipefail.
    return subprocess.run(
        ["bash", "-e", "-c", run],
        cwd=ROOT,
        env={**os.environ, **env},
        capture_output=True,
        check=False,
        text=True,
    )


def make_list(path: str, name: str) -> list[str]:
    text = (ROOT / path).read_text().replace("\\\n", " ")
    return re.search(rf"^{name}\s*:?=?\s*(.*?)(?:##.*)?$", text, re.MULTILINE).group(1).split()


def outputs(path: Path) -> dict[str, str]:
    return dict(line.split("=", 1) for line in path.read_text().splitlines())


@pytest.fixture(scope="module")
def plan_step(tmp_path_factory: pytest.TempPathFactory) -> tuple[dict[str, str], dict[str, str]]:
    """What the plan script prints for the full run, and what the plan step hands to the jobs."""
    out = tmp_path_factory.mktemp("plan")
    done = run_step(step(JOBS["plan"], "Plan the jobs")["run"], {"RUNNER_TEMP": str(out), "GITHUB_OUTPUT": f"{out}/o"})
    assert done.returncode == 0, done.stdout + done.stderr
    return outputs(out / "plan.txt"), outputs(out / "o")


@pytest.fixture(scope="module")
def planned(plan_step: tuple[dict[str, str], dict[str, str]]) -> list[dict]:
    return json.loads(plan_step[1]["jobs"])


def test_every_job_list_the_plan_prints_is_run_by_a_job(plan_step: tuple[dict[str, str], dict[str, str]]) -> None:
    printed, handed_on = plan_step
    matrices = []
    for job in JOBS.values():
        named = re.search(r"needs\.plan\.outputs\.(\w+)", str(job.get("strategy", {}).get("matrix", "")))
        matrices += json.loads(handed_on[named.group(1)]) if named else []
    lists = {name: json.loads(value) for name, value in printed.items() if name.endswith("_jobs")}
    assert "mssql_jobs" in lists
    for name, entries in lists.items():
        assert entries, name
        assert [e for e in entries if e not in matrices] == [], name


@pytest.mark.parametrize("empty", ["service_jobs", "repo_jobs", "mssql_jobs"])
def test_the_plan_step_is_red_when_a_list_is_empty(tmp_path: Path, empty: str) -> None:
    lists = dict.fromkeys(("service_jobs", "repo_jobs", "mssql_jobs"), '[{"part": "x"}]') | {empty: "[]"}
    fake = tmp_path / "scripts" / "ci-plan.sh"
    fake.parent.mkdir()
    fake.write_text("#!/bin/sh\necho full=true\n" + "".join(f"echo '{k}={v}'\n" for k, v in lists.items()))
    fake.chmod(0o755)
    env = {**os.environ, "RUNNER_TEMP": str(tmp_path), "GITHUB_OUTPUT": str(tmp_path / "o")}
    run = step(JOBS["plan"], "Plan the jobs")["run"]
    done = subprocess.run(["bash", "-e", "-c", run], cwd=tmp_path, env=env, capture_output=True, check=False)
    assert done.returncode != 0, done.stdout


def test_the_full_run_runs_sql_server_as_ci_does() -> None:
    theirs, ours = CI["jobs"]["store-mssql"], JOBS["store-mssql"]
    for key in ("name", "runs-on", "timeout-minutes", "services"):
        assert ours[key] == theirs[key], key
    assert ours["steps"] == theirs["steps"]
    assert ours["steps"][-1]["uses"] == "./.github/actions/store-mssql"
    # The action prints the last log lines when GitHub cancels the job, so the step that calls it must go on then.
    assert ours["steps"][-1]["if"] == "success() || cancelled()"
    assert ours["strategy"]["fail-fast"] is False and ours["strategy"]["max-parallel"] >= 1


SUITES = {
    "packages": "The shared packages' tests on SQL Server",
    "service": "The service's store tests on SQL Server",
}


def suite(kind: str) -> str:
    return next(s for s in SQL_SERVER if s.get("name") == SUITES[kind])["run"]


def sql_server_step(
    tmp_path: Path, unit: str, lines: list[str], identity: list[str] | None = None
) -> subprocess.CompletedProcess[str]:
    """The action's own step for `unit` with pytest printing `lines`; `identity` is what ops_identity's suite prints."""
    (tmp_path / "pytest.txt").write_text("\n".join([*lines, "2 passed"]) + "\n")
    (tmp_path / "identity.txt").write_text("\n".join([*(identity or lines), "2 passed"]) + "\n")
    uv = tmp_path / "bin" / "uv"
    uv.parent.mkdir()
    pick = f'case "$PWD" in */ops_identity) cat "{tmp_path}/identity.txt" ;; *) cat "{tmp_path}/pytest.txt" ;; esac'
    uv.write_text(f'#!/bin/sh\ncase "$*" in *pytest*) {pick} ;; esac\n')
    uv.chmod(0o755)
    run = suite("packages" if unit == "packages" else "service")
    env = {
        **os.environ,
        "PATH": f"{uv.parent}:{os.environ['PATH']}",
        "SERVICE": unit,
        "SHARD": "",
        "OPS_TEST_DATABASE_URL": "postgresql://unused",
        "RUNNER_TEMP": str(tmp_path),
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary.md"),
    }
    shell = ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", run]
    return subprocess.run(shell, cwd=ROOT, env=env, capture_output=True, text=True, check=False)


ON_POSTGRESQL = "tests/test_x.py::test_y[postgresql] PASSED [ 50%]"
# A URL as a test's parameter passes with no server: it is not a case that ran on SQL Server.
URL_ONLY = "tests/test_x.py::test_refused[mssql+aioodbc://u@h/db] PASSED [100%]"


@pytest.mark.parametrize("unit", ["packages", "kb-service"])
@pytest.mark.parametrize(
    ("other", "on_sql_server"),
    [
        ("tests/test_x.py::test_y[mssql] PASSED [100%]", True),
        ("tests/test_x.py::test_y[mssql-no-role] PASSED [100%]", True),
        ("tests/test_x.py::test_y[claim-mssql] PASSED [100%]", True),
        (URL_ONLY, False),
        (None, False),
    ],
)
def test_a_unit_that_passed_no_sql_server_case_is_red(
    tmp_path: Path, unit: str, other: str | None, on_sql_server: bool
) -> None:
    done = sql_server_step(tmp_path, unit, [ON_POSTGRESQL, *([other] if other else [])])
    assert (done.returncode == 0) is on_sql_server, done.stdout + done.stderr
    found = (2 if unit == "packages" else 1) if on_sql_server else 0
    assert f"{unit}: SQL Server passed {found}" in done.stdout, done.stdout


@pytest.mark.parametrize(("kind", "without_a_database_in_the_id"), [("service", True), ("packages", False)])
def test_only_the_cases_that_ran_on_postgresql_elsewhere_are_left_out(
    tmp_path: Path, kind: str, without_a_database_in_the_id: bool
) -> None:
    """A service's migration proof names no database in its id, so keeping `mssql` alone would lose it unseen."""
    run = suite(kind)
    cases = re.findall(r"^cases='(.+)'$", run, re.M)
    assert len(cases) == 1 and '-k "$cases"' in run, run
    (tmp_path / "test_x.py").write_text(
        "import pytest\n"
        "@pytest.mark.parametrize('on', ['postgresql', 'postgresql-late', 'late-postgresql', 'a-postgresql-b', "
        "'mssql', 'mssql-late', 'late-mssql', 'a-mssql-b', 'mssql+aioodbc://u@h/db'])\n"
        "def test_row(on): pass\n"
        "def test_on_postgresql(): pass\n"
        "def test_on_sql_server_from_the_baseline(): pass\n"
    )
    listing = [sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider", "-k", cases[0]]
    done = subprocess.run(listing, cwd=tmp_path, capture_output=True, text=True, check=True)
    kept = {line.split("::")[1] for line in done.stdout.splitlines() if "::" in line}
    on_sql_server = {f"test_row[{x}]" for x in ("mssql", "mssql-late", "late-mssql", "a-mssql-b")}
    others = {"test_row[mssql+aioodbc://u@h/db]", "test_on_postgresql", "test_on_sql_server_from_the_baseline"}
    assert kept == on_sql_server | (others if without_a_database_in_the_id else set())


def test_each_package_with_sql_server_tests_must_pass_one(tmp_path: Path) -> None:
    """A package that counts 0 is not covered by the cases of another."""
    ran = "tests/test_x.py::test_y[mssql] PASSED [100%]"
    done = sql_server_step(tmp_path, "packages", [ran], identity=[URL_ONLY])
    assert done.returncode != 0 and "no case on it: ops_identity" in done.stdout, done.stdout + done.stderr


@pytest.mark.parametrize("unit", ["packages", "kb-service"])
def test_a_unit_that_skipped_a_sql_server_case_is_red(tmp_path: Path, unit: str) -> None:
    ran = "tests/test_x.py::test_y[mssql] PASSED [ 60%]"
    skipped = "SKIPPED [1] tests/test_x.py:3: needs OPS_MSSQL_SERVER"
    done = sql_server_step(tmp_path, unit, [ON_POSTGRESQL, ran, skipped])
    assert done.returncode != 0, done.stdout + done.stderr


def test_every_package_with_a_sql_server_test_is_listed() -> None:
    """The job runs the listed packages only, so one left out would never be tested on SQL Server, unseen."""
    listed = json.loads((ROOT / "scripts/mssql-store-tests.json").read_text())["packages"]
    tests = [p for p in ROOT.glob("packages/*/tests/**/*.py") if "OPS_MSSQL_SERVER" in p.read_text()]
    assert sorted(listed) == sorted({p.relative_to(ROOT).parts[1] for p in tests})


def test_a_job_cancelled_during_setup_starts_no_sql_server_and_a_failed_setup_none() -> None:
    """The calling step runs when the job is cancelled, and `success()` alone is still true inside the action."""
    for step in SQL_SERVER[:3]:
        assert "success() && !cancelled()" in str(step.get("if")), step.get("name")


def test_every_suite_of_make_verify_is_a_job_of_the_full_run(planned: list[dict]) -> None:
    services = {s for j in planned if "service" in j for s in j["service"].split()}
    pools = {j["part"] for j in planned if "service" not in j}
    for pool in make_list("make/python.mk", "VERIFY_POOL"):
        service = f"{pool.removeprefix('pool-')}-service"
        assert service in services if (ROOT / "services" / service).is_dir() else pool in pools, pool
    assert {"checks 1/2", "checks 2/2", "scripts 1/2", "scripts 2/2", "sdk", "console-docs"} <= pools
    for service in services:
        verify = make_list(f"services/{service}/Makefile", "verify")
        parts = [j["part"] for j in planned if service in j.get("service", "").split()]
        if parts != ["verify"]:
            # A sharded suite runs `checks` and `test`; verify may hold nothing else but the database both bring up.
            assert set(verify) <= {"checks", "db-up", "test"}, (service, verify)
            shards = sorted(p for p in parts if p != "checks")
            assert "checks" in parts and shards == [f"test {i}/{len(shards)}" for i in range(1, len(shards) + 1)], parts


def test_every_step_of_make_verify_has_a_place_in_the_full_run() -> None:
    """A new prerequisite of `verify`, or a new step of python-verify, is red until a job of the full run has it."""
    runs = "\n".join(s.get("run", "") for s in JOBS["part"]["steps"])
    for target in make_list("Makefile", "verify"):
        assert target == "python-verify" or target in runs, target
    steps = re.findall(r"^\t\$\((PY_\w+)\)$", (ROOT / "make/python.mk").read_text().split("\npython-verify:")[1], re.M)
    by_step = {
        "PY_LINT": "python-lint",
        "PY_POOL": "python-pool",
        "PY_CHECKS": "python-checks",
        "PY_SCRIPTS": "python-scripts",
    }
    # python-verify comes first after its own line; the targets that follow repeat single steps.
    for name in steps[:4]:
        assert by_step[name] in runs, name
    assert set(steps) == set(by_step), steps


def test_a_part_of_the_full_run_runs_as_it_does_in_ci() -> None:
    part = JOBS["part"]["steps"]
    for job in ("service", "repo"):
        theirs = next(s for s in CI["jobs"][job]["steps"] if 'case "$PART" in' in s.get("run", ""))
        assert any(s.get("run") == theirs["run"] for s in part), job


def runs(condition: str, entry: dict) -> bool:
    """A step's `if:` for one matrix entry. It reads only the entry, in the few operators these steps use.
    `eval` with no builtins: the text is this repository's own workflow."""
    python = condition.removeprefix("${{").removesuffix("}}").replace("!=", " __ne__ ").replace("!", " not ")
    python = python.replace("__ne__", "!=").replace("&&", " and ").replace("||", " or ")
    python = python.replace("matrix.service", "service").replace("matrix.part", "part").strip()
    return bool(eval(python, {"__builtins__": {}}, {"service": entry.get("service", ""), "part": entry["part"]}))


def test_each_sql_server_unit_runs_its_one_suite() -> None:
    """A unit whose conditions match no suite step passes having counted nothing."""
    # The conditions' exact text: GitHub binds `!` tighter than `==`, so evaluating them here would mislead.
    found = {s["name"]: s["if"] for s in SQL_SERVER if s.get("name") in SUITES.values()}
    assert found == {
        SUITES["packages"]: "success() && !cancelled() && inputs.unit == 'packages'",
        SUITES["service"]: "success() && !cancelled() && inputs.unit != 'packages'",
    }


def test_every_job_of_the_full_run_runs_exactly_one_part(planned: list[dict]) -> None:
    """A job whose conditions match no step succeeds having run nothing."""
    parts = [
        s
        for s in JOBS["part"]["steps"]
        if s.get("name") in ("The service's part", "The repo's part", "Console and docs")
    ]
    assert len(parts) == 3
    for entry in planned:
        ran = [s["name"] for s in parts if runs(s["if"], entry)]
        assert len(ran) == 1, (entry, ran)
    assert step(JOBS["part"], "Console and docs")["run"] == "make console-verify docs-verify"


def test_no_failure_in_the_full_run_is_forgiven() -> None:
    for name, job in JOBS.items():
        assert "continue-on-error" not in job, name
        for each in job["steps"]:
            assert "continue-on-error" not in each, (name, each.get("name"))


@pytest.mark.parametrize(
    ("results", "green"),
    [
        (["success", "success"], True),
        (["success", "failure"], False),
        (["success", "cancelled"], False),
        (["success", "skipped"], False),
        (["skipped", "skipped"], False),
        ([], False),
    ],
)
def test_verify_is_red_unless_every_job_succeeded(results: list[str], green: bool) -> None:
    done = run_step(
        step(JOBS["verify"], "Every job succeeded")["run"],
        {"NEEDS": json.dumps({f"job{i}": {"result": r} for i, r in enumerate(results)})},
    )
    assert (done.returncode == 0) is green, done.stdout + done.stderr


def test_verify_waits_for_every_job_and_runs_whatever_they_did() -> None:
    assert JOBS["verify"]["if"] == "always()"
    assert set(JOBS["verify"]["needs"]) == set(JOBS) - {"verify"}
