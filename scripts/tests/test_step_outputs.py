"""A step that goes on after a command failed, by failure mode: GitHub runs a step without pipefail, so a pipe's first
command fails and the step ends green with an empty output, and a later job reads it as "nothing to do"; an `if` or a
`< <(...)` drops the status whatever the shell, so a diff from a base git does not have checks nothing."""

from __future__ import annotations

import os
import re
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
# Workflows and the composite actions they call.
WORKFLOWS = sorted((ROOT / ".github").rglob("*.yml"))
# Steps the rule reads as a pipe that have none: the `|` of the version check separates two `case` patterns.
EXEMPT = {("release-images.yml", "Version")}
PIPE = re.compile(r"(?<!\|)\|(?!\|)")
# An `if` whose false branch fails the step, under the step's own `set -o pipefail`.
DROPS_EXEMPT = {("deploy-staging.yml", "Roll back to the release before")}
# What an `if`, `elif`, `while` or `until` tests: its status is the condition's and nothing else reads it.
CONDITION = re.compile(
    r"(?:^|;|&&|\|\||\bthen|\bdo|\belse|\{)\s*(?:(?:el)?if|while|until)\s(.*?)(?:;\s*(?:then|do)\b|$)", re.M
)


def fails_with_its_pipe(step: dict[str, Any]) -> bool:
    """`shell: bash` is GitHub's `bash -eo pipefail`; a step may also set it, or read PIPESTATUS itself."""
    return step.get("shell") == "bash" or "pipefail" in step["run"] or "PIPESTATUS" in step["run"]


def code_of(run: str) -> str:
    """The step without its comments and its quoted text, where a `|` is part of a pattern and not a pipe. Read one
    character at a time: a `$( )` inside double quotes is code again, with quotes of its own. Not read, and in no step
    today: a here-document's text (an apostrophe in it hides what follows), backticks inside double quotes, `$'...'`
    with an escaped quote, a comment straight after `;`, and a `case` arm inside a quoted `$( )`."""
    out: list[str] = []
    inside = ["code"]
    i = 0
    while i < len(run):
        c, two, here = run[i], run[i : i + 2], inside[-1]
        if c == "\\" and here != "single":
            out.append(" " if two == "\\\n" else "")
            i += 2
            continue
        if here == "single":
            if c == "'":
                inside.pop()
        elif here == "double":
            if c == '"':
                inside.pop()
            elif two == "$(":
                inside.append("sub")
                out.append(two)
                i += 2
                continue
        elif c in "'\"":
            inside.append("single" if c == "'" else "double")
            out.append("''")
        elif c == "#" and (i == 0 or run[i - 1] in " \t\n"):
            end = run.find("\n", i)
            i = len(run) if end < 0 else end
            continue
        else:
            if c == "(":
                inside.append("sub")
            elif c == ")" and len(inside) > 1:
                inside.pop()
            out.append(c)
        i += 1
    return "".join(out)


def writes_an_output_and_pipes(run: str) -> bool:
    # The raw step is searched for the output file: its name is usually quoted.
    return "GITHUB_OUTPUT" in run and PIPE.search(code_of(run)) is not None


def drops_a_status(run: str) -> bool:
    code = code_of(run)
    return "< <(" in code or any(PIPE.search(condition) for condition in CONDITION.findall(code))


def steps() -> list[tuple[str, str, dict[str, Any]]]:
    found: list[tuple[str, str, dict[str, Any]]] = []
    for path in WORKFLOWS:
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
        # A workflow holds jobs of steps; an action holds its steps under `runs`.
        jobs = [*document.get("jobs", {}).values(), document.get("runs", {})]
        found += [(path.name, str(s.get("name") or s.get("id")), s) for job in jobs for s in job.get("steps", [])]
    return found


def test_a_step_that_writes_an_output_and_pipes_fails_with_its_pipe() -> None:
    found = [
        f"{file}: {name}"
        for file, name, step in steps()
        if writes_an_output_and_pipes(step.get("run", "")) and not fails_with_its_pipe(step)
        if (file, name) not in EXEMPT
    ]
    assert found == [], "name `shell: bash` on these steps, or a failed command reads as an empty output"


@pytest.mark.parametrize(
    ("rule", "run"),
    [
        (
            writes_an_output_and_pipes,
            'n=$(git diff --name-only "$BASE_SHA" HEAD | wc -l)\necho "n=$n" >> "$GITHUB_OUTPUT"',
        ),
        (drops_a_status, 'if git diff --name-only "$BASE_SHA" HEAD | grep -q "^packages/"; then echo run; fi'),
    ],
    ids=["count-of-a-diff-to-an-output", "double-quoted-pattern-in-an-if"],
)
def test_a_pipe_after_a_quoted_variable_is_still_seen(rule: Callable[[str], bool], run: str) -> None:
    assert rule(run), code_of(run)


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
    # The caller's bash: the one in /bin on a Mac has no `mapfile`, and fails there whatever the step says.
    env = {"PATH": os.environ["PATH"], "BASE_SHA": "x", "GITHUB_OUTPUT": str(tmp_path / "out")}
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
