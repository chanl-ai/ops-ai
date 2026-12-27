"""ci-local keeps every planned job for a shared file, and for --full; it never narrows those."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ci_local import Job, apply_impacted, build_jobs  # pyright: ignore[reportMissingImports]

ROOT = Path(__file__).resolve().parents[2]


def planned() -> list[Job]:
    return [
        Job("checks", "checks", commands=["make -s checks"]),
        Job("service", "service: kb-service verify", commands=["make python-verify"]),
    ]


def test_a_shared_build_file_or_contract_change_keeps_every_planned_job() -> None:
    for path in ("uv.lock", "packages/contracts/src/c/x.py", ".github/workflows/ci.yml"):
        jobs, note = apply_impacted(planned(), [path], "origin/develop")
        assert [j.name for j in jobs] == ["checks", "service"] and "every planned job" in note, path


def test_full_runs_every_planned_job_and_prints_no_impacted_note() -> None:
    out = subprocess.run(
        [sys.executable, "scripts/ci_local.py", "--plan", "--full"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert "impacted tests only" not in out and "no test is affected" not in out and "[service:" in out


def test_a_matrix_step_that_runs_only_on_a_push_or_in_the_queue_is_not_run_locally() -> None:
    job = {
        "strategy": {"matrix": {"include": "${{ fromJSON(needs.plan.outputs.service_jobs) }}"}},
        "steps": [
            {"name": "tests", "run": "make test"},
            {"name": "record", "if": "${{ success() && github.event_name == 'push' }}", "run": "python3 record.py"},
        ],
    }
    plan = {"service_jobs": '[{"service":"kb-service","part":"verify"}]'}
    [built] = build_jobs({"jobs": {"service": job}}, {}, plan)
    assert built.commands == ["make test"], built.commands
