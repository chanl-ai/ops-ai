"""The client reads every page of the team's document types, so a type past the first page is still found by name;
and a 502, 503 or 504 reads as unreachable, so a knowledge sync waits instead of failing the file for good."""

from __future__ import annotations

import httpx
import pytest

from ops_documents_client import DocumentsClient
from ops_documents_client.testing import FakeDocumentsService, FakeType
from ops_identity import ServiceClient, ServiceUnreachable, dev_service_signer

pytestmark = pytest.mark.asyncio


async def test_document_types_reads_every_page() -> None:
    types: list[FakeType] = [
        {"id": f"type_{n}", "name": f"Type {n}", "description": None, "latestVersion": 1} for n in range(3)
    ]
    fake = FakeDocumentsService(types=types, type_page_size=2)
    found = await fake.client().document_types("t_1", "team_ops")
    assert [t["id"] for t in found] == ["type_0", "type_1", "type_2"], found


@pytest.mark.parametrize(
    "refuse",
    [
        (503, "policy_unread", "The team's page picture policy could not be read."),
        # files-service dropped the connection mid-reading: the item waits instead of failing with this text.
        (503, "unavailable", "files did not answer: ConnectError"),
    ],
)
async def test_a_503_reads_as_unreachable_so_the_caller_waits(refuse: tuple[int, str, str]) -> None:
    fake = FakeDocumentsService(refuse=refuse)
    with pytest.raises(ServiceUnreachable):
        await fake.client().reading("t_1", "team_ops", "fil_1", ocr="auto")


@pytest.mark.parametrize("status", [502, 504])
async def test_a_proxys_502_or_504_reads_as_unreachable_so_the_caller_waits(status: int) -> None:
    def gateway(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, content=b"<html>gateway error</html>")

    http = httpx.AsyncClient(transport=httpx.MockTransport(gateway), base_url="http://documents")
    client = DocumentsClient(
        ServiceClient(http, dev_service_signer(), "agents", "documents", ["documents:view", "documents:run"])
    )
    with pytest.raises(ServiceUnreachable):
        await client.reading("t_1", "team_ops", "fil_1", ocr="auto")
