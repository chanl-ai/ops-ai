"""Guards of the lane box verbs: a use-case pass is logged only for the tree the box holds, a sync never orphans
a commit made on the box, and walk and usecases make the same load check as run."""

from __future__ import annotations

import os
from pathlib import Path

from test_lane_box_workflow import LocalBox
from test_qa_batch_box import Box


def test_uc_refuses_a_box_that_does_not_hold_this_tree_and_logs_no_walk(tmp_path: Path) -> None:
    """A pass on files or a commit other than the Mac tree's would be logged for a commit nobody walked."""
    box = LocalBox(tmp_path)
    calm = tmp_path / "calm-loadavg"
    calm.write_text("0.50 0.50 0.50 1/100 1\n")
    (box.mac / "a.txt").write_text("edited here, never synced\n")
    unsynced = box.lane("uc", "ops-ai-box-1", "uc-1", BOX_LOADAVG=str(calm), BOX_CORES="4")
    box.git(box.mac, "checkout", "-q", "--", "a.txt")
    (box.mac / "e.txt").write_text("e\n")
    box.git(box.mac, "add", "-A")
    box.git(box.mac, "commit", "-q", "-m", "a commit the box lacks")
    other_head = box.lane("uc", "ops-ai-box-1", "uc-1", BOX_LOADAVG=str(calm), BOX_CORES="4")
    for why, done in (("an edit that was not synced", unsynced), ("a commit the box lacks", other_head)):
        said = done.stdout + done.stderr
        assert done.returncode != 0 and "box-sync" in said, (why, said)
    assert not (box.mac / ".logs").exists() and not (box.mac / ".git" / "walks.log").exists()
    assert not (box.home / "box" / "runs").exists() or not list((box.home / "box" / "runs").iterdir())  # no run started


def test_sync_refuses_while_the_box_branch_holds_a_commit_the_mac_does_not_have_and_names_it(tmp_path: Path) -> None:
    """A sync moves the box's branch to the Mac tree's commit, which would leave a commit made by hand on the box
    with no branch pointing at it."""
    box = LocalBox(tmp_path)
    inside = box.home / "ops-ai"
    (inside / "made-on-the-box.txt").write_text("x\n")
    box.git(inside, "add", "-A")
    box.git(inside, "commit", "-q", "-m", "made by hand on the box")
    lost = box.git(inside, "rev-parse", "--short", "HEAD")
    done = box.lane("sync", "ops-ai-box-1")
    said = done.stdout + done.stderr
    assert done.returncode != 0 and lost in said and "made by hand on the box" in said, said
    assert box.git(inside, "rev-parse", "--short", "HEAD") == lost  # nothing was moved


def test_walk_and_usecases_refuse_a_loaded_box_before_they_start_anything(tmp_path: Path) -> None:
    """run and uc refuse above the core count; so must the other heavy verbs, before their checkout or walker copy."""
    box = Box(tmp_path)
    load = tmp_path / "loadavg"
    load.write_text("5.20 3.00 2.00 1/100 999\n")
    # The stand-in box is this machine, and its use-case check (pgrep) sees the use-case runs of tests on other workers:
    # a pgrep that finds nothing keeps the box free, so the load is the only reason to refuse.
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "pgrep").write_text("#!/bin/sh\nexit 1\n")
    (bin_dir / "pgrep").chmod(0o755)
    stand_in = {
        "BOX_LOADAVG": str(load),
        "BOX_CORES": "4",
        "BOX_STALE_OK": "1",
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
    }
    for verb in (("walk", "ops-ai-box-1", "/work"), ("usecases", "ops-ai-box-1", "develop", "uc-1")):
        done = box.lane(*verb, **stand_in)
        said = done.stdout + done.stderr
        assert done.returncode != 0 and "load" in said and "5.2" in said, (verb, said)
