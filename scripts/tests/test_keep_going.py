"""scripts/keep_going.sh, by failure mode: a failed check that stops the run so the checks after it never run,
and a run with a failed check that ends green."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "keep_going.sh"


def run(*args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(SCRIPT), *args], capture_output=True, text=True, check=False, env={**os.environ, **(env or {})}
    )


def test_every_check_runs_and_the_report_lists_each_failure_and_fails(tmp_path: Path) -> None:
    failed = str(tmp_path / "failed")
    assert run(failed, "sh", "-c", "exit 1").returncode == 0, "a failed check lets the next one run"
    after = run(failed, "sh", "-c", "echo next ran")
    assert after.returncode == 0 and "next ran" in after.stdout
    assert run(failed, "sh", "-c", "exit 3").returncode == 0
    report = run("--report", failed)
    assert report.returncode == 1, report.stdout
    assert "2 check(s) failed" in report.stdout and "(exit 1)" in report.stdout and "(exit 3)" in report.stdout


def test_on_github_a_failed_check_is_named_in_an_annotation_and_the_job_summary(tmp_path: Path) -> None:
    """The log of 44 of the 60 failed queue runs could not be read, so which entry of the check list failed was
    unknown. An annotation and the job summary are read through the API and the run page, not the log."""
    failed, summary = str(tmp_path / "failed"), tmp_path / "summary.md"
    github = {"GITHUB_ACTIONS": "true", "GITHUB_STEP_SUMMARY": str(summary)}
    first = run(failed, "sh", "-c", "echo 100%; exit 3", env=github)
    assert "::error title=Check failed::" in first.stdout, first.stdout
    assert "(exit 3)" in first.stdout.split("::error title=Check failed::")[1], "the annotation names the command"
    assert "100%25" in first.stdout, "a % in the command is escaped the way workflow commands need"
    run("--report", failed, env=github)
    assert "exit 3" in summary.read_text(), "the job summary lists the failed check"
    local = run(str(tmp_path / "other"), "sh", "-c", "exit 1", env={"GITHUB_ACTIONS": ""})
    assert "::error" not in local.stdout, "off GitHub the output is what it was"


def test_a_run_whose_checks_all_pass_reports_green(tmp_path: Path) -> None:
    failed = str(tmp_path / "failed")
    assert run(failed, "true").returncode == 0
    report = run("--report", failed)
    assert (report.returncode, report.stdout.strip()) == (0, "verify: every check passed")


def test_a_chained_check_that_fails_in_its_second_half_is_listed_and_fails_the_run() -> None:
    """Six checks in make/checks.mk are written `A && B`. keep_going.sh got only A, so B's failure never reached the
    "N check(s) failed" list. The second check shows the run goes on past the chained one."""
    root = SCRIPT.parents[1]
    made = subprocess.run(
        [
            "make", "-C", str(root), "-f", "make/checks.mk", "checks", f"ROOT={root}",
            "CHECKS=chained after", "check-run.chained=true && false", "check-run.after=true",
        ],
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    output = made.stdout + made.stderr
    assert made.returncode != 0, output
    assert "1 check(s) failed" in output and "true && false" in output, output
