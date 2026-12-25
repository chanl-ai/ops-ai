"""The knowledge helpers and the upload they add files with, by failure mode, against httpx's mock transport: a file
uploaded from one SDK is not found again from the other because each names the upload by another key; and a list
asked to narrow by template, type or status answers every row."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from ops_ai import OpsAI

BASE = "https://ops.test"
# The key both SDKs give one upload: this name, these bytes, this type and this purpose. The TypeScript suite pins
# the same text, so a change to either side's key shows in one of the two.
ROTA = ("shift-rota.md", b"Night shift starts at 22:00.", "text/markdown", "knowledge_source")
ROTA_KEY = "sdk-697f128f9e7ef80e9507b07799531730"


def client(handler: Any) -> OpsAI:
    return OpsAI(
        api_key="ok_test", base_url=BASE, team="team_a", http=httpx.Client(transport=httpx.MockTransport(handler))
    )


def ok(data: Any) -> httpx.Response:
    return httpx.Response(200, json={"success": True, "data": data})


def test_an_upload_is_named_by_the_key_both_sdks_give_it() -> None:
    seen: list[httpx.Request] = []

    def handler(r: httpx.Request) -> httpx.Response:
        seen.append(r)
        return ok({"file": {"id": "fil_1"}} if r.url.path.endswith("/complete") else {"fileId": "fil_1"})

    name, content, mime, purpose = ROTA
    client(handler).upload(name, content, mime=mime, purpose=purpose)

    assert [r.headers.get("idempotency-key") for r in seen if r.url.path.endswith("/uploads")] == [ROTA_KEY]


@pytest.mark.xfail(
    strict=True,
    raises=TypeError,
    reason="the bases list and the sources list declare no templateId, type or status query parameter",
)
def test_knowledge_list_sends_the_filters_it_is_given() -> None:
    seen: list[httpx.Request] = []

    def handler(r: httpx.Request) -> httpx.Response:
        seen.append(r)
        return ok({"data": [], "pagination": {"page": 1, "hasNext": False}})

    ops = client(handler)
    list(ops.knowledge.list(template_id="tpl_lease_desk"))
    ops.raw.kb.sources_list(type="file", status="paused")  # pyright: ignore[reportCallIssue]

    asked = [(r.url.path, {k: v for k, v in r.url.params.items() if k not in ("page", "pageSize")}) for r in seen]
    assert asked == [
        ("/api/kb/v1/knowledge-bases", {"templateId": "tpl_lease_desk"}),
        ("/api/kb/v1/sources", {"type": "file", "status": "paused"}),
    ]
