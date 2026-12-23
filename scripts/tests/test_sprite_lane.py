"""scripts/sprite-lane.sh creates one sprite and does not attach the local checkout."""

from __future__ import annotations

import hashlib
import io
import os
import shutil
import socket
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
    exe.write_text(f'#!/bin/sh\nprintf "%s\\n" "$*" >> "{log}"\ncase "$*" in *"-- busy"*) echo free ;; esac\nexit 0\n')
    exe.chmod(0o755)


def fake_box_sprite(bin_dir: Path, log: Path, existing: str, status: str) -> None:
    """A sprite CLI that lists `existing` (a name, or none), reports `status` for it and logs every other call."""
    exe = bin_dir / "sprite"
    exe.write_text(
        "#!/bin/sh\n"
        'case "$1" in\n'
        f'  list) printf "%s   \\n" "{existing}" ;;\n'
        '  api) printf \'Calling API\\n{"url":"https://b-x.sprites.app/","status":"' + status + "\"}' ;;\n"
        f'  exec) case "$*" in *"-- busy"*) echo free ;; esac; printf "%s\\n" "$*" >> "{log}" ;;\n'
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
    # `box-branch` gates, then calls up with the gated sha as the fourth argument; the box fetches that commit.
    result = run(tmp_path, "up", "ops-ai-box-1", "main", "ab" * 20, box=("ops-ai-box-1", "cold"))
    assert result.returncode == 0, result.stderr
    assert "create" not in result.log
    assert "config update -o chanl -s ops-ai-box-1 --url-auth public" in result.log
    assert "BRANCH=main OPS_PUBLIC_ORIGIN=https://b-x.sprites.app" in result.log
    assert f"SHA={'ab' * 20} bash -s" in result.log


def test_up_ignores_a_gated_sha_left_in_the_callers_environment(tmp_path: Path) -> None:
    """Only `branch` knows which commit its gate passed, and it says so in an argument. A BOX_GATED_SHA left in the
    shell by an earlier run must not make a direct `make box-up` fetch that commit."""
    result = run(tmp_path, "up", "ops-ai-box-1", "main", box=("ops-ai-box-1", "cold"), BOX_GATED_SHA="cd" * 20)
    assert result.returncode == 0, result.stderr
    assert "SHA= bash -s" in result.log and "cd" * 20 not in result.log, result.log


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


# Stands in for deploy/images/converter/server.py: answers /health on the host and port the run gives it, logs when it
# starts and when it is told to stop, and ends by itself after a minute so a run that forgets it leaves nothing behind.
FAKE_CONVERTER = """\
import os
import signal
from http.server import BaseHTTPRequestHandler, HTTPServer


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200 if self.path == "/health" else 404)
        self.end_headers()

    def log_message(self, *args):
        pass


def note(line):
    with open(os.environ["FAKE_CONVERTER_LOG"], "a") as f:
        f.write(line + "\\n")


host, port = os.environ["OPS_CONVERTER_HOST"], int(os.environ["OPS_CONVERTER_PORT"])
server = HTTPServer((host, port), Handler)
signal.signal(signal.SIGTERM, lambda *_: (note("converter stop"), os._exit(0)))
signal.alarm(60)
note(f"converter start {host}:{port}")
server.serve_forever()
"""


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_usecases_passes_converter_to_the_run_on_the_box_only_when_set(tmp_path: Path) -> None:
    """`sprite exec` does not carry the laptop's environment to the box, so a CONVERTER the run is not handed
    leaves the worker unstarted there; unset stays unset."""
    for converter in ("1", ""):
        args = ("usecases", "ops-ai-b-x", "develop", "uc-957", "api")
        result = run(tmp_path / (converter or "unset"), *args, box=("ops-ai-b-x", "warm"), CONVERTER=converter)
        run_line = [c for c in result.log.splitlines() if "env UC=uc-957" in c]
        assert run_line, result.log
        forwarded = [w for w in run_line[0].split() if w.startswith("CONVERTER=")]
        assert forwarded == ([f"CONVERTER={converter}"] if converter else []), run_line


def box_usecases_in_a_fake_home(
    tmp_path: Path,
    token: str | None,
    *,
    approved: str = "",
    converter: str = "",
    port: int = 8780,
    soffice: bool = True,
) -> list[str]:
    """Runs `usecases` with a sprite whose use-case exec really runs, in a fake box home, against a fake make and a
    fake converter worker, and waits for the run to end. A box with a token also has the secrets runner
    `make box-secrets-token` writes. Every other exec is only logged. `port` is where the run looks for the worker:
    8780 plus OPS_PORT_OFFSET. With `soffice` False the box has no LibreOffice until its package install runs, which
    the fake privileged runner answers by making one."""
    home, bin_dir, log = tmp_path / "home", tmp_path / "bin", tmp_path / "log"
    (home / "uc").mkdir(parents=True, exist_ok=True)
    (home / "box").mkdir()
    worker = home / "uc" / "deploy" / "images" / "converter" / "server.py"
    worker.parent.mkdir(parents=True)
    worker.write_text(FAKE_CONVERTER)
    if token is not None:
        (home / "box" / "secrets-token").write_text(token + "\n")
        runner = home / "box" / "secrets-run"
        runner.write_text(f'#!/usr/bin/env bash\necho "secrets-run $(cat ~/box/secrets-token)" >>"{log}"\nexec "$@"\n')
        runner.chmod(0o755)
    bin_dir.mkdir()
    # A privileged call that runs is logged and never reaches the laptop's. With no LibreOffice on the box, the package
    # install is what makes `soffice`, as apt does there.
    sudo = f'echo "sudo $*" >>"{log}"'
    if not soffice:
        make_soffice = f'printf \'#!/usr/bin/env bash\\nexit 0\\n\' >"{bin_dir}/soffice"; chmod +x "{bin_dir}/soffice"'
        sudo += f'\ncase "$*" in *"apt-get install"*) {make_soffice} ;; esac'
    tools = {
        "sprite": 'case "$1" in\n'
        '  list) echo "ops-ai-b-x" ;;\n'
        '  api) printf \'Calling API\\n{"url":"https://b-x.sprites.app/","status":"warm"}\' ;;\n'
        '  exec) while [ "$1" != "--" ]; do shift; done; shift\n'
        f'    case "$*" in *usecase-test*) HOME="{home}" "$@" ;; *) echo "exec $*" >>"{log}" ;; esac ;;\n'
        "esac",
        "make": f'echo "make $*" >>"{log}"',
        "sudo": sudo,
    }
    if soffice:
        tools["soffice"] = "exit 0"
    for name, body in tools.items():
        (bin_dir / name).write_text(f"#!/usr/bin/env bash\n{body}\n")
        (bin_dir / name).chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "SPRITE_ORG": "chanl", "OWNER": "a"}
    env["APPROVED_REAL_CALLS"] = approved
    env["CONVERTER"] = converter
    env["OPS_PORT_OFFSET"] = str(port - 8780)
    env["FAKE_CONVERTER_LOG"] = str(log)
    subprocess.run(
        ["bash", str(SCRIPT), "usecases", "ops-ai-b-x", "develop", "uc-988", "sdk"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    # The verb returns once it stops following the run, while the detached run is still writing the log.
    wait_for_the_runs_to_end(home)
    return [c for c in log.read_text().splitlines() if c.startswith(("secrets-run ", "make ", "converter ", "sudo "))]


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


def test_usecases_runs_the_converter_worker_around_the_run_only_when_asked(tmp_path: Path) -> None:
    """A use case that converts a deck or a Word page asks the worker at 8780 plus the port offset, and a box has no
    container to start it: CONVERTER=1 starts it before `make usecase-test` and stops it when the run ends. A run
    without CONVERTER starts none."""
    port = free_port()
    plain = ["make usecase-test UC=uc-988 LAYER=sdk"]
    assert box_usecases_in_a_fake_home(tmp_path / "converter", None, converter="1", port=port) == [
        f"converter start 127.0.0.1:{port}",
        *plain,
        "converter stop",
    ]
    assert box_usecases_in_a_fake_home(tmp_path / "plain", None, port=port) == plain


def test_the_converter_run_refreshes_the_package_lists_before_it_installs_libreoffice(tmp_path: Path) -> None:
    """A box's package lists date from when its base was saved, and once the mirrors drop those versions the install
    fails and every CONVERTER=1 run ends red with no LibreOffice. The lists are refreshed first."""
    if shutil.which("soffice"):
        pytest.skip("this machine has LibreOffice, so the run would not install it")
    port = free_port()
    steps = box_usecases_in_a_fake_home(tmp_path / "install", None, converter="1", port=port, soffice=False)
    verbs = [s.split("apt-get ", 1)[1].split()[0] for s in steps if s.startswith("sudo ") and "apt-get " in s]
    assert verbs == ["update", "install"], steps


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
    # A comment that names an install line is prose: rewording it must not rebuild the base of every box.
    commented = tmp_path / "commented.sh"
    commented.write_text(setup + "\n# the box runs playwright install --dry-run first, then installs what it names\n")
    key = subprocess.run(
        ["bash", str(SCRIPT), "setup-key", str(commented)], capture_output=True, text=True, check=True
    ).stdout
    assert key == keys[0], (key, keys[0])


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
        '  exec) case "$*" in *"-- busy"*) echo free ;; '
        '*VERB=take*) echo "box held by builder-a for 3 min" >&2; exit 1 ;; esac;'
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


def start_usecases_on_a_counting_box(
    tmp_path: Path, branch: str, starts: int, green: bool = False, verb: str = "usecases"
) -> tuple[subprocess.CompletedProcess[str], str]:
    """Starts a use-case run of `branch` on a box `starts` times (`verb` branch: sets the branch up instead), from a
    repository that holds the branch and has no green; with `green`, the branch has a card and a logged ci-local pass at
    its tip, and origin/<branch> is one commit further on. The sprite stand-in logs its calls, except the run counter:
    that one runs scripts/box-lock.sh itself and keeps its counts under tmp_path. Returns the last start and the log of
    the other calls."""
    repo, bin_dir, log, box = tmp_path / "repo", tmp_path / "bin", tmp_path / "log", tmp_path / "box"
    repo.mkdir(parents=True)
    bin_dir.mkdir()
    # A commit hook exports GIT_DIR and GIT_INDEX_FILE; the temporary repository must not inherit them.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    ident = ("-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false")
    for args in (["init", "-q"], [*ident, "commit", "-q", "--allow-empty", "-m", "base"], ["branch", branch]):
        subprocess.run(["git", "-C", str(repo), *args], env=env, check=True)
    if green:

        def git(*args: str) -> str:
            return subprocess.run(
                ["git", "-C", str(repo), *ident, *args], env=env, capture_output=True, text=True, check=True
            ).stdout.strip()

        head = git("rev-parse", branch)
        git("config", f"branch.{branch}.card", "c-1")
        (repo / ".git" / "walks.log").write_text(f"ci-local {head[:9]} pass\n")
        git(
            "update-ref",
            f"refs/remotes/origin/{branch}",
            git("commit-tree", f"{head}^{{tree}}", "-p", head, "-m", "ahead"),
        )
        (bin_dir / "cl").write_text('#!/bin/sh\necho \'{"data": {"events": []}}\'\n')
        (bin_dir / "cl").chmod(0o755)
    (bin_dir / "sprite").write_text(
        "#!/bin/sh\n"
        'case "$1" in\n'
        '  list) echo "ops-ai-b-x" ;;\n'
        '  checkpoint) [ "$2" = list ] && echo "v1  box-base old" ;;\n'
        '  api) printf \'Calling API\\n{"url":"https://b-x.sprites.app/","status":"warm"}\' ;;\n'
        '  exec) while [ "$1" != "--" ]; do shift; done; shift\n'
        f'    case "$*" in *VERB=runs*) LOCK_FILE="{box}/lock" RUNS_DIR="{box}/runs" "$@" ;;'
        ' *"-- busy"*) echo free ;;'
        f' *) echo "exec $*" >>"{log}" ;; esac ;;\n'
        "esac\n"
    )
    (bin_dir / "sprite").chmod(0o755)
    env |= {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "SPRITE_ORG": "chanl",
        "OWNER": "builder-a",
        "HOME": str(tmp_path / "home"),  # the gate appends each counted run to a file under ~/.local/state
        "BOX_RUN_TRIES": "0",  # the stand-in answers no poll of the run, so it is not followed
    }
    done = [
        subprocess.run(
            ["bash", str(SCRIPT), verb, "ops-ai-b-x", branch],
            cwd=repo,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        for _ in range(starts)
    ]
    return done[-1], log.read_text() if log.exists() else ""


@pytest.mark.parametrize("branch", ["hotfix/x", "dependabot/x"])
def test_a_hotfix_or_dependency_bot_branch_is_never_stopped_by_the_box_run_limit(tmp_path: Path, branch: str) -> None:
    """hotfix/* and dependabot/* pass every gate (decided 2026-12-11), and no card is read for them to raise the limit
    of 2 counted runs, so their runs are not counted."""
    last, calls = start_usecases_on_a_counting_box(tmp_path, branch, 3)
    reached = calls.count(f"env BRANCH={branch} LOCAL=")
    assert reached == 3, f"{reached} of 3 runs of {branch} reached the box; the last said: {last.stderr.strip()}"


def test_a_lookalike_of_a_hotfix_or_dependency_bot_branch_still_needs_a_green(tmp_path: Path) -> None:
    """Only the exact prefixes are exempt; a name that merely contains one is stopped before the box is touched."""
    for i, branch in enumerate(("feat/hotfix-x", "feat/hotfix/x", "hotfixes/x", "dependabot-x", "feat/dependabot/x")):
        last, calls = start_usecases_on_a_counting_box(tmp_path / str(i), branch, 1)
        assert last.returncode == 1 and "no green for" in last.stderr, (branch, last.returncode, last.stderr)
        assert "env BRANCH=" not in calls, (branch, calls)


def test_a_run_checks_out_the_commit_the_gate_passed_even_when_origin_has_moved_on(tmp_path: Path) -> None:
    """The gate passes the branch's tip X (a logged ci-local pass). Origin has since moved to Y: the generated-commit
    job pushes to a pull request's branch. The box is told X and fetches X; fetching the branch by name would run Y."""
    branch = "feat/x-thing"
    last, calls = start_usecases_on_a_counting_box(tmp_path, branch, 1, green=True)
    git = ["git", "-C", str(tmp_path / "repo"), "rev-parse"]
    tip = subprocess.run([*git, branch], capture_output=True, text=True, check=True).stdout.strip()
    origin = subprocess.run([*git, f"origin/{branch}"], capture_output=True, text=True, check=True).stdout.strip()
    assert tip != origin
    first = next((line for line in calls.splitlines() if f"env BRANCH={branch} LOCAL=" in line), "")
    assert f" SHA={tip} " in first and origin not in calls, (last.stderr, calls)
    assert 'fetch -q origin "${SHA:-$BRANCH}"' in calls, calls


def test_box_branch_hands_the_gated_commit_on_to_up(tmp_path: Path) -> None:
    """`branch` gates the branch, then starts `up` as a child process: the commit the gate passed reaches the box's
    setup only through the environment, and without it the box fetches the branch by name and runs origin's tip."""
    branch = "feat/x-thing"
    last, calls = start_usecases_on_a_counting_box(tmp_path, branch, 1, green=True, verb="branch")
    git = ["git", "-C", str(tmp_path / "repo"), "rev-parse"]
    tip = subprocess.run([*git, branch], capture_output=True, text=True, check=True).stdout.strip()
    up = next((line for line in calls.splitlines() if f"env BRANCH={branch} OPS_PUBLIC_ORIGIN=" in line), "")
    assert f" SHA={tip} " in up, (last.stderr, calls)


def test_setup_checks_out_the_commit_it_is_given_not_the_branch_tip(tmp_path: Path) -> None:
    """Runs box-setup.sh's checkout step in a box clone of a local origin whose branch has moved on from the commit the
    gate passed (the generated-commit job pushes to a pull request's branch): with SHA set, the box ends up on it."""
    setup = (ROOT / "scripts" / "box-setup.sh").read_text()
    body = setup[setup.index("# ---- the checkout") : setup.index('step "install"')]
    branch = "feat/x-thing"
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    ident = ("-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false")

    def git(repo: Path, *args: str) -> str:
        done = subprocess.run(
            ["git", "-C", str(repo), *ident, *args], env=env, capture_output=True, text=True, check=True
        )
        return done.stdout.strip()

    work, origin, repo, bin_dir = tmp_path / "work", tmp_path / "origin.git", tmp_path / "ops-ai", tmp_path / "bin"
    work.mkdir()
    git(work, "init", "-q", "-b", "develop")
    git(work, "commit", "-q", "--allow-empty", "-m", "develop")
    git(work, "checkout", "-q", "-b", branch)
    git(work, "commit", "-q", "--allow-empty", "-m", "gated")
    gated = git(work, "rev-parse", "HEAD")
    git(work, "commit", "-q", "--allow-empty", "-m", "generated")
    tip = git(work, "rev-parse", "HEAD")
    subprocess.run(["git", "clone", "-q", "--bare", str(work), str(origin)], env=env, check=True)
    git(origin, "config", "uploadpack.allowAnySHA1InWant", "true")
    subprocess.run(["git", "clone", "-q", str(origin), str(repo)], env=env, check=True)
    git(repo, "checkout", "-q", "develop")
    bin_dir.mkdir()
    for exe in ("make", "pkill"):  # the step stops the old console when the checkout moves: not this machine's
        (bin_dir / exe).write_text("#!/bin/sh\nexit 0\n")
        (bin_dir / exe).chmod(0o755)
    head = f'set -euo pipefail\nstep() {{ :; }}; done_step() {{ :; }}\nREPO="{repo}"; BRANCH="{branch}"; SHA="$GATED"\n'
    env |= {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "GATED": gated}
    done = subprocess.run(["bash", "-c", head + body], env=env, capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
    assert git(repo, "rev-parse", "HEAD") == gated != tip, (git(repo, "rev-parse", "HEAD"), gated, tip)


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
        f'    if [ "$n" -le {failures} ]; then echo "{message}" >&2; exit 1; fi\n'
        '    case "$*" in *"-- busy"*) echo free ;; esac ;;\n'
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
        '  exec) case "$*" in *"-- busy"*) echo free ;; '
        '*VERB=take*) echo "box locked by x" ;; *usecase-test*) sleep "${SLOW:-0}" ;; esac ;;\n'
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
        f'  exec) case "$*" in *"-- busy"*) echo free ;; '
        f'*VERB=take*) echo "box locked by x" ;; *"tar -xz -C"*) cat > "{shipped}" ;;'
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


def test_up_and_walk_hand_the_install_flags_to_the_box(tmp_path: Path) -> None:
    """make box-branch and box-walk give sprite-lane.sh OPS_FLAGS and OPS_RISK_SOURCE. `up` (which `branch` calls) sends
    them into box-setup.sh's environment; `walk` has no setup step, so it sends them in a call of its own, under the
    lock and before the walker, for the box to write into .env and restart on."""
    flags = {"OPS_FLAGS": "risk_area", "OPS_RISK_SOURCE": "stored"}
    up = run(tmp_path / "up", "up", "ops-ai-box-1", "feat/x", box=("ops-ai-box-1", "warm"), **flags)
    assert up.returncode == 0, up.stderr
    setup = next((line for line in up.log.splitlines() if "BRANCH=feat/x" in line), "")
    assert "OPS_FLAGS=risk_area" in setup and "OPS_RISK_SOURCE=stored" in setup, up.log

    bin_dir, log, here = tmp_path / "walk" / "bin", tmp_path / "walk" / "log", tmp_path / "walk" / "checkout"
    bin_dir.mkdir(parents=True)
    here.mkdir()
    (bin_dir / "sprite").write_text(
        "#!/bin/sh\n"
        f'printf "%s\\n" "$*" >> "{log}"\n'
        'case "$1" in\n'
        '  list) printf "ops-ai-box-1   \\n" ;;\n'
        '  api) printf \'{"url":"https://b-x.sprites.app/","status":"warm"}\' ;;\n'
        '  exec) case "$*" in *"-- busy"*) echo free ;; *VERB=take*) echo "box locked by x" ;;'
        ' *"tar -xz -C"*) cat >/dev/null ;; esac ;;\n'
        "esac\n"
    )
    (bin_dir / "sprite").chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "SPRITE_ORG": "chanl", "OWNER": "qa"}
    walked = subprocess.run(
        ["bash", str(SCRIPT), "walk", "ops-ai-box-1", "/risk"],
        cwd=here,
        env={**env, **flags},
        capture_output=True,
        text=True,
        check=False,
    )
    assert walked.returncode == 0, walked.stdout + walked.stderr
    calls = log.read_text()
    sent = calls.find("OPS_FLAGS=risk_area")
    assert 0 <= calls.find("VERB=take") < sent < calls.index("env ROUTES="), calls
    assert "OPS_RISK_SOURCE=stored" in calls[sent : calls.index("env ROUTES=")], calls


def test_a_flag_value_outside_the_allowed_characters_is_refused_before_any_call_to_the_box(tmp_path: Path) -> None:
    """OPS_FLAGS and OPS_RISK_SOURCE end up as lines of the box's .env, which make reads as assignments: a newline
    starts another line, `#` cuts the value, `;` and spaces are not flag names. Only letters, digits and _ , . : - are
    allowed, and a value outside them exits 2 naming the setting before the first call to the sprite CLI (the stand-in
    logs every call), whichever verb carries it."""
    cases = (
        ("OPS_FLAGS", "risk_area\nOPS_DATABASE_URL=postgresql://elsewhere/x"),
        ("OPS_FLAGS", "risk_area # rest"),
        ("OPS_RISK_SOURCE", "stored;x"),
    )
    verbs = (("up", "ops-ai-box-1"), ("branch", "ops-ai-box-1", "feat/x"), ("walk", "ops-ai-box-1", "/work"))
    failures = []
    for n, (name, bad) in enumerate(cases):
        for m, args in enumerate(verbs):
            got = run(tmp_path / f"{n}-{m}", *args, BOX_STALE_OK="1", **{name: bad})
            problems = [
                what
                for what, ok in (
                    (f"exit {got.returncode}, not 2", got.returncode == 2),
                    ("it said nothing about the setting", name.removeprefix("OPS_") in got.stderr),
                    ("the box was called", got.log == ""),
                )
                if not ok
            ]
            if problems:
                failures.append(f"{args[0]} {name}={bad!r}: {', '.join(problems)}")
    assert not failures, failures


def usecases_on_a_box_whose_stack_is(tmp_path: Path, health: str) -> list[str]:
    """box-usecases against a sprite CLI that runs what the box is sent on stdin, in a fake home with a make that
    records each call. `health` is "up" or "down"; `make up` brings the stack up. Returns the calls in order."""
    bin_dir, calls, home = tmp_path / "bin", tmp_path / "calls", tmp_path / "home"
    for d in (bin_dir, home / "ops-ai", home / "box"):
        d.mkdir(parents=True)
    up = tmp_path / "up"
    if health == "up":
        up.touch()
    (bin_dir / "make").write_text(
        "#!/bin/sh\n"
        f'printf "%s\\n" "$*" | tr " " "\\n" | grep -E "^(health|up)$" >> "{calls}"\n'
        'case " $* " in\n'
        f'  *" health "*) [ -f "{up}" ] && {{ printf "  platform  8100  ok (200)\\n  worker  -  -  running\\n"\n'
        "    exit 0; }\n"
        '    echo "  platform  8100  refused"; exit 1 ;;\n'
        f'  *" up "*) touch "{up}" ;;\n'
        "esac\n"
    )
    (bin_dir / "sprite").write_text(
        "#!/bin/sh\n"
        'case "$1" in\n'
        '  list) printf "ops-ai-box-1   \\n" ;;\n'
        '  api) printf \'{"url":"https://b-x.sprites.app/","status":"cold"}\' ;;\n'
        '  exec) case "$*" in\n'
        '    *VERB=take*) echo "box locked by x" ;;\n'
        f'    *"bash -s ensure"*) HOME="{home}" bash -s ensure ;;\n'
        f'    *usecase-test*) echo usecase-test >> "{calls}" ;;\n'
        "  esac ;;\n"
        "esac\n"
    )
    for exe in ("make", "sprite"):
        (bin_dir / exe).chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "SPRITE_ORG": "chanl", "OWNER": "qa"}
    env["BOX_STACK_SETTLE"] = "0"
    args = ["bash", str(SCRIPT), "usecases", "ops-ai-box-1", "develop", "uc-984", "api"]
    out = subprocess.run(args, cwd=tmp_path, env=env, capture_output=True, text=True, check=False)
    # The run itself is detached and polled; this fake box answers no poll, so only the stack check is read here.
    assert "stack: " in out.stdout + out.stderr or calls.exists(), out.stdout + out.stderr
    return calls.read_text().split()


def test_usecases_starts_a_box_stack_that_is_down_before_the_run(tmp_path: Path) -> None:
    """Use cases on client() run against the stack `make up` started. After the box restarted, its stack was down and
    nothing brought it back, so a run went straight to the script and met Connection refused at sign-in."""
    assert usecases_on_a_box_whose_stack_is(tmp_path, "down") == ["health", "up", "usecase-test"]


def test_usecases_leaves_a_running_box_stack_alone(tmp_path: Path) -> None:
    assert usecases_on_a_box_whose_stack_is(tmp_path, "up") == ["health", "usecase-test"]


def test_setup_starts_the_stack_with_the_same_start_a_use_case_run_uses(tmp_path: Path) -> None:
    """Setup and the use-case run each carried their own copy of the start, and the copies disagreed on what counts
    as up. Setup now gets box-stack.sh in front of it, and refuses to run without it."""
    bin_dir, sent = tmp_path / "bin", tmp_path / "sent"
    bin_dir.mkdir()
    (bin_dir / "sprite").write_text(
        "#!/bin/sh\n"
        'case "$1" in\n'
        '  list) printf "ops-ai-box-1   \\n" ;;\n'
        '  api) printf \'{"url":"https://b-x.sprites.app/","status":"cold"}\' ;;\n'
        f'  exec) case "$*" in *"-- busy"*) echo free ;; '
        f'*VERB=take*) echo "box locked by x" ;; *BOX_RESET=*) cat > "{sent}" ;; esac ;;\n'
        "esac\n"
    )
    (bin_dir / "sprite").chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "SPRITE_ORG": "chanl", "OWNER": "qa"}
    args = ["bash", str(SCRIPT), "up", "ops-ai-box-1"]
    out = subprocess.run(args, env=env, capture_output=True, text=True, check=False)
    assert out.returncode == 0, out.stdout + out.stderr
    stack, setup = (ROOT / "scripts" / name for name in ("box-stack.sh", "box-setup.sh"))
    assert sent.read_text() == stack.read_text() + setup.read_text()
    alone = subprocess.run(["bash", str(setup)], capture_output=True, text=True, check=False)
    assert alone.returncode == 1 and "box-stack.sh in front" in alone.stderr, alone.stderr


def test_usecases_stops_an_earlier_runs_leftovers_between_the_stack_check_and_the_run(tmp_path: Path) -> None:
    """A use case cut at its limit ends only its make: its node runner, uv and service processes keep a working folder
    under ~/uc and slow the next run. They are stopped once the stack check has passed and before the new run starts, so
    they cannot take the new run's processes with them. A run that is only followed (--attach) is going there: it stops
    nothing."""
    _, _, log = box_run(tmp_path, "usecases", "ops-ai-box-1", "develop", "uc-984", "api")
    ready, stop, started = log.find("bash -s ensure"), log.find("bash -s -- stop-uc"), log.find("bash -s -- run ")
    assert -1 < ready < stop < started, log
    (tmp_path / "attach").mkdir()
    _, _, followed = box_run(tmp_path / "attach", "usecases", "ops-ai-box-1", "--attach", "20261206-101500")
    assert "bash -s -- poll" in followed and "stop-uc" not in followed, followed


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
    assert sorted(p.name for p in results.iterdir()) == []


RESTART_VERBS = [
    ("up", "ops-ai-box-1", "main"),
    ("reset", "ops-ai-box-1"),
    ("branch", "ops-ai-box-1", "develop"),
    ("base", "ops-ai-box-1"),
    ("stop", "ops-ai-box-1"),
    ("sleep", "ops-ai-box-1"),
]
# What a restart sends to the box after it has the lock; a refused one sends none of it.
RESTART_CALLS = ("config update", "make -s down", "BRANCH=", "BOX_STEP=", "checkpoint", "restore")


def restart_on_a_fake_box(
    tmp_path: Path,
    args: tuple[str, ...],
    *,
    lock: str = "",
    run_id: str = "",
    owner: str = "builder-a",
    qa_batch: str = "",
    usecases_live: bool = False,
    env: dict[str, str] | None = None,
    busy_says: str | None = None,
) -> tuple[Run, Path]:
    """Runs sprite-lane.sh against a fake box. The sprite stub runs box-lock.sh and the `busy` verb of
    qa-batch-box.sh for real in a fake home and only logs every other exec. `lock` is "<owner> <age in s> <run|hold>";
    `run_id` is a run the box has going: a live process whose command line names its folder, as the box reads it;
    `qa_batch` is the tag in ~/qa-batch.lock; `usecases_live` makes `pgrep` find use-case processes (a stand-in, so the
    processes of the machine running the tests decide nothing); `env` is added to the script's environment;
    `busy_says` is what the box answers to `busy`."""
    home, bin_dir, log = tmp_path / "home", tmp_path / "bin", tmp_path / "log"
    (home / "box").mkdir(parents=True)
    bin_dir.mkdir()
    (bin_dir / "pgrep").write_text(f'#!/bin/sh\n[ -e "{home}/usecases-live" ]\n')
    (bin_dir / "pgrep").chmod(0o755)
    if usecases_live:
        (home / "usecases-live").write_text("")
    if qa_batch:
        (home / "qa-batch.lock").write_text(f"{qa_batch}\n")
    if busy_says is not None:
        (home / "busy-says").write_text(f"{busy_says}\n" if busy_says else "")
    now = int(time.time())
    if lock:
        who, age, kind = lock.split()
        (home / "box" / "lock").write_text(f"{who} {now - int(age)} {kind}\n")
    going = None
    if run_id:
        folder = home / "box" / "runs" / run_id
        folder.mkdir(parents=True)
        going = subprocess.Popen(["bash", "-c", "sleep 60; true", "run", str(folder)])
        (folder / "pid").write_text(f"{going.pid}\n")
        (folder / "started").write_text(f"{now - 600}\n")
        (folder / "status").write_text("running\n")
    stub = bin_dir / "sprite"
    stub.write_text(
        "#!/usr/bin/env bash\n"
        'case "$1" in\n'
        '  list) echo "ops-ai-box-1" ;;\n'
        '  api) printf \'Calling API\\n{"url":"https://b-x.sprites.app/","status":"cold"}\' ;;\n'
        '  exec) while [ "$1" != "--" ]; do shift; done; shift\n'
        '    case "$*" in\n'
        f'      "bash -s -- busy") if [ -e "{home}/busy-says" ]; then cat "{home}/busy-says";'
        f' else HOME="{home}" "$@"; fi ;;\n'
        f'      *VERB=*) HOME="{home}" "$@" ;;\n'
        f'      *) echo "exec $*" >>"{log}" ;;\n'
        "    esac ;;\n"
        f'  *) echo "$*" >>"{log}" ;;\n'
        "esac\n"
    )
    stub.chmod(0o755)
    proc_env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "SPRITE_ORG": "chanl",
        "OWNER": owner,
    }
    proc_env.update(BOX_SLEEP_WAIT="1", BOX_SLEEP_POLL="1", **(env or {}))
    try:
        done = subprocess.run(
            ["bash", str(SCRIPT), *args],
            cwd=ROOT,
            env=proc_env,
            capture_output=True,
            text=True,
            check=False,
            timeout=90,
        )
    finally:
        if going:
            going.kill()
            going.wait()
    return Run(done.returncode, done.stdout, done.stderr, log.read_text() if log.exists() else ""), home


@pytest.mark.parametrize("args", RESTART_VERBS, ids=[a[0] for a in RESTART_VERBS])
def test_a_restart_is_refused_while_another_owner_holds_the_box(tmp_path: Path, args: tuple[str, ...]) -> None:
    """box-usecases runs under a lock; a restart by another owner moved the checkout and stack under it."""
    result, home = restart_on_a_fake_box(tmp_path, args, lock="builder-b 600 run")
    assert result.returncode == 2, (result.returncode, result.stdout, result.stderr)
    assert "box ops-ai-box-1 is held by builder-b for " in result.stderr and "; wait or ask the holder" in result.stderr
    assert not [c for c in RESTART_CALLS if c in result.log], result.log
    assert (home / "box" / "lock").read_text().startswith("builder-b "), "the holder's lock was overwritten"


@pytest.mark.parametrize("owner", ["builder-a", "builder-b"])
def test_a_restart_is_refused_while_a_run_is_going_even_when_its_lock_is_stale_or_the_holders_own(
    tmp_path: Path, owner: str
) -> None:
    """A run outlives the session that started it, and the lock goes stale 45 minutes after that session's last renewal,
    so the lock alone let a restart take the box over a live run (runs for PRs #590 and #607 were lost this way)."""
    result, _ = restart_on_a_fake_box(
        tmp_path, ("reset", "ops-ai-box-1"), lock="builder-b 3000 run", run_id="20261214-101010", owner=owner
    )
    assert result.returncode == 2, (result.returncode, result.stdout, result.stderr)
    assert "box ops-ai-box-1 is held by builder-b for run 20261214-101010 since " in result.stderr, result.stderr
    assert "; wait or ask the holder" in result.stderr
    assert not [c for c in RESTART_CALLS if c in result.log], result.log


def test_the_holders_own_hold_does_not_block_its_restart(tmp_path: Path) -> None:
    result, home = restart_on_a_fake_box(tmp_path, ("sleep", "ops-ai-box-1"), lock="builder-a 600 hold")
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert "ops-ai-box-1: cold" in result.stdout
    assert (home / "box" / "lock").read_text().startswith("builder-a "), "the hold was given back"


def test_a_stale_lock_does_not_block_a_restart(tmp_path: Path) -> None:
    """Matches box-lock's own takeover: a lock over 45 minutes old with no run going is nobody's."""
    result, _ = restart_on_a_fake_box(tmp_path, ("stop", "ops-ai-box-1"), lock="builder-b 3000 run")
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert "stale lock of builder-b" in result.stdout and "make -s down" in result.log


HELD_FLAG = {"BOX_LOCK_HELD": "ops-ai-box-1", "BOX_LOCK_KIND": "run"}


def test_an_inherited_held_flag_does_not_skip_the_guard(tmp_path: Path) -> None:
    """A nested call ($0 reset|up|stop) skipped the guard and the lock on BOX_LOCK_HELD, which any shell can inherit."""
    result, home = restart_on_a_fake_box(tmp_path, ("reset", "ops-ai-box-1"), lock="builder-b 600 run", env=HELD_FLAG)
    assert result.returncode == 2, (result.returncode, result.stdout, result.stderr)
    assert "box ops-ai-box-1 is held by builder-b for " in result.stderr and "; wait or ask the holder" in result.stderr
    assert not [c for c in RESTART_CALLS if c in result.log], result.log
    assert (home / "box" / "lock").read_text().startswith("builder-b "), "the holder's lock was overwritten"


def test_an_inherited_held_flag_does_not_stand_in_for_the_lock(tmp_path: Path) -> None:
    """With the flag set and no proof from the box that this owner holds the lock, the restart takes the lock."""
    result, home = restart_on_a_fake_box(tmp_path, ("stop", "ops-ai-box-1"), lock="builder-b 3000 run", env=HELD_FLAG)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert "stale lock of builder-b" in result.stdout, result.stdout
    assert not (home / "box" / "lock").exists(), "the lock this run took was not given back"


def test_walk_is_refused_over_a_live_run_even_when_the_lock_is_stale(tmp_path: Path) -> None:
    """walk took the stale lock, started the side services under the live run, then gave the lock back."""
    result, _ = restart_on_a_fake_box(
        tmp_path, ("walk", "ops-ai-box-1", "/work"), lock="builder-b 3000 run", run_id="20261214-101010"
    )
    assert result.returncode == 2, (result.returncode, result.stdout, result.stderr)
    assert "box ops-ai-box-1 is held by builder-b for run 20261214-101010 since " in result.stderr, result.stderr
    assert "bash -s side" not in result.log, result.log


@pytest.mark.parametrize(
    ("busy", "said"),
    [
        ({"qa_batch": "nightly-1"}, "for qa batch nightly-1 since "),
        ({"usecases_live": True}, "for use cases running since "),
    ],
    ids=["qa-batch-lock", "use-case-processes"],
)
def test_a_restart_is_refused_while_the_qa_batch_or_use_cases_hold_the_box(
    tmp_path: Path, busy: dict[str, object], said: str
) -> None:
    """The guard asks what qa-batch-box.sh `busy` asks; `running` alone misses the qa batch lock."""
    result, _ = restart_on_a_fake_box(tmp_path, ("reset", "ops-ai-box-1"), **busy)  # type: ignore[arg-type]
    assert result.returncode == 2, (result.returncode, result.stdout, result.stderr)
    assert f"box ops-ai-box-1 is held by unknown {said}" in result.stderr, result.stderr
    if "usecases_live" in busy:  # leftovers of a run cut at its limit: the refusal names what clears them
        assert "qa-batch-stop-uc ops-ai-box-1" in result.stderr, result.stderr
    assert not [c for c in RESTART_CALLS if c in result.log], result.log


@pytest.mark.parametrize(
    "answer",
    ["Welcome to the box", "Welcome to the box\nbusy: run 20261214-101010 is running", ""],
    ids=["banner", "banner-then-run", "empty"],
)
def test_a_restart_is_refused_when_the_busy_answer_cannot_be_read(tmp_path: Path, answer: str) -> None:
    """The guard passed on anything that was not a busy line, so a banner or an empty answer let a restart through."""
    result, _ = restart_on_a_fake_box(tmp_path, ("reset", "ops-ai-box-1"), busy_says=answer)
    assert result.returncode == 2, (result.returncode, result.stdout, result.stderr)
    assert "box answered '" in result.stderr and answer.split("\n", maxsplit=1)[0] in result.stderr, result.stderr
    assert not [c for c in RESTART_CALLS if c in result.log], result.log


# ---- the browser a use-case run needs in ~/uc, and the checkout the box scripts are sent from ---------------------

# The Chromium folders two Playwright versions ask for: the box's ~/ops-ai has the older, ~/uc's branch wants the newer.
OLD_BROWSERS = ("chromium-1254", "ffmpeg-1013", "chromium_headless_shell-1254")
NEW_BROWSERS = ("chromium-1255", "ffmpeg-1013", "chromium_headless_shell-1255")

# What the box's commands are: each logs one token per call, named by the folder it ran in. pnpm answers a dry run by
# the folder it is asked from, and an install makes the folders that tree wants, as a real one does.
BOX_SPRITE = """#!/bin/bash
case "$1" in
  list) echo "ops-ai-box-1" ;;
  api) printf 'Calling API\\n{"url":"https://b-x.sprites.app/","status":"warm"}' ;;
  exec)
    while [ "$1" != "--" ]; do shift; done; shift
    box() { HOME="@BOX@" PATH="@TOOLS@:$PATH" "$@"; }
    case "$*" in
      *VERB=take*) echo "box locked by x" ;;
      *VERB=*) echo "exec $*" >>"@LOG@" ;;
      *"worktree add"*|*"bash -s ensure"*|*usecase-test*|*" browser "*|*" browser") box "$@" ;;
      *) echo "exec $*" >>"@LOG@" ;;
    esac ;;
  *) echo "$*" >>"@LOG@" ;;
esac
"""
BOX_MAKE = """#!/bin/sh
tree=$(basename "$PWD")
case " $* " in
  *" health "*)
    echo "make:$tree:health" >>"@CALLS@"
    printf '  platform  8100  ok (200)\\n  worker  -  -  running\\n' ;;
  *" up "*) echo "make:$tree:up" >>"@CALLS@" ;;
  *" install "*) echo "make:$tree:install" >>"@CALLS@" ;;
  *usecase-test*) echo "make:$tree:usecase-test" >>"@CALLS@" ;;
esac
"""
BOX_GIT = '#!/bin/sh\ncase "$*" in *rev-parse*) echo abc1234def5678 ;; esac\nexit 0\n'
BOX_PNPM = """#!/bin/sh
dir=$PWD; prev=
for a in "$@"; do
  case "$prev" in -C|--dir) dir=$a ;; esac
  case "$a" in --dir=*) dir=${a#--dir=} ;; esac
  prev=$a
done
tree=$(basename "$dir")
case "$*" in
  *--dry-run*)
    echo "dryrun:$tree" >>"@CALLS@"
    if [ -f "@WANTS@/fail-$tree" ]; then cat "@WANTS@/fail-$tree" >&2; exit 1; fi
    for n in $(cat "@WANTS@/$tree" 2>/dev/null); do
      echo "browser: x"; echo "  Install location:    @CACHE@/$n"; echo "  Download url: x"
    done ;;
  *install*)
    echo "install:$tree" >>"@CALLS@"
    for n in $(cat "@WANTS@/$tree" 2>/dev/null); do mkdir -p "@CACHE@/$n"; done ;;
esac
"""


def a_box_whose_uc_wants_a_newer_browser(
    tmp_path: Path, dry_run_error: str = ""
) -> tuple[dict[str, str], Path, Path, Path]:
    """A fake box in a folder of its own: ~/ops-ai wants OLD_BROWSERS and the cache holds them; ~/uc, where the branch
    is checked out, wants NEW_BROWSERS, which the cache lacks. Its sprite runs on the box what the verb sends for the
    checkout, the stack check, the browser and the run itself, and only logs the rest. With `dry_run_error`, a dry run
    from ~/uc fails with that message. The verb runs with a laptop home that is not the box's, so a folder the verb
    expands on the laptop is not the box's ~/uc. Returns the verb's environment, the box's home, the log of each call
    and the log of the other execs."""
    box, laptop, tools, bin_dir = tmp_path / "box-home", tmp_path / "laptop", tmp_path / "box-tools", tmp_path / "bin"
    wants, cache = tmp_path / "wants", tmp_path / "box-home" / ".cache" / "ms-playwright"
    calls, log = tmp_path / "calls", tmp_path / "log"
    for d in (box / "ops-ai", box / "uc", box / "box", laptop, tools, bin_dir, wants, cache):
        d.mkdir(parents=True)
    (box / "uc" / ".git").write_text("gitdir: elsewhere\n")
    (wants / "ops-ai").write_text(" ".join(OLD_BROWSERS))
    (wants / "uc").write_text(" ".join(NEW_BROWSERS))
    for name in OLD_BROWSERS:
        (cache / name).mkdir()
    if dry_run_error:
        (wants / "fail-uc").write_text(dry_run_error + "\n")
    subs = {"@BOX@": box, "@TOOLS@": tools, "@LOG@": log, "@CALLS@": calls, "@WANTS@": wants, "@CACHE@": cache}
    for where, name, template in (
        (bin_dir, "sprite", BOX_SPRITE),
        (tools, "make", BOX_MAKE),
        (tools, "git", BOX_GIT),
        (tools, "pnpm", BOX_PNPM),
    ):
        body = template
        for token, value in subs.items():
            body = body.replace(token, str(value))
        (where / name).write_text(body)
        (where / name).chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "SPRITE_ORG": "chanl",
        "OWNER": "qa",
        "HOME": str(laptop),
        "BOX_STALE_OK": "1",
        "BOX_RUN_TRIES": "1",
        "BOX_RUN_BACKOFF": "0",
        "BOX_STACK_SETTLE": "0",
    }
    return env, box, calls, log


def run_usecases_on(env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    args = ["bash", str(SCRIPT), "usecases", "ops-ai-box-1", "develop", "uc-984", "api"]
    return subprocess.run(args, cwd=ROOT, env=env, capture_output=True, text=True, check=False)


def calls_made(calls: Path) -> list[str]:
    return calls.read_text().split() if calls.exists() else []


def test_a_use_case_run_installs_the_browser_its_branch_wants_in_uc_before_the_first_use_case(tmp_path: Path) -> None:
    """Use cases run in ~/uc, which gets the branch's install and no browser step: a branch that moved Playwright met
    "Executable doesn't exist" at the first screen use case. The step runs from ~/uc (the dry run is answered by the
    folder it is asked from, so a step run in ~/ops-ai finds nothing missing), once, and a second run on the same
    commit installs nothing."""
    env, box, calls, _ = a_box_whose_uc_wants_a_newer_browser(tmp_path)
    run_usecases_on(env)
    wait_for_the_runs_to_end(box)
    first = calls_made(calls)
    order = ["make:uc:install", "dryrun:uc", "install:uc", "make:uc:usecase-test"]
    assert [c for c in first if c in order] == order, first
    wrong_tree = {"dryrun:ops-ai", "install:ops-ai", "make:ops-ai:up"}
    assert not wrong_tree & set(first), first  # no install in the other tree, and the browser call starts no stack
    calls.write_text("")
    time.sleep(1.1)  # a run's id is its start time to the second
    run_usecases_on(env)
    wait_for_the_runs_to_end(box)
    second = calls_made(calls)
    again = ["make:uc:install", "dryrun:uc", "make:uc:usecase-test"]
    assert [c for c in second if c in {*order}] == again, second


def test_a_failed_dry_run_in_uc_stops_the_run_before_any_use_case_and_gives_the_lock_back(tmp_path: Path) -> None:
    """A dry run that could not run looked like a cache with nothing missing, so the run went on to a screen use case
    with no browser. It stops, shows the dry run's own words, starts no use case and no stack, and frees the box."""
    env, _, calls, log = a_box_whose_uc_wants_a_newer_browser(tmp_path, dry_run_error="playwright: cannot find module")
    done = run_usecases_on(env)
    said, made = done.stdout + done.stderr, calls_made(calls)
    assert done.returncode != 0 and "playwright: cannot find module" in said, said
    assert not {"make:uc:usecase-test", "install:uc", "make:ops-ai:up"} & set(made), made
    assert "VERB=release" in log.read_text(), log.read_text()


# The scripts a box command sends from the checkout it was started in (scripts/sprite-lane.sh reads them beside itself).
SENT_SCRIPTS = (
    "sprite-lane.sh",
    "box-lock.sh",
    "qa-batch-box.sh",
    "box-standin-address.sh",
    "box-stack.sh",
    "box-setup.sh",
    "box_gate.py",
    "push_gate.py",
)


def git_in(repo: Path, tmp_path: Path, *args: str) -> str:
    """git in a repository of this test's own: no GIT_ variable from a commit hook, no user configuration."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")} | {"HOME": str(tmp_path)}
    ident = ("-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false")
    done = subprocess.run(["git", "-C", str(repo), *ident, *args], env=env, capture_output=True, text=True, check=True)
    return done.stdout.strip()


def a_checkout_behind_develop(tmp_path: Path, touched: str) -> tuple[Path, str]:
    """A repository holding the box scripts, on a feature branch at its first commit, whose origin has develop one
    commit ahead, a change to `touched`. Returns the repository and the sha of the commit it lacks."""
    origin, repo = tmp_path / "origin.git", tmp_path / "repo"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "develop", str(origin)], check=True)
    (repo / "scripts").mkdir(parents=True)
    (repo / "docs").mkdir()
    (repo / "docs" / "note.md").write_text("one\n")
    for name in SENT_SCRIPTS:
        shutil.copy2(ROOT / "scripts" / name, repo / "scripts" / name)
    git_in(repo, tmp_path, "init", "-q", "-b", "develop")
    git_in(repo, tmp_path, "add", "-A")
    git_in(repo, tmp_path, "commit", "-q", "-m", "base")
    git_in(repo, tmp_path, "remote", "add", "origin", str(origin))
    git_in(repo, tmp_path, "push", "-q", "origin", "develop")
    git_in(repo, tmp_path, "checkout", "-q", "-b", "feat/x")
    git_in(repo, tmp_path, "checkout", "-q", "develop")
    (repo / touched).write_text((repo / touched).read_text() + "\n# changed on develop\n")
    git_in(repo, tmp_path, "commit", "-q", "-am", "develop moves")
    git_in(repo, tmp_path, "push", "-q", "origin", "develop")
    missing = git_in(repo, tmp_path, "rev-parse", "HEAD")
    git_in(repo, tmp_path, "checkout", "-q", "feat/x")
    return repo, missing


def send_from(repo: Path, tmp_path: Path, *args: str, **extra: str) -> tuple[int, str, str]:
    """Runs the box command from `repo`'s own copy of scripts/sprite-lane.sh against a sprite that logs every call and
    knows ops-ai-box-1. Returns the exit code, what it printed and the calls the box got."""
    bin_dir = tmp_path / f"bin-{len(list(tmp_path.glob('bin-*')))}"
    bin_dir.mkdir()
    log = bin_dir / "log"
    (bin_dir / "sprite").write_text(
        "#!/bin/sh\n"
        f'printf "%s\\n" "$*" >> "{log}"\n'
        'case "$1" in\n'
        '  list) printf "ops-ai-box-1   \\n" ;;\n'
        '  api) printf \'Calling API\\n{"url":"https://b-x.sprites.app/","status":"cold"}\' ;;\n'
        '  exec) case "$*" in *"-- busy"*) echo free ;; esac ;;\n'
        "esac\n"
    )
    (bin_dir / "sprite").chmod(0o755)
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") and k != "BOX_STALE_OK"}
    env |= {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "SPRITE_ORG": "chanl",
        "OWNER": "qa",
        "HOME": str(tmp_path),
    }
    env |= extra
    done = subprocess.run(
        ["bash", str(repo / "scripts" / "sprite-lane.sh"), *args],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    return done.returncode, done.stdout + done.stderr, log.read_text() if log.exists() else ""


def test_a_checkout_behind_develop_on_the_box_scripts_is_refused_before_it_touches_the_box(tmp_path: Path) -> None:
    """The box runs the copy of box-setup.sh the checkout it was started from holds. A checkout six days behind sent the
    old browser step, develop's fix never ran, and the box went on to the same red. Each verb that sends the scripts
    stops before any call to the box and names the missing commit; BOX_STALE_OK=1 goes on, a commit of the branch's
    own on the same file is not a missing one, and a develop commit on any other file is not either."""
    other, _ = a_checkout_behind_develop(tmp_path / "docs", "docs/note.md")
    code, said, calls = send_from(other, tmp_path / "docs", "up", "ops-ai-box-1")
    assert code == 0 and calls, (code, said, calls)
    for script in ("box-setup.sh", "box-stack.sh", "sprite-lane.sh"):
        repo, missing = a_checkout_behind_develop(tmp_path / script, f"scripts/{script}")
        code, said, calls = send_from(repo, tmp_path / script, "up", "ops-ai-box-1")
        assert code != 0 and missing[:7] in said and calls == "", (script, code, said, calls)
    here = tmp_path / "verbs"
    repo, missing = a_checkout_behind_develop(here, "scripts/box-setup.sh")
    for args in (
        ("reset", "ops-ai-box-1"),
        ("branch", "ops-ai-box-1", "develop"),
        ("usecases", "ops-ai-box-1", "develop"),
    ):
        code, said, calls = send_from(repo, here, *args)
        assert code != 0 and missing[:7] in said and calls == "", (args, code, said, calls)
    code, said, calls = send_from(repo, here, "up", "ops-ai-box-1", BOX_STALE_OK="1")
    assert code == 0 and calls, (code, said, calls)
    git_in(repo, here, "checkout", "-q", "-B", "feat/y", "origin/develop")
    (repo / "scripts" / "box-setup.sh").write_text(
        (repo / "scripts" / "box-setup.sh").read_text() + "\n# the branch's own\n"
    )
    git_in(repo, here, "commit", "-q", "-am", "the branch edits it")
    code, said, calls = send_from(repo, here, "up", "ops-ai-box-1")
    assert code == 0 and calls, (code, said, calls)


def evidence_box(
    tmp_path: Path, drops_of_second_part: int, cut_short: bool = False, garbled_fetches: int = 0
) -> tuple[dict[str, str], Path]:
    """A sprite CLI whose box holds a packed evidence folder in two parts; the second part's first fetches fail, and
    then its next `garbled_fetches` arrive full length with the wrong bytes."""
    bin_dir, parts, count = tmp_path / "bin", tmp_path / "parts", tmp_path / "fetches"
    bin_dir.mkdir()
    parts.mkdir()
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, body in (
            ("test-results/a/video.webm", b"video-bytes" * 500),
            ("test-results/b/trace.zip", os.urandom(4000)),
        ):
            info = tarfile.TarInfo(name)
            info.size = len(body)
            tar.addfile(info, io.BytesIO(body))
    data = buf.getvalue()
    (parts / "part-aa").write_bytes(data[: len(data) // 2])
    (parts / "part-ab").write_bytes(data[len(data) // 2 :])
    (tmp_path / "garbled-ab").write_bytes(bytes(len(data) - len(data) // 2))
    # The box lists each part with the sha256 of the whole part, so a cut-short part fails the check.
    sums = "".join(f"{hashlib.sha256((parts / n).read_bytes()).hexdigest()}  {n}\\n" for n in ("part-aa", "part-ab"))
    (bin_dir / "sprite").write_text(
        "#!/bin/sh\n"
        'case "$1" in\n'
        '  list) printf "ops-ai-box-1   \\n" ;;\n'
        '  exec) case "$*" in\n'
        '    *"-- busy"*) echo free ;;\n'
        '    *find*) printf "5500 test-results/a/video.webm\\n4000 test-results/b/trace.zip\\n" ;;\n'
        f'    *split*) printf "{sums}" ;;\n'
        "    *) for a; do last=$a; done\n"
        f'       if [ "$last" = part-ab ]; then echo x >> "{count}"; n=$(wc -l < "{count}")\n'
        f'         if [ "$n" -le {drops_of_second_part} ]; then echo "Error: connection closed" >&2; exit 1; fi; fi\n'
        f'       if [ "$last" = part-ab ] && [ "$n" -le {drops_of_second_part + garbled_fetches} ]; then '
        f'cat "{tmp_path}/garbled-ab"; '
        f'elif [ "$last" = part-ab ] && [ -n "{int(cut_short) or ""}" ]; then head -c 50 "{parts}/$last"; '
        f'else cat "{parts}/$last"; fi ;;\n'
        "  esac ;;\n"
        "esac\n"
    )
    (bin_dir / "sprite").chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "SPRITE_ORG": "chanl",
        "OWNER": "builder-a",
        "COPY_RETRY_WAIT": "0",
    }
    return env, count


def copy_evidence(tmp_path: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    cmd = ["bash", str(SCRIPT), "copy-evidence", "ops-ai-box-1", str(tmp_path / "out")]
    return subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True, check=False)


def test_copy_evidence_fetches_a_dropped_part_again_and_unpacks_the_whole_set(tmp_path: Path) -> None:
    """A dropped connection used to lose the whole stream; now only the part in flight is fetched again."""
    env, count = evidence_box(tmp_path, drops_of_second_part=2)
    out = copy_evidence(tmp_path, env)
    assert out.returncode == 0, out.stderr
    assert (tmp_path / "out/test-results/a/video.webm").read_bytes() == b"video-bytes" * 500
    assert len((tmp_path / "out/test-results/b/trace.zip").read_bytes()) == 4000
    assert len(count.read_text().splitlines()) == 3


def test_copy_evidence_fetches_a_part_again_that_arrives_full_length_with_the_wrong_bytes(tmp_path: Path) -> None:
    """A part the connection garbled keeps its length, so only the box's sha256 can tell it from a good one."""
    env, count = evidence_box(tmp_path, drops_of_second_part=0, garbled_fetches=1)
    out = copy_evidence(tmp_path, env)
    assert out.returncode == 0, out.stderr
    assert (tmp_path / "out/test-results/a/video.webm").read_bytes() == b"video-bytes" * 500
    assert len(count.read_text().splitlines()) == 2


def test_copy_evidence_fails_and_names_a_part_that_never_matches_its_sha256(tmp_path: Path) -> None:
    env, _ = evidence_box(tmp_path, drops_of_second_part=0, garbled_fetches=99)
    out = copy_evidence(tmp_path, env)
    assert out.returncode != 0
    assert "could not fetch evidence part part-ab" in out.stderr


def test_copy_evidence_fails_and_names_a_file_that_never_arrives(tmp_path: Path) -> None:
    """box-uc counts a run only when all its evidence came back, so a missed file must fail the copy and be named."""
    env, _ = evidence_box(tmp_path, drops_of_second_part=99)
    out = copy_evidence(tmp_path, env)
    assert out.returncode != 0
    assert "could not fetch evidence part part-ab" in out.stderr
    assert "could not copy test-results/b/trace.zip" in out.stderr


def test_copy_evidence_fails_when_the_archive_arrives_cut_short(tmp_path: Path) -> None:
    """A part that arrives short is not a kept video: the archive check and the size check both refuse it."""
    env, _ = evidence_box(tmp_path, drops_of_second_part=0, cut_short=True)
    out = copy_evidence(tmp_path, env)
    assert out.returncode != 0
    assert "cut short or damaged" in out.stderr
    assert "could not copy test-results/b/trace.zip" in out.stderr
