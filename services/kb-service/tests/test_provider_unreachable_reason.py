"""A written answer that could not be written says why in words a person can act on, by failure mode: a model provider
that cannot be reached read as a model that is slow or as an answer that failed for no reason; a slow provider (its own
timeout, or models-service's) read as an unreachable one; and a model call that does not say how long kb-service will
wait, so models-service retries past it and the reason is lost to kb-service's own timeout."""

from __future__ import annotations

import asyncio
from pathlib import Path

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_service_kit.settings import Settings

from .test_query_answer import ScriptedChat, ask

HEADER = "x-call-deadline-s"


class Refusing(ScriptedChat):
    """models-service's chat route when the provider behind it cannot answer: the first ask is refused for its pinned
    temperature, so the answer is asked twice, and the second is refused with `code` (None: no answer at all)."""

    def __init__(self, status: int, code: str | None) -> None:
        super().__init__()
        self.status, self.code = status, code
        self.left: list[float] = []

    async def answer(self, request: httpx.Request) -> httpx.Response:
        self.left.append(float(request.headers.get(HEADER, "nan")))
        if len(self.left) == 1:
            await asyncio.sleep(0.05)
            return httpx.Response(
                400, json={"error": {"code": "bad_request", "message": "temperature is not supported"}}
            )
        if self.code is None:
            raise httpx.ReadTimeout("no answer", request=request)
        return httpx.Response(self.status, json={"error": {"code": self.code, "message": "refused"}})


@pytest.mark.parametrize(
    ("status", "code", "skipped", "said"),
    [
        (502, "provider_unreachable", "model_unavailable: provider_unreachable", "model provider could not be reached"),
        (504, "provider_timeout", "model_unavailable: provider_timeout", "taking longer than expected"),
        (0, None, "model_unavailable: models_timeout", "taking longer than expected"),
    ],
)
async def test_an_answer_not_written_says_whether_the_provider_was_unreachable_or_slow(
    engine: AsyncEngine, tenant: str, tmp_path: Path, *, status: int, code: str | None, skipped: str, said: str
) -> None:
    chat = Refusing(status, code)
    got = await ask(engine, tenant, tmp_path, chat)
    assert got["shape"] == "chunks" and got["chunks"] and got["answerSkipped"] == skipped, got
    assert said in got["answer"], got["answer"]
    # Each ask tells models-service how long kb-service will still wait, worked out again for the second one.
    first, second = chat.left
    assert 0 < second < first <= Settings().kb_answer_wait_s, chat.left
