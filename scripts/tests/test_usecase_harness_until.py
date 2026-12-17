"""docs/usecases/lib/usecase_harness.py `until` with an injected clock and pause: it gives up once the timeout has
passed on that clock, and it returns a value that only shows up on a later look."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "docs" / "usecases" / "lib"))

from usecase_harness import until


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
