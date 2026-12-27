"""usecase_batch: the timeout counts from when the run gets a slot, not from when it was queued, and a cut ends
everything under the use case's command, not only the command."""

import contextlib
import importlib.util
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

SPEC = importlib.util.spec_from_file_location("usecase_batch", Path(__file__).resolve().parents[1] / "usecase_batch.py")
batch = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(batch)

# Stands in for `make usecase-test` behind at-most.py: waits for a slot, then touches the started file and finishes.
SLOT_THEN_FINISH = (
    "import os, time\ntime.sleep({wait})\nopen(os.environ['OPS_SLOT_STARTED_FILE'], 'w').close()\ntime.sleep({run})\n"
)

# Stands in for a runner that starts a service in a session of its own, which a process group does not hold.
OWN_SESSION_CHILD = (
    "import os, subprocess, sys\n"
    "child = subprocess.Popen(['sleep', '300'], start_new_session=True)\n"
    "open(sys.argv[1], 'w').write(str(child.pid))\n"
    "open(os.environ['OPS_SLOT_STARTED_FILE'], 'w').close()\n"
    "child.wait()\n"
)


def go(wait: float, run: float, timeout: int):
    cmd = [sys.executable, "-c", SLOT_THEN_FINISH.format(wait=wait, run=run)]
    return batch.run("uc-test", timeout, cmd)


def gone(pid: int) -> bool:
    """True once the process is no longer there; an orphan can take a moment to be reaped."""
    for _ in range(40):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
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


def test_the_tree_is_listed_each_parent_before_its_children(monkeypatch):
    """The order signals go out in. A child stopped first lets its parent go on to its failure path."""
    parents = {9: 7, 10: 9, 16: 7, 8: 16}  # child: parent; pids whose set order is not their family order
    table = "".join(f"{pid} {parent}\n" for pid, parent in parents.items())
    monkeypatch.setattr(batch.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, table, ""))
    tree = batch.process_tree(7)
    assert sorted(tree) == [7, 8, 9, 10, 16]
    assert all(tree.index(parent) < tree.index(child) for child, parent in parents.items()), tree


def test_a_cut_ends_a_descendant_that_started_its_own_session(tmp_path):
    pid = tmp_path / "pid"
    try:
        _, code, *_ = batch.run("uc-tree", 1, [sys.executable, "-c", OWN_SESSION_CHILD, str(pid)])
        assert code == 124
        assert gone(int(pid.read_text()))
    finally:
        end_it(pid)


def test_a_cut_asks_the_tree_to_stop_and_waits_for_it(tmp_path):
    pid, stopped = tmp_path / "pid", tmp_path / "stopped"
    # The command dies on TERM at once; its subshell, like a runner dropping its database, needs a second to stop.
    # The subshell touches the started file itself, once its trap exists: the 1 s limit counts from that file, and a
    # cut that lands before the trap (a starved CI runner) ends the subshell with no time to stop and leaves no mark.
    script = (
        '( trap \'sleep 1; touch "$2"; exit 0\' TERM; sleep 300 & echo $! > "$1"; '
        'touch "$OPS_SLOT_STARTED_FILE"; wait ) & wait'
    )
    try:
        _, code, *_ = batch.run("uc-tree", 1, ["sh", "-c", script, "sh", str(pid), str(stopped)])
        assert code == 124
        assert stopped.exists()
    finally:
        end_it(pid)
