"""tools-service's answers as a reading service receives them, by failure mode: a rate limit whose named wait is lost
on the way, so the reader cannot wait as long as the app asked."""

from __future__ import annotations

import httpx

from ops_identity import ServiceClient, dev_service_signer
from ops_sources import ToolReader


async def test_a_rate_limit_answer_carries_the_wait_the_app_named() -> None:
    limited = {
        "code": "RATE_LIMITED",
        "message": "acme.test answered 429: its rate limit was reached.",
        "retryAfterS": 7,
    }

    def gateway(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"success": True, "data": {"ok": False, "output": {"error": limited}}})

    http = httpx.AsyncClient(transport=httpx.MockTransport(gateway), base_url="http://tools")
    reader = ToolReader(ServiceClient(http, dev_service_signer(), "kb", "tools", ["tools:run"]), key_prefix="kbcall")
    answer = await reader.call("local", "team_cards", "desk_list_things", {}, act="kb-sync:src_1")
    assert (answer.ok, answer.code) == (False, "RATE_LIMITED"), answer
    assert getattr(answer, "retry_after_s", None) == 7, answer
