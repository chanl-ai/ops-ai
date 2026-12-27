"""The dev seed opens a database of its own before the service's: a seed that fails must still close it, or its
connections stay open for the life of a process that goes on to start."""

from __future__ import annotations

import pytest

from ops_service_kit.settings import Settings
from ops_tools import __main__ as entry


class Opened:
    def __init__(self) -> None:
        self.disposed = False

    async def dispose(self) -> None:
        self.disposed = True


async def test_a_seed_that_fails_still_closes_the_database_it_opened(monkeypatch: pytest.MonkeyPatch) -> None:
    opened = Opened()

    async def fails(*_: object, **__: object) -> int:
        raise RuntimeError("the seed file names an unknown module")

    def opens(_url: str) -> Opened:
        return opened

    def store(engine: Opened) -> Opened:
        return engine

    monkeypatch.setattr(entry, "open_database", opens)
    monkeypatch.setattr(entry, "ModuleStore", store)
    monkeypatch.setattr(entry, "load", fails)
    with pytest.raises(RuntimeError, match="unknown module"):
        await entry._seed(Settings(), {}, None)  # pyright: ignore[reportPrivateUsage]
    assert opened.disposed
