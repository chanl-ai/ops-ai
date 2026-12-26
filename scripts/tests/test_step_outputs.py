"""A workflow step that writes an output from a pipe, by failure mode: the command at the pipe's start fails, the step
ends green because GitHub runs it without pipefail, and a later step or job reads the empty output as "nothing to do"
and is skipped, so what it guards never ran."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = sorted((ROOT / ".github/workflows").glob("*.yml"))
# Steps whose pipe cannot pass a failure on: the version is read from one file and refused when it is empty.
EXEMPT = {("release-images.yml", "Version")}
PIPE = re.compile(r"(?<!\|)\|(?!\|)")


def fails_with_its_pipe(step: dict[str, Any]) -> bool:
    """`shell: bash` is GitHub's `bash -eo pipefail`; a step may also set it, or read PIPESTATUS itself."""
    return step.get("shell") == "bash" or "pipefail" in step["run"] or "PIPESTATUS" in step["run"]


def writes_an_output_and_pipes(run: str) -> bool:
    code = "\n".join(re.sub(r"(^|\s)#.*", "", line) for line in run.splitlines())
    return "GITHUB_OUTPUT" in code and PIPE.search(re.sub(r"'[^']*'", "''", code)) is not None


def test_a_step_that_writes_an_output_and_pipes_fails_with_its_pipe() -> None:
    found = [
        f"{path.name}: {name}"
        for path in WORKFLOWS
        for job in yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"].values()
        for step in job.get("steps", [])
        if writes_an_output_and_pipes(step.get("run", "")) and not fails_with_its_pipe(step)
        if (path.name, name := str(step.get("name") or step.get("id"))) not in EXEMPT
    ]
    assert found == [], "name `shell: bash` on these steps, or a failed command reads as an empty output"


@pytest.mark.parametrize(
    ("job", "key"),
    [("generated", "touched"), ("checks", "Lint and format the changed Python"), ("checks", "Types of the packages")],
)
def test_a_diff_that_fails_fails_the_step(tmp_path: Path, job: str, key: str) -> None:
    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))["jobs"]
    step = next(s for s in jobs[job]["steps"] if key in (s.get("id"), s.get("name")))
    (tmp_path / "scripts").mkdir()
    base = tmp_path / "scripts/ci-own-base.sh"
    base.write_text("#!/bin/sh\necho a-commit-git-does-not-have\n")
    base.chmod(0o755)
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    # The shells GitHub starts for a step with and without `shell: bash`.
    shell = ["bash", "--noprofile", "--norc", "-eo", "pipefail"] if step.get("shell") == "bash" else ["bash", "-e"]
    env = {"PATH": "/usr/bin:/bin", "BASE_SHA": "x", "GITHUB_OUTPUT": str(tmp_path / "out")}
    done = subprocess.run([*shell, "-c", step["run"]], cwd=tmp_path, env=env, capture_output=True, check=False)
    assert done.returncode != 0, done.stderr
