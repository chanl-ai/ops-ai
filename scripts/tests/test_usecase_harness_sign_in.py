"""docs/usecases/lib/usecase_harness.py refuses a run whose tools-service signs callers in another way than its
agents-service or worker: the gateway then refuses every approved write, and a use case can pass without it."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "docs" / "usecases" / "lib"))

from usecase_harness import same_sign_in


def test_tools_service_in_another_sign_in_mode_is_refused_in_either_order() -> None:
    # No tools-service in the run: a dev worker beside a platform agents-service sends no acting-for token.
    with same_sign_in("agents-service", "platform"), same_sign_in("the worker", "dev"):
        pass
    with same_sign_in("agents-service", "platform"), same_sign_in("tools-service", "platform"):
        pass
    for first, second in (("tools-service", "the worker"), ("agents-service", "tools-service")):
        with (
            same_sign_in(first, "dev"),
            pytest.raises(SystemExit, match="another sign-in mode"),
            same_sign_in(second, "platform"),
        ):
            pass
