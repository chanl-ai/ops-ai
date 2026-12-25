"""Every service and the workflow worker in one process, by failure mode: a service started with another service's
key, or with a value cut short where its environment file was read; the worker starting before it is told the
mailboxes are ready, or a service waiting for a go-ahead that is only the worker's; and slow synchronous work in one
service holding up all of them with nothing saying where."""

from __future__ import annotations

import asyncio
import importlib
import io
import json
import time
from pathlib import Path
from typing import Any

from ops_service_kit.logging import captured_logging

# The longest any step may take, so a wait that never ends fails its test instead of hanging the run.
WAIT_S = 10.0
# How long the worker must still be waiting for it to count as held.
STILL_S = 0.2
# How long the loop is held, and after how long of it a line is due.
HELD_S = 0.6
AFTER_S = 0.1
BASE = {"OPS_ENVIRONMENT": "dev", "OPS_MODELS_KEY": "mk_base", "OPS_MODELS_URL": "http://127.0.0.1:1"}
# As the stack writes them: a comment, a blank line, a value that holds quotes and one that holds an equals sign.
FILE = """# {name}
OPS_MODELS_KEY=mk_{name}

OPS_EMBED_ORIGINS=["http://localhost:1"]
OPS_EGRESS_RESOLVE={{"bank.test":"127.0.0.1:1"}}
OPS_{upper}_NOTE=a=b
"""


def one_process() -> Any:
    """The module that starts every service in one process, read when a test runs so each test fails by itself."""
    return importlib.import_module("ops_mono.__main__")


def environment_of(name: str) -> dict[str, str]:
    return {
        **BASE,
        "OPS_MODELS_KEY": f"mk_{name}",
        "OPS_EMBED_ORIGINS": '["http://localhost:1"]',
        "OPS_EGRESS_RESOLVE": '{"bank.test":"127.0.0.1:1"}',
        f"OPS_{name.upper()}_NOTE": "a=b",
    }


def folder_of(tmp_path: Path, names: tuple[str, ...]) -> Path:
    folder = tmp_path / "mono"
    folder.mkdir()
    for name in names:
        (folder / f"{name}.env").write_text(FILE.format(name=name, upper=name.upper()))
    return folder


def lines(stream: io.StringIO) -> list[dict[str, Any]]:
    return [json.loads(line) for line in stream.getvalue().splitlines()]


def test_each_service_gets_the_base_environment_under_its_own_file_and_no_other_services_values(
    tmp_path: Path,
) -> None:
    mono = one_process()
    made = mono.members(folder_of(tmp_path, mono.NAMES), BASE)
    # Seven services and the worker: the runner is a process of its own.
    assert len(mono.NAMES) == 8
    assert [dict(each.environment) for each in made] == [environment_of(name) for name in mono.NAMES]


async def test_the_worker_alone_is_held_and_only_until_its_go_ahead_file_exists(tmp_path: Path) -> None:
    mono = one_process()
    go = tmp_path / "worker.go"
    made = mono.members(folder_of(tmp_path, mono.NAMES), BASE, worker_when=go)
    assert [name for name, each in zip(mono.NAMES, made, strict=True) if each.hold is not None] == ["worker"]
    hold = made[mono.NAMES.index("worker")].hold
    assert hold is not None
    waiting = asyncio.ensure_future(hold())
    try:
        went, _ = await asyncio.wait({waiting}, timeout=STILL_S)
        assert not went, "the worker went ahead before its file existed"
        go.touch()
        await asyncio.wait_for(waiting, WAIT_S)
    finally:
        waiting.cancel()
        await asyncio.gather(waiting, return_exceptions=True)


async def test_synchronous_work_that_holds_the_loop_is_logged_with_where_it_is() -> None:
    mono = one_process()

    def held_by_slow_work() -> None:
        time.sleep(HELD_S)

    with captured_logging("one-process") as out:
        async with mono.watch_loop(after_s=AFTER_S):
            # One turn first, so the watcher has seen the loop turning before it is held.
            await asyncio.sleep(0)
            held_by_slow_work()
    held = [line for line in lines(out) if line["event"] == "loop_held"]
    assert held, out.getvalue()
    first = held[0]
    assert first["level"] == "warning" and AFTER_S <= first["held_s"] <= HELD_S + WAIT_S, first
    assert "held_by_slow_work" in first["at"] and "test_mono.py" in first["at"], first


def test_the_runner_is_never_a_service_of_the_one_process(tmp_path: Path) -> None:
    """The runner executes code a team wrote and holds no key and no database login. Inside the one process its
    sandbox would share memory with every other service's keys and logins, so it is refused by name."""
    mono = one_process()
    assert "runner" not in mono.NAMES, mono.NAMES
    folder = folder_of(tmp_path, ("runner",))
    try:
        mono.members(folder, BASE, names=("runner",))
    except SystemExit as stopped:
        assert "runner" in str(stopped) and "process of its own" in str(stopped), stopped
    else:
        raise AssertionError("the one process took the runner as one of its services")
