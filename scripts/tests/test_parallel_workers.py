"""How many pytest workers a suite gets (make/env.mk: PAR, PAR_MAX, PAR_AUTO, PAR_SUITES), by failure mode: a large
PAR starts more workers and database copies than the machine carries; the lowering is silent, so a slower run has no
stated cause; a suite that shares state between files is run in parallel and fails at random; a caller of many suites
that asks for workers is refused by the suites not proven safe, or its number beats the one a person typed; a suite
off the list runs on one worker without a word, so its slow run has no stated cause; a PAR_MAX that is not a number
caps nothing; the line about a running stack is never printed, or printing it changes how many workers a suite gets.
`make -n` prints the test recipe without running it; PAR_SUITES on the command line decides whether the suite is on
the list, so no case depends on which suites the list holds."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SUITE = "files-service"
# Without the caller's make and stack variables: a run started by `make test PAR=4` would hand its own PAR down.
CLEAN = {k: v for k, v in os.environ.items() if not k.startswith(("OPS_", "MAKE", "PAR", "STACK_"))}


def dry_run(*args: str, listed: bool = True) -> subprocess.CompletedProcess[str]:
    """`make -n test` of one suite, on the list of suites proven safe in parallel or off it."""
    on_list = f"PAR_SUITES={SUITE if listed else 'another-service'}"
    return subprocess.run(
        ["make", "-n", "--no-print-directory", "-C", str(ROOT / "services" / SUITE), "test", on_list, *args],
        env={**CLEAN, "OPS_INFRA": "external"},
        capture_output=True,
        text=True,
        check=False,
    )


def workers(run: subprocess.CompletedProcess[str]) -> tuple[str | None, str | None]:
    """(database copies scripts/test_db.py makes, pytest workers); None where the recipe asks for none."""
    assert run.returncode == 0 and "scripts/test_db.py" in run.stdout, run.stdout + run.stderr
    copies = re.search(r"--workers (\S+)", run.stdout)
    xdist = re.search(r"pytest -n (\S+) --dist loadfile", run.stdout)
    return (copies[1] if copies else None, xdist[1] if xdist else None)


def lowered_lines(run: subprocess.CompletedProcess[str]) -> list[str]:
    return [line for line in (run.stdout + run.stderr).splitlines() if "PAR_MAX" in line and "uv run" not in line]


def test_a_suite_never_gets_more_workers_than_par_max() -> None:
    assert workers(dry_run("PAR=8")) == ("4", "4"), "PAR=8 with the default PAR_MAX"
    assert workers(dry_run("PAR=8", "PAR_MAX=2")) == ("2", "2"), "PAR=8 PAR_MAX=2"
    assert workers(dry_run("PAR=3")) == ("3", "3"), "PAR=3 is under the cap and stays"


def test_a_lowered_par_says_so_in_one_line_and_a_par_under_the_cap_says_nothing() -> None:
    said = lowered_lines(dry_run("PAR=8"))
    assert len(said) == 1 and "PAR=8" in said[0] and re.search(r"\b4\b", said[0]), said
    assert lowered_lines(dry_run("PAR=3")) == []


def test_par_on_a_suite_not_proven_safe_in_parallel_still_refuses() -> None:
    run = dry_run("PAR=8", listed=False)
    assert run.returncode != 0 and "has not been proven safe in parallel" in run.stderr, run.stdout + run.stderr


def test_par_auto_gives_a_proven_suite_that_many_workers_up_to_the_cap_and_par_wins_over_it() -> None:
    assert workers(dry_run("PAR_AUTO=3")) == ("3", "3"), "PAR_AUTO=3"
    assert workers(dry_run("PAR_AUTO=8")) == ("4", "4"), "PAR_AUTO=8 is capped like PAR=8"
    assert workers(dry_run("PAR_AUTO=3", "PAR=2")) == ("2", "2"), "PAR=2 typed beside PAR_AUTO=3"


def test_par_auto_on_a_suite_not_proven_safe_runs_one_worker_without_refusing() -> None:
    assert workers(dry_run("PAR_AUTO=3", listed=False)) == (None, None)


def one_worker_lines(run: subprocess.CompletedProcess[str]) -> list[str]:
    return [line for line in (run.stdout + run.stderr).splitlines() if "one worker" in line and "uv run" not in line]


def test_par_auto_on_a_suite_not_proven_safe_says_in_one_line_that_it_runs_on_one_worker() -> None:
    run = dry_run("PAR_AUTO=3", listed=False)
    assert workers(run) == (None, None), "it still runs, on one worker"
    said = one_worker_lines(run)
    assert len(said) == 1 and SUITE in said[0] and re.search(r"PAR_SUITES|parallel", said[0]), run.stdout + run.stderr
    assert one_worker_lines(dry_run("PAR_AUTO=3")) == [], "a suite on the list gets its workers and says nothing"


@pytest.mark.parametrize("par_max", ["", "many"])
def test_a_par_max_that_is_not_a_number_stops_the_run_instead_of_letting_any_par_through(par_max: str) -> None:
    run = dry_run("PAR=16", f"PAR_MAX={par_max}")
    shown = run.stdout + run.stderr
    assert run.returncode != 0 and "PAR_MAX" in run.stderr, shown
    assert "-n 16" not in run.stdout and "--workers 16" not in run.stdout, shown


def test_the_test_recipe_notes_a_running_stack_and_gives_the_same_workers() -> None:
    for args, same in ((("PAR=2",), ("2", "2")), ((), (None, None))):
        run = dry_run(*args)
        assert re.search(r"scripts/stack_guard\.py note\b", run.stdout), run.stdout + run.stderr
        assert workers(run) == same, f"{args}: the workers of a run without the note"
