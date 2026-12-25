"""The environment each service gets when the stack runs every service in one process (scripts/stack.sh), by failure
mode: a service handed another service's models-service key, so its model calls are counted and limited as the
other's, or a key at all when its own command gives it none; and the one process started on a new stack before the
fake bank has written the certificate tools-service trusts it by, so every call to the bank fails."""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

import pytest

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
    env |= {"OPS_RUN_DIR": str(run), "OPS_LOG_DIR": str(tmp_path / "logs")}
    done = subprocess.run(
        ["bash", "scripts/stack.sh", "up"], cwd=tmp_path, env=env, capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr
    given = (run / "mono" / "tools.env" if mono == "1" else run / "tools-ca").read_text()
    starts = (run / "starts").read_text().split()
    assert "OPS_EGRESS_CA_FILE=" in given, f"tools-service got no certificate; started in the order {starts}"
    if mono == "0":
        assert starts[:4] == ["fakeai", "models", "fakebank", "platform"]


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
