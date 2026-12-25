"""`python -m ops_mono <folder>`: every service and the workflow worker in one process."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from pathlib import Path

from ops_service_kit.serve import Member

NAMES = ("models", "platform", "agents", "runner", "tools", "files", "documents", "kb", "worker")


def read_environment(path: Path) -> dict[str, str]:
    """The KEY=VALUE lines of one service's environment file."""
    raise NotImplementedError


def members(
    folder: Path, base: Mapping[str, str], *, worker_when: Path | None = None, names: Sequence[str] = NAMES
) -> list[Member]:
    """One member per name, its environment `base` under `<folder>/<name>.env`."""
    raise NotImplementedError


def watch_loop(*, after_s: float = 2.0) -> AbstractAsyncContextManager[None]:
    """While entered, logs where the loop's thread is whenever the loop has not turned for `after_s`."""
    raise NotImplementedError
