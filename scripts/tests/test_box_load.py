"""The load check of a box run: a heavy verb refuses to start on a loaded box, and a run that keeps the box
overloaded is stopped. Runs on the stand-in box of test_qa_batch_box.py. The box's one-minute load and core count
are read from BOX_LOADAVG (a /proc/loadavg file) and BOX_CORES, which these tests set and a real box leaves alone."""

from __future__ import annotations

import time
from pathlib import Path

from test_qa_batch_box import Box


def test_a_run_is_refused_while_the_box_load_is_above_its_cores_and_starts_once_it_is_not(tmp_path: Path) -> None:
    """One heavy run on top of a loaded box slows every use case into its time limit."""
    box = Box(tmp_path)
    load = tmp_path / "loadavg"
    stand_in = {"BOX_LOADAVG": str(load), "BOX_CORES": "4"}
    load.write_text("5.20 3.00 2.00 1/100 999\n")
    refused = box.lane("run", "ops-ai-box-1", "--", "echo must-not-run", **stand_in)
    said = refused.stdout + refused.stderr
    assert refused.returncode != 0 and "load" in said and "5.2" in said and "4" in said, said
    assert "must-not-run" not in said and not list(box.runs.iterdir()), said  # nothing was started
    load.write_text("3.00 3.00 2.00 1/100 999\n")
    started = box.lane("run", "ops-ai-box-1", "--", "echo ran-fine", **stand_in)
    assert started.returncode == 0 and "ran-fine" in started.stdout, started.stdout + started.stderr


def test_a_run_whose_load_stays_above_twice_the_cores_is_stopped_with_its_log_and_the_box_still_answers(
    tmp_path: Path,
) -> None:
    """The run itself raises the stand-in load after it starts. BOX_LOAD_HOLD is the seconds the load must stay above
    twice the cores (60 on a real box)."""
    box = Box(tmp_path)
    load = tmp_path / "loadavg"
    load.write_text("1.00 1.00 1.00 1/100 999\n")
    script = f'echo before-the-load\nsleep 1\necho "9.00 9.00 9.00 1/100 999" > {load}\nsleep 25'
    started = time.monotonic()
    done = box.lane("run", "ops-ai-box-1", "--", script, BOX_LOADAVG=str(load), BOX_CORES="4", BOX_LOAD_HOLD="2")
    said = done.stdout + done.stderr
    assert done.returncode != 0 and "load" in said, said
    assert time.monotonic() - started < 20, said  # stopped by the watchdog, not by the run's own end
    (log,) = (tmp_path / ".logs" / "box-runs").glob("ops-ai-box-1-*/run.log")
    assert "before-the-load" in log.read_text()  # the log is kept
    assert box.box("running").stdout.strip() == "" and box.box("busy").returncode == 0  # the box answers; nothing runs
