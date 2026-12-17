"""harness_containers against a fake `docker` on PATH: a start that never returns and containers stuck in Created."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from ops_service_kit import harness_containers

# A dead owner pid; the fake docker lists one running and one Created container owned by it, and logs every call.
FAKE = """#!/bin/sh
echo "$@" >> "$FAKE_LOG"
case "$1" in
  ps) case "$*" in *status=created*) echo "cid-created 999999999";; esac; echo "cid-running 999999999" ;;
  run) exec sleep 30 ;;
esac
"""


@pytest.fixture
def fake_docker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    exe = tmp_path / "docker"
    exe.write_text(FAKE)
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    log = tmp_path / "calls.log"
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_LOG", str(log))
    return log


def test_reap_removes_a_dead_owners_container_stuck_in_created(fake_docker: Path) -> None:
    harness_containers.reap()
    rm = next(line for line in fake_docker.read_text().splitlines() if line.startswith("rm -f"))
    assert "cid-created" in rm and "cid-running" in rm


def test_run_gives_up_on_a_docker_that_never_starts_the_container(fake_docker: Path) -> None:
    done = harness_containers.run(["img"], start_timeout_s=1)
    assert done.returncode != 0 and "Docker" in done.stderr and "did not start" in done.stderr


def test_a_timed_out_start_removes_its_own_half_started_container(fake_docker: Path) -> None:
    harness_containers.run(["img"], start_timeout_s=1)
    calls = fake_docker.read_text().splitlines()
    assert any(c.startswith("ps -aq") and f"{harness_containers.OWNER}={os.getpid()}" in c for c in calls)
    assert any(
        c.startswith("rm -f") and "cid-running" in c
        for c in calls[calls.index(next(c for c in calls if c.startswith("run"))) :]
    )
