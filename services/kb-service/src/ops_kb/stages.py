"""Where a run's time went: the milliseconds its reading, cleaning, splitting and embedding took, added up over the
run's items and kept with the run's counts, so no table changes; the run's view shows them as its phases."""

from __future__ import annotations

import time
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar

from ops_service_kit.http import JsonValue

#: A run's stages, in the order a document passes through them.
STAGES = ("reading", "cleaning", "splitting", "embedding")
#: What follows a stage's name in the key its milliseconds are kept under in the run's counts.
SUFFIX = "Ms"
# The counts of the run this task is doing; unset outside a run.
_TIMED: ContextVar[dict[str, int] | None] = ContextVar("kb_run_stages", default=None)


def timed(counts: dict[str, int]) -> None:
    """From here on, this task's stages add their time to `counts`. A run is one task, and ends with it."""
    _TIMED.set(counts)


@contextmanager
def stage(name: str) -> Generator[None]:
    """Adds the time the block takes to the run's stage `name`; outside a run it measures nothing."""
    started = time.perf_counter()
    try:
        yield
    finally:
        counts = _TIMED.get()
        if counts is not None:
            key = f"{name}{SUFFIX}"
            counts[key] = counts.get(key, 0) + round((time.perf_counter() - started) * 1000)


def phases(counts: Mapping[str, int]) -> list[JsonValue]:
    """The stages a run timed, in order, as its phases."""
    return [
        {"name": name, "durationMs": counts[f"{name}{SUFFIX}"], "status": "done"}
        for name in STAGES
        if f"{name}{SUFFIX}" in counts
    ]


def without(counts: Mapping[str, int]) -> dict[str, int]:
    """A run's counts as they are shown: what it did to its items, without the stage times."""
    kept = {f"{name}{SUFFIX}" for name in STAGES}
    return {k: v for k, v in counts.items() if k not in kept}
