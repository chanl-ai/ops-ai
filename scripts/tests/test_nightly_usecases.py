""".github/workflows/nightly-usecases.yml: GitHub runs a schedule from main's copy of the file, which lags develop by a
release, so main's older steps ran against develop's code (no shared stack: every scratch() script failed with
ConnectError). A run on any ref but develop must only dispatch the workflow on develop."""

from __future__ import annotations

import os
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = Path(os.environ.get("NIGHTLY_WORKFLOW", ROOT / ".github/workflows/nightly-usecases.yml"))


def test_a_run_off_develop_only_dispatches_the_workflow_on_develop() -> None:
    jobs = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]
    hop = jobs.get("on-develop") or {}
    runs = " ".join(s.get("run", "") for s in hop.get("steps", []))
    assert hop.get("if") == "github.ref != 'refs/heads/develop'" and "--ref develop" in runs, hop
    # Without actions: write the dispatch is refused at run time (HTTP 403), and nothing runs that night.
    assert (hop.get("permissions") or {}).get("actions") == "write", hop.get("permissions")
    for name, job in jobs.items():
        if name != "on-develop":
            assert "github.ref == 'refs/heads/develop'" in str(job.get("if", "")), (name, job.get("if"))


def test_no_artifact_upload_searches_from_a_hidden_folder() -> None:
    """upload-artifact skips a hidden search folder whole: one `.logs/*.log` line makes `.logs` the root, and then
    the `.logs/usecases` line beside it uploads nothing either. A red run kept no log to read."""
    hidden = []
    for file in sorted((ROOT / ".github").rglob("*.yml")):
        doc = yaml.safe_load(file.read_text(encoding="utf-8")) or {}
        jobs = list((doc.get("jobs") or {}).values()) + [doc.get("runs") or {}]
        for step in (s for job in jobs for s in job.get("steps") or []):
            with_ = step.get("with") or {}
            if "actions/upload-artifact@" not in step.get("uses", "") or with_.get("include-hidden-files"):
                continue
            for line in str(with_.get("path", "")).split():
                parts = line.split("/")
                wild = next((i for i, part in enumerate(parts) if "*" in part), len(parts))
                if wild and parts[wild - 1].startswith(".") and parts[wild - 1] != ".":
                    hidden.append(f"{file.name}: {line}")
    assert not hidden, hidden
