"""usecase_batch: the timeout counts from when the run gets a slot, not from when it was queued, and a cut ends the
use case's whole process group, not only the command."""

import contextlib
import importlib.util
import os
import signal
import sys
import time
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location("usecase_batch", Path(__file__).resolve().parents[1] / "usecase_batch.py")
batch = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(batch)

# Stands in for `make usecase-test` behind at-most.py: waits for a slot, then touches the started file and finishes.
SLOT_THEN_FINISH = (
    "import os, time\ntime.sleep({wait})\nopen(os.environ['OPS_SLOT_STARTED_FILE'], 'w').close()\ntime.sleep({run})\n"
)


def go(wait: float, run: float, timeout: int):
    cmd = [sys.executable, "-c", SLOT_THEN_FINISH.format(wait=wait, run=run)]
    return batch.run("uc-test", timeout, cmd)


def tree(script: str, *files: Path, timeout: int = 1):
    """Runs `sh -c script` as a use case, the files as $1 and $2. The script touches the started file once it is set
    up, so the timeout counts from then."""
    return batch.run("uc-tree", timeout, ["sh", "-c", script, "sh", *map(str, files)])


def gone(pid: int) -> bool:
    """True once the process is no longer there; a zombie counts (macOS answers EPERM for one, init reaps it soon)."""
    for _ in range(40):
        try:
            os.kill(pid, 0)
        except (ProcessLookupError, PermissionError):
            return True
        time.sleep(0.05)
    return False


def end_it(pidfile: Path) -> None:
    """Cleanup for a run that left its `sleep` behind."""
    with contextlib.suppress(FileNotFoundError, ValueError, ProcessLookupError):
        os.kill(int(pidfile.read_text()), signal.SIGKILL)


def test_wait_for_a_slot_longer_than_the_timeout_still_passes():
    _, code, waited, ran, _ = go(wait=1.5, run=0.1, timeout=1)
    assert code == 0
    assert waited >= 1.5 and ran < 1


def test_a_run_that_overruns_after_getting_its_slot_times_out_with_the_split():
    _, code, waited, ran, _ = go(wait=0.3, run=5, timeout=1)
    assert code == 124
    assert 0.3 <= waited < 1 and 1 <= ran < 3


def test_a_log_outside_the_checkout_prints_its_absolute_path(tmp_path):
    assert batch.shown(tmp_path / "uc-1-api.log") == str(tmp_path / "uc-1-api.log")
    assert batch.shown(batch.ROOT / ".logs" / "x.log") == ".logs/x.log"


def test_a_cut_ends_what_the_command_started_not_only_the_command(tmp_path):
    pid = tmp_path / "pid"
    try:
        _, code, *_ = tree('sleep 300 & echo $! > "$1"; touch "$OPS_SLOT_STARTED_FILE"; wait', pid)
        assert code == 124
        assert gone(int(pid.read_text()))
    finally:
        end_it(pid)


def test_a_cut_asks_the_tree_to_stop_and_waits_for_it(tmp_path):
    pid, stopped = tmp_path / "pid", tmp_path / "stopped"
    # The command dies on TERM at once; its subshell, like a runner dropping its database, needs a second to stop.
    script = (
        '( trap \'sleep 1; touch "$2"; exit 0\' TERM; sleep 300 & echo $! > "$1"; wait ) & '
        'touch "$OPS_SLOT_STARTED_FILE"; wait'
    )
    try:
        _, code, *_ = tree(script, pid, stopped)
        assert code == 124
        assert stopped.exists()
    finally:
        end_it(pid)


def test_an_exception_while_waiting_also_ends_the_tree(tmp_path):
    pid = tmp_path / "pid"

    def interrupt(*_):
        raise RuntimeError("interrupted")

    before = signal.signal(signal.SIGALRM, interrupt)
    signal.alarm(1)
    try:
        with pytest.raises(RuntimeError, match="interrupted"):
            tree('sleep 300 & echo $! > "$1"; touch "$OPS_SLOT_STARTED_FILE"; wait', pid, timeout=60)
        assert gone(int(pid.read_text()))
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, before)
        end_it(pid)
