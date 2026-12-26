"""A step that goes on after a command failed, by failure mode: GitHub runs a step without pipefail, so a pipe's first
command fails and the step ends green with an empty output, and a later job reads it as "nothing to do"; an `if` or a
`< <(...)` drops the status whatever the shell, so a diff from a base git does not have checks nothing."""

from __future__ import annotations

import os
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
# An `if` whose false branch fails the step, under the step's own `set -o pipefail`.
DROPS_EXEMPT = {("deploy-staging.yml", "Roll back to the release before")}
QUOTED = re.compile(r"'[^']*'|\"[^\"$`]*\"")
IF_CONDITION = re.compile(r"(?:^|;|&&|\|\|)\s*(?:el)?if\s(.*?)(?:;\s*then\b|$)", re.M)


def fails_with_its_pipe(step: dict[str, Any]) -> bool:
    """`shell: bash` is GitHub's `bash -eo pipefail`; a step may also set it, or read PIPESTATUS itself."""
    return step.get("shell") == "bash" or "pipefail" in step["run"] or "PIPESTATUS" in step["run"]


def code_of(run: str) -> str:
    """The step without its comments and its quoted text, where a `|` is part of a pattern and not a pipe."""
    return QUOTED.sub("''", "\n".join(re.sub(r"(^|\s)#.*", "", line) for line in run.splitlines()))


def writes_an_output_and_pipes(run: str) -> bool:
    code = code_of(run)
    return "GITHUB_OUTPUT" in code and PIPE.search(code) is not None


def drops_a_status(run: str) -> bool:
    code = code_of(run)
    return "< <(" in code or any(PIPE.search(condition) for condition in IF_CONDITION.findall(code))


def steps() -> list[tuple[str, str, dict[str, Any]]]:
    return [
        (path.name, str(step.get("name") or step.get("id")), step)
        for path in WORKFLOWS
        for job in yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"].values()
        for step in job.get("steps", [])
    ]


def test_a_step_that_writes_an_output_and_pipes_fails_with_its_pipe() -> None:
    found = [
        f"{file}: {name}"
        for file, name, step in steps()
        if writes_an_output_and_pipes(step.get("run", "")) and not fails_with_its_pipe(step)
        if (file, name) not in EXEMPT
    ]
    assert found == [], "name `shell: bash` on these steps, or a failed command reads as an empty output"


def test_no_step_reads_a_command_through_an_if_or_a_process_substitution() -> None:
    found = [
        f"{file}: {name}"
        for file, name, step in steps()
        if drops_a_status(step.get("run", "")) and (file, name) not in DROPS_EXEMPT
    ]
    assert found == [], "put the command's output in a variable first: its failure is dropped here"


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


def test_the_local_run_stops_when_its_diff_fails() -> None:
    done = subprocess.run(
        ["bash", "scripts/verify-changed.sh", "a-commit-git-does-not-have"],
        cwd=ROOT,
        env={**os.environ, "VERIFY_CHANGED_PLAN": "1"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode != 0, done.stdout
