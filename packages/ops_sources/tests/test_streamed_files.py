"""A file tools-service says it streams, when its answer is plain JSON and so carries none of the file's bytes: read as
an item with no content, it would be stored as an empty file in place of the one the system holds."""

from __future__ import annotations

import httpx
import pytest

from ops_identity import ServiceClient, dev_service_signer
from ops_sources import Answer, ToolReader

ITEM = {"id": "manual", "title": "Branch manual", "mime": "application/pdf", "encoding": "stream", "size": 41_943_040}


def answers(request: httpx.Request) -> httpx.Response:
    del request
    return httpx.Response(200, json={"data": {"ok": True, "output": ITEM}})


@pytest.mark.parametrize("way", ["call", "opened"])
async def test_an_item_said_to_be_streamed_that_brings_no_bytes_is_a_failed_fetch(way: str) -> None:
    async with httpx.AsyncClient(transport=httpx.MockTransport(answers), base_url="http://tools") as http:
        reader = ToolReader(
            ServiceClient(http, dev_service_signer(), "kb", "tools", ["tools:run"]), key_prefix="kbcall"
        )
        got: Answer
        if way == "call":
            got = await reader.call("acme", "cards", "get_file", {"id": "manual"}, act="src_1")
        else:
            async with reader.opened("acme", "cards", "get_file", {"id": "manual"}, act="src_1") as got:
                pass
    assert not got.ok, got
    assert got.output is None and got.code and "bytes" in got.message, got
