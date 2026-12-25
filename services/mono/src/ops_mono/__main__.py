"""`python -m ops_mono <folder> [--worker-when <file>]`: the services and the workflow worker in one process, for a
small install or a development machine. The libraries load once and one event loop serves every port.

Every Python service but the runner: it executes code a team wrote and holds no key and no database login, and here
its sandbox would share a process with every other service's keys and logins. It stays a process of its own (`APART`).

Each service keeps its own port, settings, keys and database login: `<folder>/<name>.env` holds the values its own
process would be started with, read over this process's environment, and the service runs in its own scope
(`ops_service_kit.serve.scope`), so nothing it reads or writes is another's. A service that cannot start ends the
process, and the exit message names it.

One loop also means slow synchronous work in one service holds up all of them; `watch_loop` logs where the loop was
held. Scaling is still one process per service: this start is for fitting in memory, not for load."""

from __future__ import annotations

import argparse
import asyncio
import importlib
import sys
import threading
import time
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from types import FrameType

from ops_service_kit.logging import get_logger
from ops_service_kit.serve import Member, Service, main_all
from ops_service_kit.settings import environment

log = get_logger(__name__)

# The process's own name, on the log lines no service writes.
PROCESS = "ops-mono"
# Each service's entry module, which describes it as `SERVICE`. models-service first: the others call it.
MODULES = {
    "models": "ops_models.__main__",
    "platform": "ops_platform.__main__",
    "agents": "ops_agents.api.__main__",
    "tools": "ops_tools.__main__",
    "files": "ops_files.__main__",
    "documents": "ops_documents.__main__",
    "kb": "ops_kb.__main__",
    "worker": "ops_agents.api.worker",
}
NAMES = tuple(MODULES)
# Entry modules this process never runs, each with the reason: `members` refuses them by name.
APART = {
    "runner": ("ops_runner.__main__", "it executes code a team wrote, beside no other service's keys or logins"),
}
WORKER = "worker"
# How often the worker looks for its go-ahead file.
GO_AHEAD_POLL_S = 0.5
# The frames of the loop's thread a held loop is logged with, innermost first.
FRAMES_SHOWN = 12


def read_environment(path: Path) -> dict[str, str]:
    """The KEY=VALUE lines of one service's environment file. A value is everything after the first `=`, as written:
    no quoting is read, so a JSON value needs none. Blank lines and `#` comments are skipped."""
    values: dict[str, str] = {}
    for line in path.read_text().splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        name, found, value = line.partition("=")
        if found:
            values[name.strip()] = value
    return values


def _when_exists(path: Path) -> Callable[[], Awaitable[None]]:
    async def hold() -> None:
        if not path.exists():  # noqa: ASYNC240 - a file has no event to wait on
            log.info("worker_held", waiting_for=str(path))
        while not path.exists():  # noqa: ASYNC110, ASYNC240 - a file has no event to wait on; one stat per poll
            await asyncio.sleep(GO_AHEAD_POLL_S)

    return hold


def members(
    folder: Path, base: Mapping[str, str], *, worker_when: Path | None = None, names: Sequence[str] = NAMES
) -> list[Member]:
    """One member per name, its environment `base` under `<folder>/<name>.env`. The worker starts once `worker_when`
    exists, when one is named: a stack seeds what the worker reads at its start only after the services answer."""
    made: list[Member] = []
    for name in names:
        if name in APART:
            raise SystemExit(f"{name}: runs as a process of its own, never in this one: {APART[name][1]}")
        file = folder / f"{name}.env"
        if not file.is_file():
            raise SystemExit(f"{name}: no environment file {file}")
        service: Service = importlib.import_module(MODULES[name]).SERVICE
        hold = _when_exists(worker_when) if name == WORKER and worker_when is not None else None
        made.append(Member(service, {**base, **read_environment(file)}, hold))
    return made


def _where(frame: FrameType | None) -> list[str]:
    found: list[str] = []
    while frame is not None and len(found) < FRAMES_SHOWN:
        found.append(f"{frame.f_code.co_filename}:{frame.f_lineno} {frame.f_code.co_name}")
        frame = frame.f_back
    return found


@asynccontextmanager
async def watch_loop(*, after_s: float = 2.0) -> AsyncGenerator[None]:
    """While entered, logs `loop_held` whenever the loop has not turned for `after_s`, and again each time the hold
    has doubled, with where the loop's thread is: every service waits on the one loop, and this names the work that
    held it."""
    loop = asyncio.get_running_loop()
    thread = threading.get_ident()
    every_s = after_s / 4
    turned = [time.monotonic()]
    done = threading.Event()

    def turn() -> None:
        turned[0] = time.monotonic()
        if not done.is_set():
            loop.call_later(every_s, turn)

    def watch() -> None:
        # The turn already reported and the hold it is next reported at: again each time the hold has doubled.
        reported, due = 0.0, after_s
        while not done.wait(every_s):
            last = turned[0]
            held = time.monotonic() - last
            if last != reported:
                reported, due = last, after_s
            if held < due:
                continue
            due = held * 2
            stack = _where(sys._current_frames().get(thread))  # pyright: ignore[reportPrivateUsage]
            log.warning("loop_held", held_s=round(held, 2), at=stack[0] if stack else None, stack=stack)

    turn()
    watcher = threading.Thread(target=watch, name="loop-watch", daemon=True)
    watcher.start()
    try:
        yield
    finally:
        done.set()


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="ops_mono", description=__doc__)
    parser.add_argument("folder", type=Path, help="holds <name>.env for each of: " + ", ".join(NAMES))
    parser.add_argument("--worker-when", type=Path, help="the worker starts once this file exists")
    args = parser.parse_args(argv)
    main_all(PROCESS, members(args.folder, dict(environment()), worker_when=args.worker_when), within=watch_loop)


if __name__ == "__main__":
    main()
