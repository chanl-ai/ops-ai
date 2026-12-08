"""scripts/sprite-lane.sh creates one sprite and does not attach the local checkout."""

from __future__ import annotations

import os
import subprocess
import tarfile
import time
from dataclasses import dataclass
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "sprite-lane.sh"


@pytest.fixture(autouse=True)
def _polls_retry_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """The stubs below answer no poll of a run, so it is followed through retries; they do not wait between them."""
    monkeypatch.setenv("BOX_RUN_BACKOFF", "0")


def fake_sprite(bin_dir: Path, log: Path) -> None:
    exe = bin_dir / "sprite"
    exe.write_text(f'#!/bin/sh\nprintf "%s\\n" "$*" >> "{log}"\nexit 0\n')
    exe.chmod(0o755)


def fake_box_sprite(bin_dir: Path, log: Path, existing: str, status: str) -> None:
    """A sprite CLI that lists `existing` (a name, or none), reports `status` for it and logs every other call."""
    exe = bin_dir / "sprite"
    exe.write_text(
        "#!/bin/sh\n"
        'case "$1" in\n'
        f'  list) printf "%s   \\n" "{existing}" ;;\n'
        '  api) printf \'Calling API\\n{"url":"https://b-x.sprites.app/","status":"' + status + "\"}' ;;\n"
        f'  *) printf "%s\\n" "$*" >> "{log}" ;;\n'
        "esac\n"
    )
    exe.chmod(0o755)


@dataclass
class Run:
    returncode: int
    stdout: str
    stderr: str
    log: str


def run(tmp_path: Path, *args: str, box: tuple[str, str] | None = None, **extra: str) -> Run:
    log = tmp_path / "log"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(parents=True)
    if box is None:
        fake_sprite(bin_dir, log)
    else:
        fake_box_sprite(bin_dir, log, *box)
    env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
        "SPRITE_ORG": "chanl",
        "BOX_SLEEP_WAIT": "1",
        "BOX_SLEEP_POLL": "1",
        "OWNER": "builder-a",
        **extra,
    }
    result = subprocess.run(
        ["bash", str(SCRIPT), *args],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    return Run(result.returncode, result.stdout, result.stderr, log.read_text() if log.exists() else "")


def test_add_creates_one_sprite_and_does_not_attach(tmp_path: Path) -> None:
    result = run(tmp_path, "add", "demo")
    assert result.returncode == 0, result.stderr
    assert result.log == "create --skip-console -o chanl ops-ai-lane-demo\n"
    assert " use" not in result.log


def test_exec_does_not_forward_ports(tmp_path: Path) -> None:
    result = run(tmp_path, "exec", "demo", "--", "git", "status")
    assert result.returncode == 0, result.stderr
    assert result.log == "exec -o chanl -s ops-ai-lane-demo --no-port-forward -- git status\n"


def test_bad_name_is_refused(tmp_path: Path) -> None:
    result = run(tmp_path, "add", "Demo")
    assert result.returncode == 1
    assert result.log == ""


def test_up_wakes_an_existing_box_and_does_not_create_another(tmp_path: Path) -> None:
    result = run(tmp_path, "up", "ops-ai-box-1", "main", box=("ops-ai-box-1", "cold"))
    assert result.returncode == 0, result.stderr
    assert "create" not in result.log
    assert "config update -o chanl -s ops-ai-box-1 --url-auth public" in result.log
    assert "BRANCH=main OPS_PUBLIC_ORIGIN=https://b-x.sprites.app" in result.log


def test_up_creates_a_missing_box(tmp_path: Path) -> None:
    result = run(tmp_path, "up", "ops-ai-box-1", box=("", "cold"))
    assert result.returncode == 0, result.stderr
    assert result.log.startswith("create --skip-console -o chanl ops-ai-box-1\n")


def test_sleep_fails_when_the_box_does_not_go_cold(tmp_path: Path) -> None:
    result = run(tmp_path, "sleep", "ops-ai-box-1", box=("ops-ai-box-1", "warm"))
    assert result.returncode == 1
    assert "still warm" in result.stderr


def test_sleep_leaves_the_stack_running_and_stop_does_not(tmp_path: Path) -> None:
    slept = run(tmp_path / "a", "sleep", "ops-ai-box-1", box=("ops-ai-box-1", "cold"))
    assert slept.returncode == 0, slept.stderr
    assert "ops-ai-box-1: cold" in slept.stdout
    assert "make -s down" not in slept.log
    stopped = run(tmp_path / "b", "stop", "ops-ai-box-1", box=("ops-ai-box-1", "cold"))
    assert stopped.returncode == 0, stopped.stderr
    assert "make -s down" in stopped.log


def test_usecases_puts_the_stand_in_address_back_before_the_run(tmp_path: Path) -> None:
    """A wake or restore drops the address on lo, so a use-case run on a woken box could not reach the fake bank."""
    result = run(tmp_path, "usecases", "ops-ai-b-x", "develop", "uc-568", "api", box=("ops-ai-b-x", "warm"))
    calls = result.log.splitlines()
    standin = [i for i, c in enumerate(calls) if "BOX_STEP=standin-address" in c]
    run_at = [i for i, c in enumerate(calls) if "usecase-test" in c]
    assert standin and run_at and standin[0] < run_at[0], calls


def test_usecases_passes_the_approved_real_calls_to_the_run_on_the_box(tmp_path: Path) -> None:
    """The runner drops the model keys unless APPROVED_REAL_CALLS reaches it, so a box run stayed on the scripted model.
    Unset stays unset: a page reads any value, even 0, as a real run."""
    for approved in ("3", ""):
        args = ("usecases", "ops-ai-b-x", "develop", "uc-988", "sdk")
        result = run(tmp_path / (approved or "unset"), *args, box=("ops-ai-b-x", "warm"), APPROVED_REAL_CALLS=approved)
        run_line = [c for c in result.log.splitlines() if "env UC=uc-988" in c]
        assert run_line, result.log
        forwarded = [w for w in run_line[0].split() if w.startswith("APPROVED_REAL_CALLS=")]
        assert forwarded == ([f"APPROVED_REAL_CALLS={approved}"] if approved else []), run_line


def box_usecases_in_a_fake_home(tmp_path: Path, token: str | None, approved: str = "") -> list[str]:
    """Runs `usecases` with a sprite whose use-case exec really runs, in a fake box home, against a fake make. A box
    with a token also has the secrets runner `make box-secrets-token` writes. Every other exec is only logged."""
    home, bin_dir, log = tmp_path / "home", tmp_path / "bin", tmp_path / "log"
    (home / "uc").mkdir(parents=True, exist_ok=True)
    (home / "box").mkdir()
    if token is not None:
        (home / "box" / "secrets-token").write_text(token + "\n")
        runner = home / "box" / "secrets-run"
        runner.write_text(f'#!/usr/bin/env bash\necho "secrets-run $(cat ~/box/secrets-token)" >>"{log}"\nexec "$@"\n')
        runner.chmod(0o755)
    bin_dir.mkdir()
    tools = {
        "sprite": 'case "$1" in\n'
        '  list) echo "ops-ai-b-x" ;;\n'
        '  api) printf \'Calling API\\n{"url":"https://b-x.sprites.app/","status":"warm"}\' ;;\n'
        '  exec) while [ "$1" != "--" ]; do shift; done; shift\n'
        f'    case "$*" in *usecase-test*) HOME="{home}" "$@" ;; *) echo "exec $*" >>"{log}" ;; esac ;;\n'
        "esac",
        "make": f'echo "make $*" >>"{log}"',
    }
    for name, body in tools.items():
        (bin_dir / name).write_text(f"#!/usr/bin/env bash\n{body}\n")
        (bin_dir / name).chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "SPRITE_ORG": "chanl", "OWNER": "a"}
    env["APPROVED_REAL_CALLS"] = approved
    subprocess.run(
        ["bash", str(SCRIPT), "usecases", "ops-ai-b-x", "develop", "uc-988", "sdk"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    return [c for c in log.read_text().splitlines() if c.startswith(("secrets-run ", "make "))]


def test_usecases_reads_the_box_secrets_only_for_an_approved_run_on_a_box_with_a_token(tmp_path: Path) -> None:
    """The secrets runner puts the whole config in the run's env, so only an approved real-call run goes through it;
    a box without a token, or a run without APPROVED_REAL_CALLS, runs as before."""
    plain = ["make usecase-test UC=uc-988 LAYER=sdk"]
    assert box_usecases_in_a_fake_home(tmp_path / "approved", "tok-box-1", approved="3") == [
        "secrets-run tok-box-1",
        *plain,
    ]
    assert box_usecases_in_a_fake_home(tmp_path / "scripted", "tok-box-1") == plain
    assert box_usecases_in_a_fake_home(tmp_path / "no-token", None, approved="3") == plain


def test_the_base_key_moves_when_the_apt_list_changes(tmp_path: Path) -> None:
    """The base hash read only `apt-get install` lines, so a package added to the dpkg list left an old base current."""
    setup = (ROOT / "scripts" / "box-setup.sh").read_text()
    line = next(x for x in setup.splitlines() if x.startswith("for p in ") and "dpkg" in x)
    fewer = tmp_path / "fewer.sh"
    fewer.write_text(setup.replace(line, line.replace(" tesseract-ocr-eng", "")))
    whole = tmp_path / "whole.sh"
    whole.write_text(setup)
    keys = [
        subprocess.run(["bash", str(SCRIPT), "setup-key", str(f)], capture_output=True, text=True, check=True).stdout
        for f in (whole, fewer)
    ]
    assert keys[0].strip() and keys[0] != keys[1], keys


def test_box_runs_stop_when_another_owner_holds_the_box(tmp_path: Path) -> None:
    """The lock is taken inside the box before anything moves its checkout; a refused take stops the run there."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "log"
    exe = bin_dir / "sprite"
    exe.write_text(
        "#!/bin/sh\n"
        'case "$1" in\n'
        '  list) printf "ops-ai-box-1   \\n" ;;\n'
        '  exec) case "$*" in *VERB=take*) echo "box held by builder-a for 3 min" >&2; exit 1 ;; esac;'
        f' printf "%s\\n" "$*" >> "{log}" ;;\n'
        f'  *) printf "%s\\n" "$*" >> "{log}" ;;\n'
        "esac\n"
    )
    exe.chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "SPRITE_ORG": "chanl", "OWNER": "qa-b"}
    for args in (["usecases", "ops-ai-box-1", "develop"], ["branch", "ops-ai-box-1", "develop"]):
        out = subprocess.run(
            ["bash", str(SCRIPT), *args], cwd=ROOT, env=env, capture_output=True, text=True, check=False
        )
        assert out.returncode != 0 and "held by builder-a" in out.stderr, (args, out.stderr)
        assert "checkout" not in (log.read_text() if log.exists() else ""), args
        assert "restore" not in (log.read_text() if log.exists() else ""), args


def flaky_exec_sprite(tmp_path: Path, failures: int, message: str) -> tuple[dict[str, str], Path]:
    """A sprite CLI that knows ops-ai-box-1 and fails its first `failures` exec calls with `message` on stderr."""
    bin_dir, log, count = tmp_path / "bin", tmp_path / "log", tmp_path / "execs"
    bin_dir.mkdir(parents=True)
    (bin_dir / "sprite").write_text(
        "#!/bin/sh\n"
        f'printf "%s\\n" "$*" >> "{log}"\n'
        'case "$1" in\n'
        '  list) printf "ops-ai-box-1   \\n" ;;\n'
        '  api) printf \'{"url":"https://b-x.sprites.app/","status":"cold"}\' ;;\n'
        f'  exec) echo x >> "{count}"; n=$(wc -l < "{count}")\n'
        f'    if [ "$n" -le {failures} ]; then echo "{message}" >&2; exit 1; fi ;;\n'
        "esac\n"
    )
    (bin_dir / "sprite").chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "SPRITE_ORG": "chanl",
        "OWNER": "builder-a",
    }
    return env, log


def test_up_retries_an_exec_that_could_not_connect_and_never_one_that_started(tmp_path: Path) -> None:
    """A short drop ended `make box-up`; only a call that failed before it started may rerun."""
    connect = "Error: failed to start sprite command: failed to connect: read tcp 10.0.0.1:1->1.2.3.4:443: i/o timeout"
    env, log = flaky_exec_sprite(tmp_path / "drop", 2, connect)
    out = subprocess.run(
        ["bash", str(SCRIPT), "up", "ops-ai-box-1"],
        cwd=ROOT,
        env={**env, "BOX_RUN_BACKOFF": "0"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert out.returncode == 0, out.stderr
    assert "retrying" in out.stderr
    assert log.read_text().count("exec ") >= 3

    env, log = flaky_exec_sprite(tmp_path / "boom", 99, "curl: failed to connect to 10.0.0.1 port 80")
    out = subprocess.run(
        ["bash", str(SCRIPT), "up", "ops-ai-box-1"],
        cwd=ROOT,
        env={**env, "BOX_RUN_BACKOFF": "0"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert out.returncode != 0
    assert log.read_text().count("exec ") == 1

    env, log = flaky_exec_sprite(tmp_path / "down", 99, connect)
    out = subprocess.run(
        ["bash", str(SCRIPT), "up", "ops-ai-box-1"],
        cwd=ROOT,
        env={**env, "BOX_RUN_BACKOFF": "0", "BOX_RUN_TRIES": "3"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert out.returncode != 0
    assert log.read_text().count("exec ") == 4
    assert "gave up on ops-ai-box-1 after 3 tries" in out.stderr
    assert "i/o timeout" in out.stderr


def box_run(tmp_path: Path, *args: str, owner: str | None = "builder-a", **extra: str) -> tuple[int, str, str]:
    """sprite-lane against a sprite CLI that knows ops-ai-box-1 (cold), logs each call, answers a lock take, and
    sleeps SLOW seconds on the use-case run."""
    bin_dir, log = tmp_path / "bin", tmp_path / "log"
    bin_dir.mkdir(exist_ok=True)
    (bin_dir / "sprite").write_text(
        "#!/bin/sh\n"
        f'printf "%s\\n" "$*" >> "{log}"\n'
        'case "$1" in\n'
        '  list) printf "ops-ai-box-1   \\n" ;;\n'
        '  checkpoint) [ "$2" = list ] && [ -n "$BASE_LISTED" ] && printf "v1  box-base old\\n" ;;\n'
        '  api) printf \'{"url":"https://b-x.sprites.app/","status":"cold"}\' ;;\n'
        '  exec) case "$*" in *VERB=take*) echo "box locked by x" ;; *usecase-test*) sleep "${SLOW:-0}" ;; esac ;;\n'
        "esac\n"
    )
    (bin_dir / "sprite").chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "SPRITE_ORG": "chanl", **extra}
    env.pop("OWNER", None)
    if owner:
        env["OWNER"] = owner
    env.update({"BOX_SLEEP_WAIT": "1", "BOX_SLEEP_POLL": "1"})
    out = subprocess.run(["bash", str(SCRIPT), *args], cwd=ROOT, env=env, capture_output=True, text=True, check=False)
    return out.returncode, out.stdout + out.stderr, log.read_text() if log.exists() else ""


def test_the_base_checkpoint_holds_no_lock_and_a_restore_puts_the_holders_back(tmp_path: Path) -> None:
    """The base was saved with its builder's lock inside, so box-branch's restore brought that lock back."""
    _, _, log = box_run(tmp_path, "base", "ops-ai-box-1")
    calls = log.splitlines()
    saved = next(i for i, c in enumerate(calls) if c.startswith("checkpoint create"))
    assert any("VERB=release" in c for c in calls[:saved]), calls
    (tmp_path / "log").unlink()
    _, _, log = box_run(tmp_path, "branch", "ops-ai-box-1", "develop", BASE_LISTED="1")
    calls = log.splitlines()
    restored = next((i for i, c in enumerate(calls) if c.startswith("restore")), None)
    assert restored is not None and any("VERB=put" in c for c in calls[restored:]), calls


def test_a_long_run_renews_its_lock(tmp_path: Path) -> None:
    # No poll is answered here, so the run is followed through retries that last long enough for a renewal (1 s apart).
    args = ("usecases", "ops-ai-box-1", "develop")
    _, _, log = box_run(tmp_path, *args, BOX_LOCK_RENEW="1", BOX_RUN_TRIES="2", BOX_RUN_BACKOFF="1")
    assert log.count("VERB=renew") >= 1, log


def test_sleep_and_stop_take_the_lock_and_no_owner_defaults_to_user_and_folder(tmp_path: Path) -> None:
    for verb in ("sleep", "stop"):
        _, out, log = box_run(tmp_path, verb, "ops-ai-box-1", owner=None, USER="dev")
        assert "VERB=take OWNER=dev@" in log, (verb, log)
        assert "OWNER unset; driving ops-ai-box-1 as dev@" in out, out


def test_walk_runs_the_walk_in_the_box_under_the_lock_and_copies_its_evidence_back(tmp_path: Path) -> None:
    """qa could not walk console screens: the Mac may not run a console, and the box's public address shows the demo
    picker. The walk runs inside the box against its own console and its screenshots and report come back here."""
    evidence = tmp_path / "evidence"
    (evidence / ".logs" / "agents" / "box-walk").mkdir(parents=True)
    (evidence / ".logs" / "agents" / "box-walk" / "report.md").write_text("OK /work admin 390\n")
    archive, shipped = tmp_path / "walk.tgz", tmp_path / "walker.tgz"
    with tarfile.open(archive, "w:gz") as t:
        t.add(evidence / ".logs", arcname=".logs")
    bin_dir, log, here = tmp_path / "bin", tmp_path / "log", tmp_path / "checkout"
    bin_dir.mkdir()
    here.mkdir()
    (bin_dir / "sprite").write_text(
        "#!/bin/sh\n"
        f'printf "%s\\n" "$*" >> "{log}"\n'
        'case "$1" in\n'
        '  list) printf "ops-ai-box-1   \\n" ;;\n'
        '  api) printf \'{"url":"https://b-x.sprites.app/","status":"warm"}\' ;;\n'
        f'  exec) case "$*" in *VERB=take*) echo "box locked by x" ;; *"tar -xz -C"*) cat > "{shipped}" ;;'
        f' *"tar -cz"*) cat "{archive}" ;;'
        ' *ui_walk.mjs*) echo "OK /work admin 390" ;; esac ;;\n'
        "esac\n"
    )
    (bin_dir / "sprite").chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "SPRITE_ORG": "chanl", "OWNER": "qa"}
    out = subprocess.run(
        ["bash", str(SCRIPT), "walk", "ops-ai-box-1", "/work /tools", "admin", "390"],
        cwd=here,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert out.returncode == 0, out.stdout + out.stderr
    calls = log.read_text()
    walk = calls.index("env ROUTES=/work /tools AS=admin WIDTHS=390 bash -c")
    assert (
        -1 < calls.find("VERB=take OWNER=qa") < calls.find("tar -xz -C") < walk < calls.index("walk-bin/ui_walk.mjs")
    ), calls
    with tarfile.open(shipped) as t:
        assert {"ui_walk.mjs", "project_profile.mjs"} <= set(t.getnames()), t.getnames()
    copied = list(here.glob(".logs/agents/box-walk-ops-ai-box-1-*/report.md"))
    assert len(copied) == 1 and copied[0].read_text() == "OK /work admin 390\n", out.stdout
    assert (copied[0].parent / "run.log").read_text().strip() == "OK /work admin 390"


def test_usecases_brings_the_boxs_stack_up_before_the_run(tmp_path: Path) -> None:
    """Use cases on client() run against the stack `make up` started. After the box restarted, its stack was down and
    nothing brought it back, so a run went straight to the script and met Connection refused at sign-in."""
    _, _, log = box_run(tmp_path, "usecases", "ops-ai-box-1", "develop", "uc-984", "api")
    start, run_at = log.find("make -s up AUTH=platform DEMO_MODEL=fake"), log.find("make usecase-test")
    assert -1 < start < run_at, log
    assert "make -s health" in log[:start], log


def test_usecases_stops_an_earlier_runs_leftovers_between_the_stack_check_and_the_run(tmp_path: Path) -> None:
    """A use case cut at its limit ends only its make: its node runner, uv and service processes keep a working folder
    under ~/uc and slow the next run. They are stopped once the stack check has passed and before the new run starts, so
    they cannot take the new run's processes with them. A run that is only followed (--attach) is going there: it stops
    nothing."""
    _, _, log = box_run(tmp_path, "usecases", "ops-ai-box-1", "develop", "uc-984", "api")
    ready, stop, started = log.rfind('echo "stack: up"'), log.find("bash -s -- stop-uc"), log.find("bash -s -- run ")
    assert -1 < ready < stop < started, log
    (tmp_path / "attach").mkdir()
    _, _, followed = box_run(tmp_path / "attach", "usecases", "ops-ai-box-1", "--attach", "20261206-101500")
    assert "bash -s -- poll" in followed and "stop-uc" not in followed, followed


def readiness_shell(log: str) -> str:
    """The box's stack check as `box_run` logged it: the last argument of its exec, from the `cd` to the next call."""
    return log[log.rfind("cd ~/ops-ai", 0, log.find("make -s health")) :].split("\nexec ", 1)[0]


def test_usecases_takes_a_stack_whose_background_loops_are_late_for_up(tmp_path: Path) -> None:
    """After the box slept every service answered and the loops read `late`: health exited 1, the readiness check took
    the stack for down, `make up` ended the same way and each scheduled batch stopped at 'the box's stack did not come
    up'. The check, the start and the retry share one shell, which holds OPS_HEALTH_BACKGROUND=warn."""
    _, _, log = box_run(tmp_path, "usecases", "ops-ai-box-1", "develop", "uc-984", "api")
    block = readiness_shell(log)
    switch = block.find("OPS_HEALTH_BACKGROUND=warn")
    assert -1 < switch < block.find("make -s health") < block.find("make -s up"), block


def wait_for_the_runs_to_end(home: Path) -> None:
    """The verb stops following a run after a few polls (the fake box answers none) and the run goes on; its status
    turns to `exit <code>` after its script and its copy of the results."""
    statuses: list[str] = []
    for _ in range(400):
        statuses = [s.read_text() for s in (home / "box" / "runs").glob("*/status")]
        if statuses and all(s.startswith("exit") for s in statuses):
            return
        time.sleep(0.05)
    raise AssertionError(f"a run on the fake box did not end: {statuses}")


def test_usecases_starts_each_run_from_empty_results(tmp_path: Path) -> None:
    """The box copies ~/uc/.logs/usecases into the run's folder when the script ends. The script removed only the
    top-level logs, so every earlier run's folders went along: 2591 files and 91 MB took 28 of the 39 minutes of a
    one-use-case run."""
    results = tmp_path / "home" / "uc" / ".logs" / "usecases"
    (results / "uc-old").mkdir(parents=True)
    (results / "uc-old" / "api.green.json").write_text("{}")
    (results / "qa-batch.json").write_text("{}")
    box_usecases_in_a_fake_home(tmp_path, None)
    wait_for_the_runs_to_end(tmp_path / "home")
    assert sorted(p.name for p in results.iterdir()) == []


def run_stack_check(tmp_path: Path, log: str, fsync: str = "on", alter_rc: str = "0") -> tuple[int, list[str]]:
    """Runs the stack check that `box_run` logged, in a fake box home. Its psql answers `show fsync` with `fsync`
    (empty: no connection) and exits `alter_rc` for any other statement. psql and make log each SQL statement and each
    make call; a statement is one psql argument, so a `-c` that carries two shows up as one."""
    home, calls = tmp_path / "home", tmp_path / "calls"
    (home / "ops-ai").mkdir(parents=True)
    (home / "box" / "bin").mkdir(parents=True)
    tools = {
        "psql": 'for a in "$@"; do case "$a" in *" "*) echo "psql $a" >>"$CALLS" ;; esac; done\n'
        'case "$*" in *"show fsync"*) [ -n "$FSYNC" ] && echo "$FSYNC" || exit 2 ;; *) exit "$ALTER_RC" ;; esac',
        "make": 'echo "make $*" >>"$CALLS"',
    }
    for name, body in tools.items():
        (home / "box" / "bin" / name).write_text(f"#!/bin/sh\n{body}\n")
        (home / "box" / "bin" / name).chmod(0o755)
    env = {**os.environ, "HOME": str(home), "CALLS": str(calls), "FSYNC": fsync, "ALTER_RC": alter_rc}
    done = subprocess.run(["bash", "-c", readiness_shell(log)], env=env, capture_output=True, text=True, check=False)
    return done.returncode, calls.read_text().splitlines() if calls.exists() else []


def test_usecases_turns_the_boxs_disk_syncs_off_before_the_stack_check(tmp_path: Path) -> None:
    """Disk syncs on the box take 50 to 200 ms: a database commit took 49 ms, CREATE DATABASE 13 s and DROP DATABASE
    15 s, for data that a reset rebuilds. A database that cannot be reached or changed leaves the check to say so."""
    _, _, log = box_run(tmp_path, "usecases", "ops-ai-box-1", "develop", "uc-984", "api")
    code, calls = run_stack_check(tmp_path / "on", log)
    fsync_off = "psql ALTER SYSTEM SET fsync = off"
    assert code == 0 and fsync_off in calls, calls
    assert calls.index(fsync_off) < calls.index("make -s health"), calls
    for n, broken in enumerate(({"alter_rc": "1"}, {"fsync": ""})):
        code, calls = run_stack_check(tmp_path / f"broken-{n}", log, **broken)
        assert code == 0 and "make -s health" in calls, (broken, code, calls)


def test_the_disk_sync_settings_are_one_statement_each_and_set_only_when_on(tmp_path: Path) -> None:
    """ALTER SYSTEM is refused inside a multi-statement string and the check hides psql's errors, so each setting is its
    own `-c`; a database that already has syncing off is left alone."""
    _, _, log = box_run(tmp_path, "usecases", "ops-ai-box-1", "develop", "uc-984", "api")
    _, on = run_stack_check(tmp_path / "on", log)
    assert [c for c in on if c.startswith("psql ")] == [
        "psql show fsync",
        "psql ALTER SYSTEM SET fsync = off",
        "psql ALTER SYSTEM SET synchronous_commit = off",
        "psql ALTER SYSTEM SET full_page_writes = off",
        "psql SELECT pg_reload_conf()",
    ], on
    _, off = run_stack_check(tmp_path / "off", log, fsync="off")
    assert [c for c in off if c.startswith("psql ")] == ["psql show fsync"], off
