"""The environment each service gets when the stack runs every service in one process (scripts/stack.sh), by failure
mode: a service handed another service's models-service key, so its model calls are counted and limited as the
other's, or a key at all when its own command gives it none; the one process started on a new stack before the fake
bank has written the certificate tools-service trusts it by, so every call to the bank fails; a restart that notes one
service's migrations while the start runs all seven; and MONO in the environment taken for the mode of a stack that was
started the other way, so a stop finds nothing to stop and says nothing."""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest
from test_stack_stop import free_ports

ROOT = Path(__file__).resolve().parents[2]
# The models-service key each service's own command gives it; None where its command gives none.
KEYS = {
    "models": None,
    "platform": None,
    "agents": "mk_dev_agents",
    "tools": "mk_dev_tools_check",
    "files": None,
    "documents": "mk_dev_extract",
    "kb": "mk_dev_kb",
    "worker": "mk_dev_agents",
}


def test_each_services_environment_file_holds_its_own_models_key_and_no_other_services(tmp_path: Path) -> None:
    # A copy of the script in an empty folder, so the checkout's own .env and run folder are neither read nor written.
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/stack.sh").write_text((ROOT / "scripts/stack.sh").read_text())
    run = tmp_path / "run"
    env = {"PATH": os.environ["PATH"], "HOME": os.environ["HOME"], "OPS_STACK_MONO": "1"}
    env |= {"OPS_RUN_DIR": str(run), "OPS_LOG_DIR": str(tmp_path / "logs")}
    env |= free_ports()
    wrote = subprocess.run(
        ["bash", "scripts/stack.sh", "mono-env"], cwd=tmp_path, env=env, capture_output=True, text=True, check=False
    )
    assert wrote.returncode == 0, wrote.stderr
    files = {path.stem: path.read_text().splitlines() for path in (run / "mono").glob("*.env")}
    keys = {
        name: [line.partition("=")[2] for line in found if line.startswith("OPS_MODELS_KEY=")]
        for name, found in files.items()
    }
    assert keys == {name: [key] if key else [] for name, key in KEYS.items()}


def _scope(tmp_path: Path, service: str, mono: str) -> subprocess.CompletedProcess[str]:
    (tmp_path / "scripts").mkdir(exist_ok=True)
    (tmp_path / "scripts/stack.sh").write_text((ROOT / "scripts/stack.sh").read_text())
    env = {"PATH": os.environ["PATH"], "HOME": os.environ["HOME"], "OPS_STACK_MONO": mono}
    env |= {"OPS_RUN_DIR": str(tmp_path / "run"), "OPS_LOG_DIR": str(tmp_path / "logs")}
    env |= free_ports()
    return subprocess.run(
        ["bash", "scripts/stack.sh", "restart-scope", service],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_restarting_one_service_of_the_one_process_says_in_one_line_that_all_of_them_restart(tmp_path: Path) -> None:
    said = _scope(tmp_path, "agents", mono="1")
    assert said.returncode == 0, said.stderr
    lines = said.stdout.splitlines()
    assert len(lines) == 1, said.stdout
    assert lines[0].startswith("agents: ") and "restarts all of them" in lines[0]
    assert all(f" {name}" in lines[0] for name in KEYS)


def test_a_restart_that_restarts_only_what_was_named_says_nothing_more(tmp_path: Path) -> None:
    # The runner under MONO=1 and any service of a stack of separate processes restart alone.
    for service, mono in (("runner", "1"), ("agents", "0")):
        said = _scope(tmp_path, service, mono=mono)
        assert (said.returncode, said.stdout) == (0, ""), said.stderr


def test_make_restart_of_one_service_asks_what_else_restarts_before_it_stops_anything() -> None:
    # Read, not run: make refuses a stack target inside a test, a dry run included.
    text = (ROOT / "make/dev.mk").read_text()
    recipe = text[text.index("\nrestart:") :].split("\n\n")[0]
    assert "$(STACK) restart-scope $(SVC)" in recipe, recipe
    assert recipe.index("$(STACK) restart-scope $(SVC)") < recipe.index("$(STACK) stop $(SVC)")


def _said(tmp_path: Path, *args: str, **env: str) -> str:
    (tmp_path / "scripts").mkdir(exist_ok=True)
    (tmp_path / "scripts/stack.sh").write_text((ROOT / "scripts/stack.sh").read_text())
    base = {"PATH": os.environ["PATH"], "HOME": os.environ["HOME"]}
    base |= {"OPS_RUN_DIR": str(tmp_path / "run"), "OPS_LOG_DIR": str(tmp_path / "logs")}
    base |= free_ports()  # a stack this machine runs must not answer for the one under test
    done = subprocess.run(
        ["bash", "scripts/stack.sh", *args], cwd=tmp_path, env=base | env, capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, f"stack.sh {' '.join(args)}: {done.stderr}"
    return done.stdout


def _make(tmp_path: Path, run: Path, target: str, recipe: str, mono: str) -> subprocess.CompletedProcess[str]:
    """`target` with `recipe`, added to a copy of the make files, so that make 3.81 (macOS), which has no --eval, runs
    it too. In the copy the mode `up` gives its recipe is the target's: a test may not name `up`."""
    shutil.copytree(ROOT / "make", tmp_path / "make", dirs_exist_ok=True)
    (tmp_path / "scripts").mkdir(exist_ok=True)
    shutil.copy(ROOT / "scripts/stack.sh", tmp_path / "scripts/stack.sh")
    (tmp_path / "Makefile").write_text(f"{(ROOT / 'Makefile').read_text()}\n{target}:\n\t@{recipe}\n")
    text = (ROOT / "make/dev.mk").read_text()
    text = re.sub(r"^up:(?= *(export +)?OPS_STACK_MONO\b)", "as-up:", text, flags=re.M)
    (tmp_path / "make/dev.mk").write_text(text)
    passed = {name: os.environ[name] for name in ("PATH", "HOME", "PYTEST_CURRENT_TEST")}
    ports = [f"{name}={port}" for name, port in free_ports().items()]
    return subprocess.run(
        ["make", "-s", target, f"OPS_RUN_DIR={run}", f"OPS_LOG_DIR={tmp_path}/logs", *ports],
        cwd=tmp_path,
        env=passed | ({"MONO": mono} if mono else {}),
        capture_output=True,
        text=True,
        check=False,
    )


def test_a_restart_migrates_and_notes_every_folder_its_start_migrates(tmp_path: Path) -> None:
    """The start of the one process migrates all seven; a chain migrated with no note is marked unverified for good."""
    folders = {name: f"services/{name}-service" for name in KEYS if name != "worker"}
    for folder in folders.values():
        (tmp_path / folder).mkdir(parents=True)
        (tmp_path / folder / "alembic.ini").touch()
    none = {name: list[str]() for name in ("console", "runner", "fakeai", "fakebank")}
    own = {name: [folder] for name, folder in folders.items()} | {"worker": ["services/agents-service"]}
    for mono, expected in (("1", dict.fromkeys(KEYS, sorted(folders.values())) | none), ("0", own | none)):
        named = {
            name: sorted(_said(tmp_path, "migration-dirs", name, OPS_STACK_MONO=mono).splitlines()) for name in expected
        }
        assert named == expected, f"OPS_STACK_MONO={mono}"
    # Read, not run: make refuses a stack target inside a test, a dry run included.
    text = (ROOT / "make/dev.mk").read_text()
    recipe = text[text.index("\nrestart:") :].split("\n\n")[0]
    assert "$(STACK) migration-dirs $(SVC)" in recipe, recipe
    assert "$(SVC_DIR_$(SVC))" not in recipe and 'case "$(SVC)" in' not in recipe, "a second list of what is migrated"


def test_the_mode_is_the_one_the_stack_was_started_in_whatever_mono_says(tmp_path: Path) -> None:
    # What the run folder holds, MONO in the environment, the .env file, what make pins, and the mode.
    cases = [
        ("platform.pid", "1", "", "", "0"),
        ("worker.pid", "1", "", "", "0"),
        ("platform.pid", "", "MONO=1", "", "0"),
        ("mono.pid", "0", "", "", "1"),
        ("mono.pid", "", "MONO=0", "", "1"),
        ("runner.pid", "1", "", "", "1"),  # the runner is its own process in both modes, so it says nothing
        ("", "1", "", "", "1"),
        ("", "", "MONO=1", "", "1"),
        ("", "", "", "", "0"),
        ("mono.pid", "", "", "0", "0"),
        ("platform.pid", "", "", "1", "1"),
    ]
    told: list[tuple[str, str, str, str, str]] = []
    for number, (started, mono, dotenv, pinned, _) in enumerate(cases):
        stack = tmp_path / str(number)
        (stack / "run").mkdir(parents=True)
        if started:
            (stack / "run" / started).write_text("4242\n")
        (stack / ".env").write_text(f"{dotenv}\n")
        env = {"MONO": mono} if mono else {}
        env |= {"OPS_STACK_MONO": pinned} if pinned else {}
        told.append((started, mono, dotenv, pinned, _said(stack, "mode", **env).strip()))
    assert told == cases


def test_a_make_target_other_than_up_acts_on_the_running_mode_and_keeps_it_when_mono_says_another(
    tmp_path: Path,
) -> None:
    """`make restart SVC=platform` with MONO=1 set, over separate processes, stopped nothing and ended 0. The target
    here stops and then asks the mode, as a restart stops and then starts, over a copy of the make files."""
    process = subprocess.Popen(
        ["bash", "-c", 'exec -a "python -m ops_platform" sleep 60'], cwd=tmp_path, start_new_session=True
    )
    try:
        time.sleep(0.3)
        run = tmp_path / "run"
        run.mkdir()
        (run / "platform.pid").write_text(f"{process.pid}\n")
        (run / "platform.rev").write_text(f"{tmp_path} abc123\n")
        done = _make(tmp_path, run, "stop-then-mode", "$(STACK) stop platform && $(STACK) mode", mono="1")
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.wait(timeout=1)
        said = done.stdout + done.stderr
        assert process.poll() is not None, f"platform still runs after its stop; make said: {said!r}"
        assert (done.returncode, done.stdout.splitlines()[-1:]) == (0, ["0"]), f"the mode was not kept: {said!r}"
    finally:
        process.kill()
        process.wait()


def test_make_up_takes_the_mode_from_mono_and_without_it_keeps_the_running_one(tmp_path: Path) -> None:
    """What the recipe of `up` reads in its environment, through a target that has its value in the copy (_make)."""
    # The service whose pid file the run folder holds, MONO, and the mode `up` hands its recipe.
    cases = [("platform", "1", "1"), ("mono", "0", "0"), ("platform", "", "0"), ("mono", "", "1")]
    given: list[tuple[str, str, str]] = []
    for started, mono, _ in cases:
        run = tmp_path / f"{started}-{mono}"
        run.mkdir()
        (run / f"{started}.pid").write_text("4242\n")
        done = _make(tmp_path, run, "as-up", 'echo "mode=$$OPS_STACK_MONO"', mono)
        assert done.returncode == 0, done.stderr
        given.append((started, mono, done.stdout.strip().removeprefix("mode=")))
    assert given == cases


def test_stopping_one_service_says_first_which_others_stop_with_it(tmp_path: Path) -> None:
    said = _said(tmp_path, "stop-scope", "kb", OPS_STACK_MONO="1")
    assert len(said.splitlines()) == 1, said
    assert set(KEYS) <= set(re.findall(r"[a-z]+", said)), said
    alone = (_said(tmp_path, "stop-scope", svc, OPS_STACK_MONO=mono) for svc, mono in (("runner", "1"), ("kb", "0")))
    assert list(alone) == ["", ""]
    text = (ROOT / "make/service-common.mk").read_text()
    recipe = text[text.index("\nstop:") :].split("\n\n")[0]
    assert "$(STACK) stop-scope $(STACK_SVC)" in recipe, recipe
    assert recipe.index("$(STACK) stop-scope $(STACK_SVC)") < recipe.index("$(STACK) stop $(STACK_SVC)")


# `up` with nothing really started: each start is logged, the one process is given its environment files as a real
# start gives them, and the fake bank writes its certificate a moment after it starts, as it does on a new stack.
STARTS = """
start() {
  local unit
  unit=$(unit_of "$1")
  echo "$unit" >>"$RUN_ABS/starts"
  if [[ "$unit" == mono && ! -d "$MONO_DIR" ]]; then mono_env; fi
  local bank=$RUN_ABS/fake-bank
  if [[ "$1" == fakebank ]]; then mkdir -p "$bank"; (sleep 1; echo cert >"$bank/bank.crt") & fi
  if [[ "$unit" == tools ]]; then egress_ca_env >"$RUN_ABS/tools-ca"; fi
}
listener() { echo 1; }
wait_ready() { :; }
"""


@pytest.mark.parametrize("mono", ["1", "0"])
def test_tools_service_is_started_with_the_fake_banks_certificate_on_a_new_stack(tmp_path: Path, mono: str) -> None:
    script = (ROOT / "scripts/stack.sh").read_text()
    head, found, verbs = script.rpartition('\ncase "${1:-}" in\n')
    assert found
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/stack.sh").write_text(head + STARTS + found + verbs)
    run = tmp_path / "run"
    env = {"PATH": os.environ["PATH"], "HOME": os.environ["HOME"], "OPS_STACK_MONO": mono}
    # Off skips the wait for the fake apps' own certificate; `up` still asks for their start in its place.
    env |= {"OPS_RUN_DIR": str(run), "OPS_LOG_DIR": str(tmp_path / "logs"), "OPS_FAKEAPPS": "off"}
    env |= free_ports()
    done = subprocess.run(
        ["bash", "scripts/stack.sh", "up"], cwd=tmp_path, env=env, capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr
    given = (run / "mono" / "tools.env" if mono == "1" else run / "tools-ca").read_text()
    starts = (run / "starts").read_text().split()
    assert "OPS_EGRESS_CA_FILE=" in given, f"tools-service got no certificate; started in the order {starts}"
    if mono == "0":
        assert starts[:5] == ["fakeai", "models", "fakebank", "fakeapps", "platform"]
    else:
        assert starts[:4] == ["fakeai", "fakebank", "fakeapps", "mono"]


def test_health_says_the_worker_is_held_and_fails_until_it_has_its_go_ahead(tmp_path: Path) -> None:
    """The process is up while the worker waits inside it, so the process alone says nothing about the worker."""
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/stack.sh").write_text((ROOT / "scripts/stack.sh").read_text())
    process = subprocess.Popen(
        ["bash", "-c", 'exec -a "python -m ops_mono" sleep 60'], cwd=tmp_path, start_new_session=True
    )
    try:
        time.sleep(0.3)
        run = tmp_path / "run"
        (run / "mono").mkdir(parents=True)
        (run / "mono.pid").write_text(f"{process.pid}\n")
        (run / "mono.rev").write_text(f"{tmp_path} abc123\n")
        env = {"PATH": os.environ["PATH"], "HOME": os.environ["HOME"], "OPS_STACK_MONO": "1"}
        env |= {"OPS_RUN_DIR": str(run), "OPS_LOG_DIR": str(tmp_path / "logs")}
        env |= free_ports()

        def health() -> tuple[int, str]:
            said = subprocess.run(
                ["bash", "scripts/stack.sh", "health", "worker"],
                cwd=tmp_path,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            row = next(line for line in said.stdout.splitlines() if line.strip().startswith("worker"))
            return said.returncode, row.split()[3]

        assert health() == (1, "held")
        (run / "mono" / "worker.go").touch()
        assert health() == (0, "running")
    finally:
        process.kill()
        process.wait()
