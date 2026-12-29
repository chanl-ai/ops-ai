"""docs/usecases/lib/usecase_harness.py `until` with an injected clock and pause: it gives up once the timeout has
passed on that clock, and it returns a value that only shows up on a later look. `first` names a missed lookup."""

from __future__ import annotations

import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "docs" / "usecases" / "lib"))

from usecase_harness import first, until


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def pause(self, seconds: float) -> None:
        self.now += seconds


def test_gives_up_after_the_timeout_without_waiting() -> None:
    clock = FakeClock()
    assert until(lambda: [], 5, clock=clock, pause=clock.pause) is None
    assert 5 <= clock.now < 6


def test_returns_a_value_that_appears_on_a_later_look() -> None:
    clock, looks = FakeClock(), []

    def line() -> list[str]:
        looks.append(clock.now)
        return ["written"] if len(looks) == 4 else []

    assert until(line, 5, clock=clock, pause=clock.pause) == ["written"]
    assert len(looks) == 4


def test_a_missed_lookup_inside_a_stack_says_what_is_missing() -> None:
    @contextmanager
    def stack() -> Iterator[None]:
        first([], "the module holds no place_hold")
        yield

    with pytest.raises(RuntimeError, match=r"^setup: the module holds no place_hold$"), stack():
        pass
    assert first([3, 4], "nothing") == 3
