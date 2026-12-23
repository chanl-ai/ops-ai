"""scripts/sprite-lane.sh verbs of the lane box workflow (sync, commit, uc, open), run from a Mac tree against a
stand-in box. The builder edits on the Mac and the stack, use cases and evidence live on the box."""

from __future__ import annotations

import os
import re
import shutil
import socket
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "sprite-lane.sh"

# `sprite exec ... -- <command>` runs the command here with HOME at the box's folder, so ~/ops-ai is the box's checkout.
SPRITE = """#!/usr/bin/env bash
case "$1" in
  list) echo "${STUB_LISTED:-ops-ai-box-1}"; exit 0 ;;
  exec) shift ;;
  *) echo "stub: sprite $*" >&2; exit 2 ;;
esac
printf '%s\\n' "$*" >> "$STUB_CALLS"
while [ "$1" != -- ]; do shift; done
shift
export HOME=$STUB_HOME
exec "$@"
"""

# The box's make, as far as these verbs use it: `make commit` commits what is in the checkout, `make uc` leaves a
# video and a trace per story and a report (UC_RC is the run's result).
MAKE = """#!/bin/sh
for a in "$@"; do case "$a" in MSG=*) msg=${a#MSG=} ;; esac; done
case " $* " in
  *" commit "*) git add -A && git commit -q -m "${msg:-change}" ;;
  *" uc "*)
    echo "$* UC_MODEL=${UC_MODEL:-} UC_API_FROM=${UC_API_FROM:-} UC_API_TO=${UC_API_TO:-}" >> "$HOME/make-uc-args"
    case " $* " in *" LAYER=api "*) ;; *)
      for s in story-a story-b; do
        mkdir -p "test-results/$s"; : > "test-results/$s/video.webm"; : > "test-results/$s/trace.zip"
      done ;;
    esac
    echo '{}' > test-results/report.json
    exit "${UC_RC:-0}" ;;
esac
exit 0
"""

IDENTITY = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}


class LocalBox:
    """A Mac tree (a git repository with a committed base) and a stand-in box whose ~/ops-ai is a clone of that base."""

    def __init__(self, tmp: Path) -> None:
        self.tmp, self.mac, self.home, self.bin = tmp, tmp / "mac", tmp / "box-home", tmp / "bin"
        for d in (self.mac, self.home, self.bin):
            d.mkdir()
        for name, text in (("sprite", SPRITE), ("make", MAKE)):
            (self.bin / name).write_text(text)
            (self.bin / name).chmod(0o755)
        self.calls = tmp / "calls"
        self.env = {
            **os.environ,
            **IDENTITY,
            "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
            "SPRITE_BIN": str(self.bin / "sprite"),
            "SPRITE_ORG": "chanl",
            "STUB_HOME": str(self.home),
            "STUB_CALLS": str(self.calls),
            "OWNER": "lane-box-test",
            "BOX_LOCK_RENEW": "97",
        }
        self.git(self.mac, "init", "-q", "-b", "work")
        for name, text in (("a.txt", "a\n"), ("b.txt", "b\n"), ("d.txt", "d\n"), ("dir/e.txt", "e\n")):
            (self.mac / name).parent.mkdir(exist_ok=True)
            (self.mac / name).write_text(text)
        self.git(self.mac, "add", ".")
        self.git(self.mac, "commit", "-q", "-m", "base")
        self.git(self.tmp, "clone", "-q", str(self.mac), str(self.home / "ops-ai"))

    def git(self, cwd: Path, *args: str) -> str:
        done = subprocess.run(["git", *args], cwd=cwd, env=self.env, capture_output=True, text=True, check=True)
        return done.stdout.strip()

    def lane(self, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
        """sprite-lane.sh run from the Mac tree, as a builder runs it."""
        return subprocess.run(
            ["bash", str(SCRIPT), *args],
            cwd=self.mac,
            env={**self.env, **env},
            capture_output=True,
            text=True,
            timeout=90,
            check=False,
        )

    @staticmethod
    def files(root: Path) -> dict[str, bytes]:
        return {
            str(p.relative_to(root)): p.read_bytes()
            for p in root.rglob("*")
            if p.is_file() and not {".git", "test-results", ".logs"} & set(p.relative_to(root).parts)
        }


def test_sync_makes_the_box_tree_match_the_mac_tree_after_an_add_a_rename_a_delete_and_a_branch_switch(
    tmp_path: Path,
) -> None:
    """The slice is edited on the Mac and run on the box, so a file the sync misses never reaches the use case."""
    box = LocalBox(tmp_path)
    (box.mac / "a.txt").write_text("changed\n")
    (box.mac / "new").mkdir()
    (box.mac / "new" / "n.txt").write_text("n\n")
    (box.mac / "b.txt").rename(box.mac / "c.txt")
    (box.mac / "d.txt").unlink()
    for step in ("a slice with an add, a change, a rename and a delete", "after a branch switch"):
        if step == "after a branch switch":
            box.git(box.mac, "checkout", "-q", "-b", "other")
            (box.mac / "a.txt").unlink()
            (box.mac / "f.txt").write_text("f\n")
            box.git(box.mac, "add", "-A")
            box.git(box.mac, "commit", "-q", "-m", "other")
        done = box.lane("sync", "ops-ai-box-1")
        said = done.stdout + done.stderr
        assert done.returncode == 0, (step, said)
        mac_hash = re.search(r"mac tree ([0-9a-f]{8,})", said)
        box_hash = re.search(r"box tree ([0-9a-f]{8,})", said)
        assert mac_hash and box_hash and mac_hash.group(1) == box_hash.group(1), (step, said)
        assert box.files(box.home / "ops-ai") == box.files(box.mac), step


def test_commit_makes_the_commit_on_the_box_and_the_mac_tree_ends_clean_on_the_same_commit(tmp_path: Path) -> None:
    """A files-only tree has no installs, so the repo's commit checks run on the box; the Mac tree must then be that
    commit with nothing left over, or the push from the Mac sends something other than what the checks saw."""
    box = LocalBox(tmp_path)
    (box.mac / "a.txt").write_text("changed\n")
    (box.mac / "n.txt").write_text("n\n")
    assert box.lane("sync", "ops-ai-box-1").returncode == 0
    done = box.lane("commit", "ops-ai-box-1", "feat: change a and add n")
    assert done.returncode == 0, done.stdout + done.stderr
    assert box.git(box.mac, "rev-parse", "HEAD") == box.git(box.home / "ops-ai", "rev-parse", "HEAD")
    assert box.git(box.mac, "status", "--porcelain") == ""
    assert box.git(box.mac, "log", "-1", "--format=%s") == "feat: change a and add n"


def test_uc_brings_each_storys_video_and_trace_and_the_report_back_under_logs_on_the_mac(tmp_path: Path) -> None:
    """The evidence is made on the box; a run that leaves it there is a run nobody can show. A failing run still brings
    its evidence and fails the command."""
    box = LocalBox(tmp_path)
    for rc in ("0", "1"):
        done = box.lane("uc", "ops-ai-box-1", "uc-1", UC_RC=rc)
        fetched = sorted(p.name for p in (box.mac / ".logs").rglob("*") if p.is_file())
        assert (done.returncode == 0) == (rc == "0"), (rc, done.stdout + done.stderr)
        assert fetched == ["report.json", "trace.zip", "trace.zip", "video.webm", "video.webm"], (rc, fetched)
        shutil.rmtree(box.mac / ".logs")


def test_uc_runs_the_ui_layer_unless_the_api_layer_is_asked_for_and_refuses_any_other(tmp_path: Path) -> None:
    """A Gherkin use case runs at the api layer too; the verb ran LAYER=ui whatever was asked."""
    layers = {}
    for n, given in enumerate(((), ("api",), ("cli",))):  # a run logs a walk, so each asks a fresh box
        (tmp_path / str(n)).mkdir()
        box = LocalBox(tmp_path / str(n))
        for tree in (box.home / "ops-ai", box.mac):  # equal on both sides, so the tree check still holds
            (tree / ".env").write_text("OPS_PUBLIC_ORIGIN=https://box.example\n")
        done = box.lane("uc", "ops-ai-box-1", "uc-1", *given)
        made = box.home / "make-uc-args"
        layers[given] = (done.returncode, made.read_text() if made.exists() else "", done.stdout + done.stderr)
    assert layers[()][0] == 0 and "LAYER=ui" in layers[()][1], layers[()]
    assert "UC_MODEL=stand-in" in layers[()][1], layers[()]  # the box stack's model is the stand-in; @model stories run
    # The console calls its public address, behind the box gate: the ui browser is sent to the front door.
    assert "UC_API_FROM=https://box.example UC_API_TO=http://127.0.0.1:8082" in layers[()][1], layers[()]
    assert "no video" not in layers[("api",)][2], layers[("api",)]  # the api layer opens no browser: no video, no trace
    assert layers[("api",)][0] == 0 and "LAYER=api" in layers[("api",)][1], layers[("api",)]
    assert layers[("cli",)][0] != 0 and "ui or api" in layers[("cli",)][2] and not layers[("cli",)][1], layers[("cli",)]


def test_open_refuses_a_port_already_held_names_what_holds_it_and_sends_nothing_to_the_box(tmp_path: Path) -> None:
    """The local address is the box's port on this Mac. A forward on a used port would fail late and half open."""
    box = LocalBox(tmp_path)
    holder = socket.socket()
    holder.bind(("127.0.0.1", 0))
    holder.listen(1)
    port = holder.getsockname()[1]
    try:
        result = box.lane("open", "ops-ai-box-1", BOX_OPEN_PORT=str(port))
    finally:
        holder.close()
    said = result.stdout + result.stderr
    assert result.returncode != 0 and str(port) in said and str(os.getpid()) in said, said
    assert not box.calls.exists(), box.calls.read_text()  # refused before anything reached the box
