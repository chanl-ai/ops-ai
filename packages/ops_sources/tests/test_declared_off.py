"""The kinds of apps that are off are an extra in Add source: tools-service not answering for them costs those rows
alone."""

from __future__ import annotations

import asyncio
from typing import Any

from ops_identity import ServiceCallError, ServiceUnreachable
from ops_sources import ToolReader


class Failing:
    def __init__(self, error: Exception) -> None:
        self.error = error

    async def get(self, path: str, **_: Any) -> Any:
        raise self.error


def test_an_off_route_that_is_missing_failing_or_unreachable_answers_no_off_kinds() -> None:
    errors: list[Exception] = [
        ServiceCallError(404, "Not Found", code="not_found"),
        ServiceCallError(503, "Unavailable", code="unavailable"),
        ServiceUnreachable("tools-service did not answer."),
    ]
    for error in errors:
        reader = ToolReader(Failing(error), key_prefix="kb")  # type: ignore[arg-type]
        assert asyncio.run(reader.declared_off("t_1", "team_ops", {})) == [], error
