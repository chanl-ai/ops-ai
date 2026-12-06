"""The box half of `make qa-batch`, run against a throwaway repository with a real remote. The evidence branch must
never reach the remote (a push would start CI on it and could open a pull request), a pull request that conflicts
must leave the batch, and `down` must leave nothing behind.

The rest follow a run on a stand-in box: a HOME for the box half, a stub `sprite` that runs each exec here, and the real
scripts/sprite-lane.sh polling it. They cover a run that outlives one exec (a single exec held open for hours ended with
"connection closed" and the run half done), the layers the picker may choose, and what a failed command tells."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

import qa_batch  # noqa: E402

BOX = SCRIPTS / "qa-batch-box.sh"
LANE = SCRIPTS / "sprite-lane.sh"

# The sprite CLI as far as sprite-lane.sh uses it here: `list` names the box and `exec ... -- <command>` runs the
# command on this machine with HOME at the stand-in box. STUB_DROP names polls (by number) whose exec ends with a
# dropped connection after the box answered, `all` drops every poll; STUB_HANG names polls that never answer.
STUB = """#!/usr/bin/env bash
case "$1" in
  list) echo ops-ai-box-1; exit 0 ;;
  exec) shift ;;
  *) echo "stub: sprite $*" >&2; exit 2 ;;
esac
while [ "$1" != -- ]; do shift; done
shift
export HOME=$STUB_HOME
if [ "$1 $2 $3 $4" = "bash -s -- poll" ]; then
  n=$(($(cat "$STUB_STATE/polls" 2>/dev/null || echo 0) + 1))
  echo "$n" >"$STUB_STATE/polls"
  for h in ${STUB_HANG:-}; do [ "$h" = "$n" ] && sleep 30; done
  for d in ${STUB_DROP:-}; do
    if [ "$d" = all ] || [ "$d" = "$n" ]; then
      "$@" >/dev/null
      echo "Error: connection closed" >&2
      exit 1
    fi
  done
fi
exec "$@"
"""


def git(cwd: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@t",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@t",
    }
    return subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True, text=True).stdout.strip()


def test_the_evidence_branch_stays_in_the_box_and_a_conflict_leaves_the_batch(tmp_path: Path) -> None:
    remote, seed, box = tmp_path / "remote.git", tmp_path / "seed", tmp_path / "box"
    git(tmp_path, "init", "-q", "--bare", "-b", "develop", str(remote))
    git(tmp_path, "clone", "-q", str(remote), str(seed))
    (seed / "a.txt").write_text("base\n")
    git(seed, "add", "a.txt")
    git(seed, "commit", "-qm", "base")
    git(seed, "push", "-q", "origin", "HEAD:develop")
    heads = {}
    for n, (name, text) in {1: ("b.txt", "one\n"), 2: ("a.txt", "two\n"), 3: ("a.txt", "three\n")}.items():
        git(seed, "checkout", "-q", "-B", f"pr{n}", "origin/develop")
        (seed / name).write_text(text)
        git(seed, "add", name)
        git(seed, "commit", "-qm", f"pr {n}")
        git(seed, "push", "-q", "origin", f"HEAD:refs/pull/{n}/head")
        heads[n] = git(seed, "rev-parse", "HEAD")
    git(tmp_path, "clone", "-q", str(remote), str(box))
    before = git(box, "ls-remote", "origin")
    env = {**os.environ, "QA_REPO": str(box), "QA_WT": str(tmp_path / "wt"), "QA_LOCK": str(tmp_path / "lock")}

    def run(*args: str) -> str:
        return subprocess.run(["bash", str(BOX), *args], env=env, check=True, capture_output=True, text=True).stdout

    out = run("up", "t1", f"1:{heads[1]}", f"2:{heads[2][:12]}", f"3:{heads[3]}")
    lines = out.splitlines()
    assert "merged 1" in lines and "merged 2" in lines and "conflict 3" in lines  # 3 touches the file 2 changed
    evidence = git(box, "rev-parse", "qa-batch/t1/evidence")
    assert (
        git(box, "rev-parse", f"{evidence}^2") and (box / "b.txt").exists() is False
    )  # a merge commit, never checked out in the box
    assert git(box, "ls-remote", "origin") == before  # nothing reached the remote
    assert subprocess.run(
        ["bash", str(BOX), "busy"], env=env, capture_output=True, text=True, check=False
    ).stdout.startswith("busy")

    run("down", "t1")
    assert git(box, "branch", "--list", "qa-batch/*") == ""
    assert not Path(tmp_path / "lock").exists()
    assert git(box, "ls-remote", "origin") == before

    with pytest.raises(SystemExit):  # the script's one command runner refuses a push as well
        qa_batch.sh("git", "push", "origin", "qa-batch/t/evidence")


class Box:
    """A stand-in box (a HOME the box half runs in, a stub sprite CLI) and the laptop side that drives it."""

    def __init__(self, tmp: Path) -> None:
        self.tmp, self.home, self.state = tmp, tmp / "box-home", tmp / "stub-state"
        self.home.mkdir()
        self.state.mkdir()
        stub = tmp / "sprite"
        stub.write_text(STUB)
        stub.chmod(0o755)
        self.env = {
            **{k: v for k, v in os.environ.items() if not k.startswith(("BOX_RUN_", "STUB_"))},
            "SPRITE_BIN": str(stub),
            "STUB_HOME": str(self.home),
            "STUB_STATE": str(self.state),
            "BOX_LOCK_HELD": "ops-ai-box-1",  # the box lock has its own rules; these runs take none
            "BOX_RUN_POLL": "0.3",
            "BOX_RUN_BACKOFF": "0",
            "BOX_STOP_GRACE": "0",
        }

    def lane(self, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
        """scripts/sprite-lane.sh as a person runs it, from a folder of its own (its .logs land there)."""
        return subprocess.run(
            ["bash", str(LANE), *args],
            cwd=self.tmp,
            env={**self.env, **env},
            capture_output=True,
            text=True,
            timeout=90,
            check=False,
        )

    def box(self, *args: str) -> subprocess.CompletedProcess[str]:
        """scripts/qa-batch-box.sh as the box runs it."""
        return subprocess.run(
            ["bash", str(BOX), *args],
            env={**self.env, "HOME": str(self.home)},
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )

    @property
    def runs(self) -> Path:
        return self.home / "box" / "runs"

    def out(self, id_: str) -> Path:
        return self.tmp / ".logs" / "box-runs" / f"ops-ai-box-1-{id_}"


def test_a_dropped_or_hung_poll_is_retried_and_the_run_completes(tmp_path: Path) -> None:
    box = Box(tmp_path)
    started = time.monotonic()
    done = box.lane(
        "run", "ops-ai-box-1", "--", "for i in 1 2 3 4 5; do echo line$i; sleep 0.4; done",
        STUB_HANG="1", STUB_DROP="3 4", BOX_RUN_EXEC="1",
    )  # fmt: skip
    said = done.stdout + done.stderr
    assert done.returncode == 0, said
    assert time.monotonic() - started < 25, said  # the poll that never answered was cut at BOX_RUN_EXEC, not waited out
    (log,) = (tmp_path / ".logs" / "box-runs").glob("ops-ai-box-1-*/run.log")
    assert log.read_text().splitlines() == [f"line{i}" for i in range(1, 6)]  # nothing lost, nothing twice
    assert done.stdout.count("line3") == 1
    assert int((box.state / "polls").read_text()) > 4


def test_a_second_run_is_refused_and_names_the_first(tmp_path: Path) -> None:
    box = Box(tmp_path)
    started = time.monotonic()
    assert box.box("run", "first-run", "600", "sleep 29.5").returncode == 0
    assert time.monotonic() - started < 10  # the start returned at once: the run is detached from the exec
    assert (box.runs / "first-run" / "status").read_text().strip() == "running"
    try:
        second = box.lane("run", "ops-ai-box-1", "--", "echo must-not-run")
        said = second.stdout + second.stderr
        assert second.returncode != 0 and "first-run" in said and "--attach first-run" in said, said
        assert [p.name for p in box.runs.iterdir()] == ["first-run"]
        direct = box.box("run", "second-run", "600", "echo must-not-run")  # the box half refuses on its own
        assert direct.returncode == 3 and "first-run" in direct.stderr
    finally:
        box.box("stop", "first-run")
    assert box.box("run", "after-stop", "600", "echo ok").returncode == 0  # an ended run blocks nothing
    for _ in range(50):
        if (box.runs / "after-stop" / "status").read_text().strip() != "running":
            break
        time.sleep(0.1)
    gone = subprocess.Popen(["true"])
    gone.wait()
    lost = box.runs / "lost-run"  # a restart left `running` behind and took the process with it
    lost.mkdir()
    (lost / "status").write_text("running\n")
    (lost / "pid").write_text(f"{gone.pid}\n")
    assert box.box("run", "next-run", "600", "echo ok").returncode == 0  # a run whose process is gone blocks nothing


def test_a_run_past_its_limit_is_ended_as_failed_with_the_log_tail(tmp_path: Path) -> None:
    box = Box(tmp_path)
    done = box.lane("run", "ops-ai-box-1", "--", "echo first; echo second; sleep 19.7", BOX_RUN_LIMIT="2")
    said = done.stdout + done.stderr
    assert done.returncode == 124, said
    assert "limit of 2s" in said  # why it ended
    assert "second" in said.split("the last lines of its log:", 1)[1]  # and the last lines of its log, said again
    (run,) = box.runs.iterdir()
    assert (run / "status").read_text().strip() == "exit 124"
    for _ in range(30):  # the process is gone, not left running on the box
        if subprocess.run(["pgrep", "-f", "sleep 19.7"], capture_output=True, check=False).returncode == 1:
            break
        time.sleep(0.1)
    else:
        pytest.fail("the run's process is still alive")


def test_attach_follows_a_run_started_earlier_and_returns_its_exit_code(tmp_path: Path) -> None:
    box = Box(tmp_path)
    assert box.box("run", "lost-session", "600", "echo one; sleep 0.8; echo two; exit 7").returncode == 0
    done = box.lane("run", "ops-ai-box-1", "--attach", "lost-session")  # a new session, the old one is gone
    assert done.returncode == 7, done.stdout + done.stderr
    assert (box.out("lost-session") / "run.log").read_text() == "one\ntwo\n"
    assert (box.out("lost-session") / "lost-session" / "status").read_text().strip() == "exit 7"  # the folder came back


def test_five_failed_retries_give_up_leave_the_run_going_and_name_the_way_back(tmp_path: Path) -> None:
    box = Box(tmp_path)
    done = box.lane("run", "ops-ai-box-1", "--", "sleep 19.6", STUB_DROP="all")
    said = done.stdout + done.stderr
    (run,) = box.runs.iterdir()
    try:
        assert done.returncode == 75, said
        assert int((box.state / "polls").read_text()) == 6  # the poll and five retries
        assert f"--attach {run.name}" in done.stderr, said  # the way back, where the polls gave up
        assert (run / "status").read_text().strip() == "running"  # giving up on the polls does not end the run
    finally:
        box.box("stop", run.name)


def _batch(env: qa_batch.FakeEnv) -> dict:
    return qa_batch.run_batch(env, None, True, "t")


def test_a_layer_without_a_script_is_skipped_never_failed(capsys: pytest.CaptureFixture[str]) -> None:
    env = qa_batch.FakeEnv(no_script={("uc-30", "ui")})
    out = _batch(env)
    capsys.readouterr()
    assert "uc-30:ui skipped: no ui script" in qa_batch.table(out)
    assert all("uc-30:ui" not in items for _, items in env.calls) and "uc-30:ui" not in out["items"]
    assert {v.state for v in out["verdicts"]} == {"PASS"}
    names = "\n".join(  # the runner's layout: docs/usecases/<service>/scripts/test-<id>-<layer>.py or .mjs
        [
            "docs/usecases/a/scripts/test-uc-30-api.py",
            "docs/usecases/a/scripts/test-uc-031-ui.mjs",
            "docs/usecases/a/uc-32.md",
            "scripts/test-uc-33-ui.py",
        ]
    )
    assert qa_batch.script_layers(names) == {("uc-30", "api"), ("uc-31", "ui")}


def test_a_missing_script_the_runner_reports_is_not_a_red_on_develop(capsys: pytest.CaptureFixture[str]) -> None:
    # uc-20 is new in pull request 2: on develop the runner finds no script for it, which is no red there.
    env = qa_batch.FakeEnv(red_on={"uc-20:api": {"evidence", "pr-2"}}, skip_on={"uc-20:api": {"develop"}})
    out = _batch(env)
    capsys.readouterr()
    assert {v.pr.number: v.state for v in out["verdicts"]} == {1: "PASS", 2: "FAIL", 3: "PASS"}
    line = "FAIL uc-9:ui: no ui script for uc-9 (expected docs/usecases/x/scripts/test-uc-9-ui.py or .mjs)"
    assert qa_batch.skip_reason(line) == "no ui script" and qa_batch.skip_reason("AssertionError: boom") == ""


def test_a_failing_command_keeps_its_last_output_lines_and_a_log_of_all_of_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_dir = tmp_path / ".logs" / "qa-batch" / "t"
    monkeypatch.setattr(qa_batch, "ROOT", tmp_path)
    monkeypatch.setattr(qa_batch.RUN, "path", run_dir)
    with pytest.raises(SystemExit) as e:
        qa_batch.sh("bash", "-c", "for i in $(seq 1 60); do echo out$i; done; echo err-last >&2; exit 3")
    said = str(e.value)
    assert "out60" in said and "out22" in said and "err-last" in said and "out21" not in said  # the last 40 lines
    (log,) = run_dir.glob("*.log")
    assert str(log.relative_to(tmp_path)) in said  # the message names the file
    assert "out1\n" in log.read_text() and "out60" in log.read_text()  # and the file holds all of it
