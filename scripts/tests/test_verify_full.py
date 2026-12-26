"""verify-full.yml is `make verify` spread over jobs: nothing it runs may drop out, and the job that sums them
up is red unless every one of them succeeded."""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
CI = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
JOBS = yaml.safe_load((ROOT / ".github/workflows/verify-full.yml").read_text())["jobs"]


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


@pytest.fixture(scope="module")
def planned(tmp_path_factory: pytest.TempPathFactory) -> list[dict]:
    out = tmp_path_factory.mktemp("plan")
    done = run_step(step(JOBS["plan"], "Plan the jobs")["run"], {"RUNNER_TEMP": str(out), "GITHUB_OUTPUT": f"{out}/o"})
    assert done.returncode == 0, done.stdout + done.stderr
    return json.loads((out / "o").read_text().removeprefix("jobs="))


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
