"""pytest_crash.py: what a log of a crashed test process says, and nothing for a log of any other run."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DUMP = 'Current thread 0x00007f (most recent call first):\n  File "/repo/tests/test_a.py", line 7 in test_boom\n'
FATAL = "Fatal Python error: Segmentation fault\n\n" + DUMP
OTHERS = "Thread 0x1 (most recent call first):\n" + '  File "wait.py", line 1 in wait\n' * 70

LOGS = {
    "in a test": (
        f"tests/test_a.py::test_ok PASSED [ 50%]\ntests/test_a.py::test_boom[a b - c] {FATAL}",
        [
            "Fatal Python error: Segmentation fault",
            "line 7 in test_boom",
            "no result: tests/test_a.py::test_boom[a b - c]",
        ],
    ),
    "after a result": (
        f"tests/test_a.py::test_td PASSED                  [ 50%]{FATAL}",
        ["had its result (PASSED), so the crash came after it: tests/test_a.py::test_td"],
    ),
    "before any test": (f"collecting ... {FATAL}", ["no test had started"]),
    "output between a test and its result": (
        f"tests/test_a.py::test_loud printed\nPASSED\ntests/test_a.py::test_boom {FATAL}",
        ["no result: tests/test_a.py::test_boom"],
    ),
    "two workers": (
        "created: 2/2 workers\ntests/test_a.py::test_one \ntests/test_b.py::test_two \n"
        f"tests/test_c.py::test_three {FATAL}"
        "[gw1] node down: Not properly terminated\nworker 'gw1' crashed while running 'tests/test_a.py::test_one'\n"
        "worker 'gw0' crashed while running 'tests/test_b.py::test_two'\n",
        ["worker gw1: tests/test_a.py::test_one", "worker gw0: tests/test_b.py::test_two"],
    ),
    "workers, cut off": (
        "created: 2/2 workers\ntests/test_a.py::test_done \ntests/test_a.py::test_one \n"
        f"[gw0] [ 16%] PASSED tests/test_a.py::test_done \n{FATAL}",
        ["no result: tests/test_a.py::test_one"],
    ),
    "a quoted id in a worker": (
        f"created: 2/2 workers\ntests/test_a.py::test_q \n{FATAL}[gw1] node down: Not properly terminated\n"
        "worker 'gw1' crashed while running \"tests/test_a.py::test_q[it's a]\"\n",
        ["worker gw1: tests/test_a.py::test_q[it's a]"],
    ),
    "after the warnings": (
        "tests/test_a.py::test_boom PASSED [100%]\n===== warnings summary =====\ntests/test_a.py::test_warns\n"
        f"  UserWarning: old\n===== 1 passed, 1 warning in 0.1s =====\n{FATAL}",
        ["had its result (PASSED), so the crash came after it: tests/test_a.py::test_boom"],
    ),
    "a long stack of other threads first": (
        f"tests/test_a.py::test_boom Fatal Python error: Aborted\n\n{OTHERS}\n{DUMP}",
        ["line 7 in test_boom", "no result: tests/test_a.py::test_boom"],
    ),
}


def said(log: Path, *flags: str) -> str:
    argv = [sys.executable, str(ROOT / "scripts/pytest_crash.py"), *flags, str(log)]
    return subprocess.run(argv, capture_output=True, text=True, check=True).stdout


@pytest.mark.parametrize("case", LOGS)
def test_a_crashed_run_says_why_and_which_test(tmp_path: Path, case: str) -> None:
    text, expected = LOGS[case]
    log = tmp_path / "log"
    log.write_bytes(text.encode() + b"\xff\n")

    out = said(log)

    for line in expected:
        assert line in out, out
    assert "test_done" not in out and "test_ok" not in out, out
    # With the stack already on screen, only the test is named.
    assert "Current thread" not in said(log, "--name") and expected[-1].split(": ")[-1] in said(log, "--name")
    # Any other run, a failed one or one its hang watch ended among them, adds nothing.
    log.write_text("tests/test_a.py::test_ok PASSED\ntests/test_a.py::test_no FAILED\nhang: tests/test_a.py::test_x\n")
    assert said(log) == "" and said(tmp_path / "missing") == ""
    # A test that failed because a process of its own crashed: this run finished, so it did not.
    log.write_text(f"tests/test_a.py::test_child FAILED\n===== FAILURES =====\n{FATAL}===== 1 failed in 0.2s =====\n")
    assert said(log) == ""
