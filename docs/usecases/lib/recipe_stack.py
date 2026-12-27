"""The stack an Example folder (examples/<track>/<slug>) runs against in a use case, and its login.

A folder's setup.py and tests sign in as the sample team's lead with the people's password (OPS_DEMO_PASSWORD, or on a
developer's machine the file `make sample-team` keeps) and reach each service on OPS_<SERVICE>_PORT
(examples/_lib/folder.py). A use case run owns its ports and database, so `recipe_stack()` starts the sample-team stack
there (sample_team_stack.mjs) and sets those variables for as long as the block runs."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import threading
from collections.abc import Generator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import IO

from usecase_harness import ROOT, _start, _stop  # pyright: ignore[reportPrivateUsage]

BRIDGE = Path(__file__).resolve().parent / "sample_team_stack.mjs"


def recipe_env(ready: dict[str, object]) -> dict[str, str]:
    """What an Example folder reads to sign in to the run's stack: the address, each service's port and the people's
    password."""
    ports, password = ready.get("ports"), ready.get("password")
    if not isinstance(ports, dict) or not isinstance(password, str) or not password:
        raise SystemExit("FAIL recipe stack: READY names no ports or no password")
    env = {f"OPS_{name.upper()}_PORT": str(port) for name, port in ports.items()}
    # The admin file names nothing: a step that needs a workspace admin stops with "no workspace admin" and never signs
    # in to the run's stack with the admin of the developer's own (.run/dev-admin.env).
    return env | {"OPS_BASE_URL": "http://127.0.0.1", "OPS_DEMO_PASSWORD": password, "OPS_ADMIN_ENV": os.devnull}


def example_tests(folder: Path) -> subprocess.CompletedProcess[str]:
    """Runs an Example folder's own test file. The folder skips its tests when it cannot sign in, and pytest exits 0
    on a skip, so a run with a skipped test comes back as failed: it proved nothing."""
    argv = [sys.executable, "-m", "pytest", "-v", "-rs", str(folder / "test_example.py")]
    proc = subprocess.run(argv, cwd=ROOT, text=True, capture_output=True, check=False)
    if proc.returncode == 0 and " skipped" in proc.stdout:
        proc.returncode = 1
    return proc


def _ready(out: IO[str]) -> dict[str, object] | None:
    """Relays the stack's own lines (its timings and HOUSE checks) and returns what its READY line holds."""
    for line in out:
        if line.startswith("READY "):
            return json.loads(line[len("READY ") :])
        sys.stdout.write(line)
        sys.stdout.flush()
    return None


def _relay(out: IO[str]) -> None:
    for line in out:
        sys.stdout.write(line)
        sys.stdout.flush()


@contextmanager
def recipe_stack() -> Generator[dict[str, str]]:
    """Starts the sample-team stack on the run's ports and database, gives the Example folders their login through the
    environment (so a setup.py started with subprocess inherits it), and stops the stack and restores the environment
    on the way out. Yields the variables it set."""
    proc = _start(["node", str(BRIDGE)], cwd=ROOT, env=dict(os.environ), stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    assert proc.stdout is not None and proc.stdin is not None
    out = io.TextIOWrapper(proc.stdout, encoding="utf-8", errors="replace")
    before = dict(os.environ)
    try:
        ready = _ready(out)
        if ready is None:
            raise SystemExit(f"FAIL recipe stack: the sample-team stack ended before READY (exit {proc.wait()})")
        env = recipe_env(ready)
        os.environ.update(env)
        relay = threading.Thread(target=_relay, args=(out,), daemon=True)
        relay.start()
        try:
            yield env
        finally:
            proc.stdin.close()
            # The stack stops its services and removes its console copy; whatever outlives that, _stop ends.
            with suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=120)
            relay.join(timeout=10)
    finally:
        os.environ.clear()
        os.environ.update(before)
        _stop(proc)
