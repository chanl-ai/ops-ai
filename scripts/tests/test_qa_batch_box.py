"""The box half of `make qa-batch`, run against a throwaway repository with a real remote. The evidence branch must
never reach the remote (a push would start CI on it and could open a pull request), a pull request that conflicts
must leave the batch, and `down` must leave nothing behind.

The rest follow a run on a stand-in box: a HOME for the box half, a stub `sprite` that runs each exec here, and the real
scripts/sprite-lane.sh polling it. They cover a run that outlives one exec (a single exec held open for hours ended with
"connection closed" and the run half done), the layers the picker may choose, and what a failed command tells."""

from __future__ import annotations

import json
import os
import signal
import stat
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
# dropped connection after the box answered, `all` drops every poll; STUB_HANG names polls that never answer; STUB_SHORT
# names polls whose answer loses its last byte but ends cleanly. STUB_BOX_PATH is the PATH the box side runs with.
STUB = """#!/usr/bin/env bash
case "$1" in
  list) echo ops-ai-box-1; exit 0 ;;
  exec) shift ;;
  *) echo "stub: sprite $*" >&2; exit 2 ;;
esac
while [ "$1" != -- ]; do shift; done
shift
export HOME=$STUB_HOME
[ -z "${STUB_BOX_PATH:-}" ] || export PATH=$STUB_BOX_PATH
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
  for s in ${STUB_SHORT:-}; do
    if [ "$s" = "$n" ]; then
      whole=$(mktemp)
      "$@" >"$whole"
      head -c $(($(wc -c <"$whole") - 1)) "$whole"
      rm -f "$whole"
      exit 0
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
        # A fixed, calm load for the stand-in box: the load check never reads the machine running the tests.
        calm = tmp / "stand-in-loadavg"
        calm.write_text("0.50 0.50 0.50 1/100 1\n")
        stub = tmp / "sprite"
        stub.write_text(STUB)
        stub.chmod(0o755)
        self.env = {
            **{k: v for k, v in os.environ.items() if not k.startswith(("BOX_RUN_", "STUB_"))},
            "SPRITE_BIN": str(stub),
            "STUB_HOME": str(self.home),
            "STUB_STATE": str(self.state),
            "OWNER": "qa-batch-test",  # these runs take the stand-in box's lock and give it back
            "BOX_LOCK_RENEW": "97",  # the lock renewer's wait; shim_sleep lets it through unrecorded
            "BOX_RUN_POLL": "0.3",
            "BOX_RUN_BACKOFF": "0",
            "BOX_STOP_GRACE": "0",
            "BOX_LOADAVG": str(calm),
            "BOX_CORES": "4",
        }

    def lane(self, *args: str, **env: str | None) -> subprocess.CompletedProcess[str]:
        """scripts/sprite-lane.sh as a person runs it, from a folder of its own (its .logs land there). A value of None
        takes the variable out, so the script's own default shows."""
        merged = {**self.env, **env}
        return subprocess.run(
            ["bash", str(LANE), *args],
            cwd=self.tmp,
            env={k: v for k, v in merged.items() if v is not None},
            capture_output=True,
            text=True,
            timeout=90,
            check=False,
        )

    def box(self, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
        """scripts/qa-batch-box.sh as the box runs it."""
        return subprocess.run(
            ["bash", str(BOX), *args],
            env={**self.env, "HOME": str(self.home), **env},
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )

    def wait_ended(self, id_: str) -> None:
        for _ in range(100):
            if (self.runs / id_ / "status").read_text().strip() != "running":
                return
            time.sleep(0.1)
        pytest.fail(f"run {id_} did not end")

    def shim_sleep(self) -> dict[str, str]:
        """Env that puts a `sleep` first on the laptop side's PATH: it records each wait in $STUB_STATE/sleeps and does
        not wait, except for the poll watchdog's 0.2 s tick. The box side keeps the real PATH."""
        shim = self.tmp / "shim"
        shim.mkdir()
        (shim / "sleep").write_text(
            '#!/bin/sh\ncase "$1" in 0.2|97) exec /bin/sleep "$1" ;; esac\necho "$1" >>"$STUB_STATE/sleeps"\n'
        )
        (shim / "sleep").chmod(0o755)
        return {"PATH": f"{shim}:{os.environ['PATH']}", "STUB_BOX_PATH": os.environ["PATH"]}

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


def test_a_run_that_ends_between_the_polls_two_reads_is_not_lost(tmp_path: Path) -> None:
    """The poll asks whether the process is there before it reads the status. Asked after, a run that ends in between
    has the status `running` and no process, which is what a box restart leaves and the batch gives up on."""
    box = Box(tmp_path)
    slow = tmp_path / "slow-cat"  # a `cat` that is slow over the pid file, which is the poll's process check
    slow.mkdir()
    (slow / "cat").write_text('#!/bin/sh\ncase "$1" in */pid) sleep 1.5 ;; esac\nexec /bin/cat "$@"\n')
    (slow / "cat").chmod(0o755)
    assert box.box("run", "ending", "600", "sleep 0.5").returncode == 0
    head = box.box("poll", "ending", "0", PATH=f"{slow}:{os.environ['PATH']}").stdout.splitlines()[0]
    assert head.startswith("state=exit code=0 "), head


def test_a_second_run_is_refused_and_names_the_first(tmp_path: Path) -> None:
    box = Box(tmp_path)
    started = time.monotonic()
    assert box.box("run", "first-run", "600", "sleep 29.5").returncode == 0
    assert time.monotonic() - started < 10  # the start returned at once: the run is detached from the exec
    assert (box.runs / "first-run" / "status").read_text().strip() == "running"
    assert box.box("busy").stdout.strip() == "busy: run first-run is running"  # the batch waits on a live run
    try:
        second = box.lane("run", "ops-ai-box-1", "--", "echo must-not-run")
        said = second.stdout + second.stderr
        assert second.returncode != 0 and "first-run" in said and "--attach first-run" in said, said
        assert [p.name for p in box.runs.iterdir()] == ["first-run"]
        direct = box.box("run", "second-run", "600", "echo must-not-run")  # the box half refuses on its own
        assert direct.returncode == 3 and "first-run" in direct.stderr
    finally:
        box.box("stop", "first-run")
    assert "first-run" not in box.box("busy").stdout  # an ended run is not waited on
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
    box.wait_ended("lost-session")  # its whole log is waiting, three bytes at a time, when the first poll asks
    done = box.lane("run", "ops-ai-box-1", "--attach", "lost-session", BOX_RUN_CHUNK="3", STUB_SHORT="1")
    assert done.returncode == 7, done.stdout + done.stderr  # a new session, the old one is gone
    assert (box.out("lost-session") / "run.log").read_text() == "one\ntwo\n"  # whole and in order before the verdict
    assert int((box.state / "polls").read_text()) == 4  # the answer cut short is no answer; then 3, 3 and 2 bytes
    assert (box.out("lost-session") / "lost-session" / "status").read_text().strip() == "exit 7"  # the folder came back


def test_a_run_is_judged_by_its_own_process_and_an_unsafe_id_is_refused(tmp_path: Path) -> None:
    box = Box(tmp_path)
    other = subprocess.Popen(["sleep", "29.3"])  # a restart left `running` behind; this process now holds that pid
    try:
        stale = box.runs / "stale"
        stale.mkdir(parents=True)
        files = {
            "status": "running",
            "pid": str(other.pid),
            "started": str(int(time.time())),
            "limit": "600",
            "log": "",
        }
        for name, text in files.items():
            (stale / name).write_text(text + "\n")
        assert box.box("running").stdout.strip() == ""  # a live pid is not a live run
        assert "stale" not in box.box("busy").stdout
        assert box.box("poll", "stale", "0").stdout.startswith("state=lost")
        box.box("stop", "stale")
        assert (stale / "status").read_text().strip() == "exit 124"  # ended on the books ...
        assert other.poll() is None  # ... and a process that is not the run's was left alone
    finally:
        other.kill()
        other.wait()
    assert box.box("run", "live", "600", "sleep 29.4").returncode == 0
    try:
        assert box.box("running").stdout.strip() == "live"  # a run's own process still counts
        prefix = box.runs / "liv"  # a folder named like the start of the live run's, holding its pid
        prefix.mkdir()
        (prefix / "status").write_text("running\n")
        (prefix / "pid").write_text((box.runs / "live" / "pid").read_text())
        assert box.box("running").stdout.strip() == "live"  # the process names one folder, and only that run is it
    finally:
        box.box("stop", "live")
    for verb, args in {"run": ("600", "true"), "poll": ("0",), "stop": ()}.items():
        for bad in ("../x", "a b", "-x", ".x", "x/y", "x;y"):
            got = box.box(verb, bad, *args)
            assert got.returncode == 2 and "an id is" in got.stderr, f"{verb} {bad!r}: {got.returncode} {got.stderr}"
    assert box.box("poll", "fine.id_1-a", "0").stdout.startswith("state=missing")  # a safe id is only absent


def test_attach_fetches_that_runs_own_results_and_a_run_has_twelve_hours(tmp_path: Path) -> None:
    box = Box(tmp_path)
    write = 'mkdir -p "$HOME/uc/.logs/usecases" && echo %s >"$HOME/uc/.logs/usecases/who"'
    for name in ("first", "second"):  # the box-wide folder ends up holding the second run's results
        assert box.box("run", name, "600", write % name, BOX_RUN_KEEP="uc/.logs/usecases").returncode == 0
        box.wait_ended(name)
    done = box.lane("usecases", "ops-ai-box-1", "--attach", "first")
    assert done.returncode == 0, done.stdout + done.stderr
    fetched = tmp_path / ".logs" / "usecases" / "box-ops-ai-box-1-first"
    assert (fetched / ".logs" / "usecases" / "who").read_text() == "first\n"  # its own, not the newest run's
    assert not (fetched / "first" / "kept").exists()  # moved there, not fetched and copied twice
    polls = (box.state / "polls").read_text()
    for verb in ("usecases", "run"):
        bad = box.lane(verb, "ops-ai-box-1", "--attach", "a b")  # said at once, not retried as a dropped poll
        assert bad.returncode == 1 and "an id is" in bad.stderr, f"{verb}: {bad.stderr}"
        assert (box.state / "polls").read_text() == polls, f"{verb} asked the box"
    assert box.lane("run", "ops-ai-box-1", "--", "true").returncode == 0
    (run,) = [d for d in box.runs.iterdir() if d.name not in ("first", "second")]
    assert (run / "limit").read_text().strip() == "43200"  # no limit named: twelve hours


def test_five_failed_retries_give_up_leave_the_run_going_and_name_the_way_back(tmp_path: Path) -> None:
    box = Box(tmp_path)
    done = box.lane(
        "run", "ops-ai-box-1", "--", "sleep 19.6", STUB_DROP="all", BOX_RUN_BACKOFF=None, **box.shim_sleep()
    )
    said = done.stdout + done.stderr
    (run,) = box.runs.iterdir()
    try:
        assert done.returncode == 75, said
        assert int((box.state / "polls").read_text()) == 6  # the poll and five retries
        assert (box.state / "sleeps").read_text().split() == ["2", "4", "8", "16", "32"]  # the default wait, doubled
        assert f"--attach {run.name}" in done.stderr, said  # the way back, where the polls gave up
        assert (run / "status").read_text().strip() == "running"  # giving up on the polls does not end the run
    finally:
        box.box("stop", run.name)


def test_a_run_is_polled_every_five_seconds_unless_told_otherwise(tmp_path: Path) -> None:
    """A box with no command attached freezes about 15 s after the last one ends (a detached counter stood still for
    218 s), so a run moves only while a poll is attached, and every wait inside it (health checks, request timeouts, the
    per-use-case limit) counts frozen time. The poll that follows a run therefore comes more often than that."""
    box = Box(tmp_path)
    done = box.lane("run", "ops-ai-box-1", "--", "sleep 2", BOX_RUN_POLL=None, **box.shim_sleep())
    assert done.returncode == 0, done.stdout + done.stderr
    sleeps = box.state / "sleeps"
    waits = sleeps.read_text().split() if sleeps.exists() else []
    assert waits and set(waits) == {"5"}, waits  # a wait was made, and every one was the default poll


def test_stop_uc_ends_what_is_left_under_uc_and_nothing_beside_it(tmp_path: Path) -> None:
    """A use case cut at its limit loses only its make: its node runner, uv and service processes keep a working folder
    under ~/uc and slow the next run. They end, with a KILL after the wait for one that ignores the TERM. The box's own
    stack (~/ops-ai) and a folder that only starts like ~/uc are left alone."""
    box = Box(tmp_path)
    term_proof = ["bash", "-c", "trap '' TERM; exec sleep 60"]  # an ignored signal stays ignored over exec
    ends = {"uc/services/x": ["sleep", "60"], "uc": term_proof}
    stays = {"ops-ai/services/y": ["sleep", "60"], "ucx": ["sleep", "60"]}
    procs: dict[str, subprocess.Popen[bytes]] = {}
    try:
        for folder, argv in {**ends, **stays}.items():
            (box.home / folder).mkdir(parents=True, exist_ok=True)
            procs[folder] = subprocess.Popen(argv, cwd=box.home / folder)
        time.sleep(0.5)  # the term-proof one has set its trap and become `sleep`
        done = box.box("stop-uc", BOX_STOP_UC_WAIT="1")
        said = done.stdout + done.stderr
        assert done.returncode == 0 and done.stdout.strip() == "leftovers under ~/uc stopped: 2", said
        assert procs["uc/services/x"].wait(timeout=5) == -signal.SIGTERM, said
        assert procs["uc"].wait(timeout=5) == -signal.SIGKILL, said
        assert [procs[folder].poll() for folder in stays] == [None, None], said
    finally:
        for proc in procs.values():
            proc.kill()
            proc.wait()


def test_stop_uc_refuses_while_a_run_is_going_and_works_once_it_has_ended(tmp_path: Path) -> None:
    """stop-uc ends every process working under ~/uc, which includes a live run's own use cases. It is a way out only
    when no run is going; the qa batch's lock is no reason to refuse, because a batch's own `usecases` calls it."""
    box = Box(tmp_path)
    (box.home / "uc").mkdir()
    (box.home / "qa-batch.lock").write_text("nightly-1\n")
    worker = subprocess.Popen(["sleep", "60"], cwd=box.home / "uc")
    try:
        assert box.box("run", "live-run", "600", "sleep 29.5").returncode == 0
        refused = box.box("stop-uc", BOX_STOP_UC_WAIT="1")
        assert refused.returncode == 3 and "live-run" in refused.stderr, refused.stdout + refused.stderr
        assert worker.poll() is None, "the live run's process was ended"
        box.box("stop", "live-run")
        done = box.box("stop-uc", BOX_STOP_UC_WAIT="1")
        assert done.returncode == 0, done.stdout + done.stderr  # the batch lock does not refuse it
        assert worker.wait(timeout=5) == -signal.SIGTERM
    finally:
        box.box("stop", "live-run")
        worker.kill()
        worker.wait()


def _batch(env: qa_batch.FakeEnv) -> dict:
    return qa_batch.run_batch(env, None, False, "t")


ROWS = ["uc-10:api", "uc-20:api", "uc-30:ui"]
EVIDENCE = {row: {"evidence"} for row in ROWS}
NOBODY_HAS = {("uc-10", "api"), ("uc-20", "api"), ("uc-30", "ui")}
API3 = ["uc-10:api", "uc-20:api", "uc-new-1:api"]


def test_a_pass_counts_what_ran_and_a_script_the_head_lost_is_the_heads_failure(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "quarantine.json").write_text('{"entries": []}')  # the repo's own list is not this test's
    monkeypatch.setattr(qa_batch, "ROOT", tmp_path)
    pass3, fail2 = {1: "PASS", 2: "PASS", 3: "PASS"}, {1: "PASS", 2: "FAIL", 3: "PASS"}
    cases = [
        # why; the stand-in box; each pull request's state; the end of each comment posted; what the table says;
        # what the box must never have been asked
        (
            "every row skipped and nobody has the scripts: nothing ran, no PASS",
            qa_batch.FakeEnv(skip_on=EVIDENCE, develop_lacks=NOBODY_HAS),
            dict.fromkeys((1, 2, 3), "UNCLEAR"),
            {},
            ["uc-10:api skipped: no api script", "no use case ran"],
            [],
        ),
        (
            "a head that loses a script develop has fails, and the others pass",
            qa_batch.FakeEnv(skip_on={"uc-20:api": {"evidence", "pr-2"}}),
            fail2,
            {1: "ran 3 of 3 use cases)", 3: "ran 3 of 3 use cases)"},
            ["uc-20:api"],
            [],
        ),
        (
            "a use case a merged head adds is that head's red; no other head and not develop is asked for it",
            qa_batch.FakeEnv(api=API3, red_on={"uc-new-1:api": {"evidence", "pr-2"}}, new_in={("uc-new-1", "api"): 2}),
            fail2,
            {1: "ran 4 of 4 use cases)", 3: "ran 4 of 4 use cases)"},
            ["uc-new-1:api"],
            [("pr-1", ("uc-new-1:api",)), ("pr-3", ("uc-new-1:api",)), ("develop", ("uc-new-1:api",))],
        ),
        (
            "a use case only a conflicting head adds is not asked of the batch, and run alone its red is that head's",
            qa_batch.FakeEnv(
                conflicts=(3,), api=API3, red_on={"uc-new-1:api": {"pr-3"}}, new_in={("uc-new-1", "api"): 3}
            ),
            {1: "PASS", 2: "PASS", 3: "FAIL"},
            {1: "ran 2 of 3 use cases)", 2: "ran 2 of 3 use cases)"},
            ["uc-new-1:api skipped: no api script"],
            [("evidence", ("uc-10:api", "uc-20:api", "uc-new-1:api")), ("develop", ("uc-new-1:api",))],
        ),
        (
            "a use case another head adds is not asked of a head run alone",
            qa_batch.FakeEnv(conflicts=(3,), api=API3, new_in={("uc-new-1", "api"): 2}),
            pass3,
            {1: "ran 3 of 3 use cases)", 2: "ran 3 of 3 use cases)", 3: "ran 3 of 4 use cases)"},
            ["uc-new-1:api skipped: no api script"],
            [("pr-3", ("uc-10:api", "uc-20:api", "uc-30:ui", "uc-new-1:api"))],
        ),
        (
            "a layer nobody has is a skip, filtered or reported, and the comment says what ran",
            qa_batch.FakeEnv(
                no_script={("uc-30", "ui")}, skip_on={"uc-10:api": {"evidence"}}, develop_lacks={("uc-10", "api")}
            ),
            pass3,
            dict.fromkeys((1, 2, 3), "ran 1 of 3 use cases)"),
            ["uc-30:ui skipped: no ui script", "uc-10:api skipped: no api script"],
            [],
        ),
        (
            "a run alone where the runner skipped every row: nothing ran, no PASS for it",
            qa_batch.FakeEnv(conflicts=(3,), skip_on={row: {"pr-3"} for row in ROWS}, develop_lacks=NOBODY_HAS),
            {1: "PASS", 2: "PASS", 3: "UNCLEAR"},
            {1: "ran 2 of 2 use cases)", 2: "ran 2 of 2 use cases)"},
            ["uc-30:ui skipped: no ui script", "no use case ran"],
            [],
        ),
        (
            "a pull request run alone counts its own rows, not the batch's",
            qa_batch.FakeEnv(conflicts=(3,), no_script={("uc-30", "ui")}),
            pass3,
            {1: "ran 2 of 2 use cases)", 2: "ran 2 of 2 use cases)", 3: "ran 2 of 3 use cases)"},
            ["uc-30:ui skipped: no ui script"],
            [],
        ),
    ]
    for why, env, states, ends, table_has, never in cases:
        out = _batch(env)
        capsys.readouterr()
        assert {v.pr.number: v.state for v in out["verdicts"]} == states, why
        assert {n for n, _ in env.posted} == set(ends), why
        for n, body in env.posted:
            assert body.startswith(f"qa #{n} PASS @") and body.endswith(ends[n]), f"{why}: {body}"
        for fragment in table_has:
            assert fragment in qa_batch.table(out), f"{why}: {fragment}"
        for ask in never:
            assert ask not in env.calls, f"{why}: the box was asked {ask}"


REGISTRY = (
    "| Id | Service | Title | Layers | Status |\n|---|---|---|---|---|\n"
    "| uc-001 | svc-a | t | api, ui | passing |\n| uc-002 | svc-a | t | api | passing |\n"
)
SCRIPT_PATH = "docs/usecases/{}/scripts/test-uc-{}-{}.{}"


def test_the_filter_and_the_skip_rule_follow_the_runners_lookup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The runner (packages/usecase-runner/src/resolve.ts) looks in the row's own service folder, on disk; the batch asks
    # git trees, so the rule is written again here, and this pins the two together.
    source = (SCRIPTS.parent / "packages/usecase-runner/src/resolve.ts").read_text()
    for part in (
        "export const USECASE_DIR = 'docs/usecases'",
        "join(USECASE_DIR, uc.service, 'scripts', `test-${uc.id}-${layer}`)",
        "`${base}.py`",
        "`${base}.mjs`",
    ):
        assert part in source, part
    trees = {
        "origin/develop": [
            SCRIPT_PATH.format("svc-a", "001", "api", "py"),
            SCRIPT_PATH.format("svc-a", "002", "api", "mjs"),
            SCRIPT_PATH.format("svc-b", "001", "ui", "py"),  # another service's folder: the runner never looks there
        ],
        "refs/qa-batch/pr-5": [
            SCRIPT_PATH.format("svc-a", "001", "api", "py"),
            SCRIPT_PATH.format("svc-c", "003", "api", "py"),
        ],
    }
    registries = {
        "origin/develop": REGISTRY,
        "refs/qa-batch/pr-5": REGISTRY + "| uc-003 | svc-c | t | api | passing |\n",
    }

    def fake_sh(*cmd: str, **_: object) -> str:
        if cmd[:2] == ("git", "show"):
            return registries[cmd[2].split(":")[0]]
        if cmd[:2] == ("git", "ls-tree"):
            return "\n".join(trees[cmd[4]]) + "\n"
        return ""

    monkeypatch.setattr(qa_batch, "sh", fake_sh)
    monkeypatch.setattr(qa_batch.ci_usecases, "git_changed", lambda base, head: [])
    env = qa_batch.BoxEnv("b")
    env._load([qa_batch.PR(5, "a" * 40)])
    for uc, layer, answers, why in (
        # develop alone, with head 5, whether develop itself has it
        ("uc-001", "api", (True, True, True), "in its service folder, as .py"),
        ("uc-001", "ui", (False, False, False), "only in another service's folder"),
        ("uc-002", "api", (True, True, True), "as .mjs; the head deleted it, and develop still has it"),
        ("uc-003", "api", (False, True, False), "new in head 5: develop has neither the row nor the script"),
        ("uc-009", "api", (False, False, False), "no such row"),
    ):
        got = (env.has_script(uc, layer, []), env.has_script(uc, layer, [5]), env.on_develop(uc, layer))
        assert got == answers, f"{uc}:{layer} {why}: {got}"

    # What the runner's own log line says wins over an earlier failure line, and only that line makes a row a skip.
    logs = tmp_path / "x" / ".logs" / "usecases"
    (logs / "batch").mkdir(parents=True)
    rows = [{"id": "uc-1:ui", "code": 1}, {"id": "uc-2:api", "code": 1}, {"id": "uc-3:api", "code": 0}]
    (logs / "qa-batch.json").write_text(json.dumps({"results": rows}))
    gone = "no ui script for uc-1 (expected docs/usecases/a/scripts/test-uc-1-ui.py or .mjs)"
    (logs / "batch" / "uc-1-ui.log").write_text(f"FAIL boom\n{gone}\n")
    (logs / "batch" / "uc-2-api.log").write_text("Traceback (most recent call last)\nAssertionError: real\n")
    monkeypatch.setattr(qa_batch, "ROOT", tmp_path)
    monkeypatch.setattr(qa_batch, "sh", lambda *a, **k: "logs: x\n")
    got = {r.id: r for r in qa_batch.BoxEnv("b").run("t", "evidence", ["uc-1:ui", "uc-2:api", "uc-3:api"])}
    assert got["uc-1:ui"].skipped == "no ui script" and got["uc-1:ui"].first_fail == gone
    assert got["uc-2:api"].skipped == "" and got["uc-2:api"].first_fail.startswith("Traceback")
    assert got["uc-3:api"].code == 0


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
    assert stat.S_IMODE(log.stat().st_mode) == 0o600  # raw output: its owner only


def test_busy_counts_an_interpreter_running_a_use_case_script_and_not_a_viewer_of_it(tmp_path: Path) -> None:
    """A `tail -f` or an editor open on usecase.mjs matched the process search and kept a restart refused with no run
    to stop. pgrep is a stand-in that applies the pattern it is given to these two processes only."""
    box = Box(tmp_path)
    fake = tmp_path / "fake"
    fake.mkdir()
    search = 'for p in $(cat "$UC_PIDS"); do ps -ww -o args= -p "$p" | grep -Eq -- "$2" && exit 0; done\nexit 1\n'
    (fake / "pgrep").write_text(f"#!/bin/sh\n{search}")
    (fake / "node").write_text("#!/bin/sh\nsleep 60\n")
    for exe in fake.iterdir():
        exe.chmod(0o755)
    pids = tmp_path / "pids"
    env = {"PATH": f"{fake}{os.pathsep}{os.environ['PATH']}", "UC_PIDS": str(pids)}
    viewer = subprocess.Popen(["bash", "-c", "sleep 60; true", "tail", "-f", "scripts/usecase.mjs"])
    runner = None
    try:
        pids.write_text(f"{viewer.pid}\n")
        assert box.box("busy", **env).stdout.strip() == "free"
        runner = subprocess.Popen([str(fake / "node"), "scripts/usecase.mjs"])
        pids.write_text(f"{viewer.pid}\n{runner.pid}\n")
        assert box.box("busy", **env).stdout.strip() == "busy: use cases are running"
    finally:
        for proc in (viewer, runner):
            if proc:
                proc.kill()
                proc.wait()


def test_of_many_batches_started_at_once_one_gets_the_box(tmp_path: Path) -> None:
    """Two that looked together both saw no lock, and the later one wrote its name over the other's."""
    # The stand-in git writes down who got as far as the fetch and ends the batch there; its lock stays.
    (tmp_path / "git").write_text('#!/bin/sh\necho past >>"$PAST"\nexit 1\n')
    (tmp_path / "git").chmod(0o755)
    lock, past, start = tmp_path / "lock", tmp_path / "past", tmp_path / "start"
    env = {**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}", "PAST": str(past)}
    env |= {"QA_REPO": str(tmp_path), "QA_LOCK": str(lock)}
    many = 'until [ -e "$0" ]; do :; done; . "$1" up "$2"'
    for _ in range(20):
        for left in (lock, past, start):
            left.unlink(missing_ok=True)
        batches = [
            subprocess.Popen(["bash", "-c", many, str(start), str(BOX), f"t{n}"], env=env, stderr=subprocess.PIPE)
            for n in range(6)
        ]
        time.sleep(0.05)
        start.touch()
        said = [b.communicate(timeout=30)[1].decode() for b in batches]
        assert past.read_text() == "past\n", said
        assert sorted(b.returncode for b in batches) == [1, 3, 3, 3, 3, 3], said
        assert sum("holds the box" in s for s in said) == 5, said
    # A lock that is made and cannot be written, as on a full disk, goes again; another batch's stays.
    full = ["bash", "-c", 'ulimit -f 0; . "$0" up t9', str(BOX)]
    for held, code, says in ((None, 1, "could not write"), ("t1\n", 3, "t1 holds the box")):
        lock.unlink(missing_ok=True)
        if held:
            lock.write_text(held)
        done = subprocess.run(full, env=env, capture_output=True, text=True, check=False)
        assert done.returncode == code and says in done.stderr, done.stderr
        assert (lock.read_text() if lock.exists() else None) == held
