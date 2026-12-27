"""The fake refuses what documents-service refuses: a token that does not hold the route's `documents:<action>`. A fake
that answers every call lets a service claim too few scopes in its tests and be refused only in a deployment."""

from __future__ import annotations

import httpx
import pytest

from ops_documents_client import DocumentsClient, DocumentsRefused
from ops_documents_client.testing import FakeDocumentsService
from ops_identity import ServiceClient, dev_service_signer

pytestmark = pytest.mark.asyncio


def _client_holding(fake: FakeDocumentsService, scopes: list[str]) -> DocumentsClient:
    http = httpx.AsyncClient(transport=httpx.MockTransport(fake.handle), base_url="http://documents")
    return DocumentsClient(ServiceClient(http, dev_service_signer(), "agents", "documents", scopes))


async def test_a_run_call_with_only_documents_view_is_refused() -> None:
    fake = FakeDocumentsService(pages={"fil_1": ["Invoice 114"]})
    with pytest.raises(DocumentsRefused) as refused:
        await _client_holding(fake, ["documents:view"]).reading("t_1", "team_ops", "fil_1")
    assert (refused.value.status, refused.value.code) == (403, "scope_required"), refused.value
