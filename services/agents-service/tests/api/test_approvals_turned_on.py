"""A chat write asked right after the team turns approvals on holds for its approval, through the real chat routes.

This service keeps tools-service's tool list, which carries each write's answer, for 30 s. A write asked inside that
window must not run on the answer from before the switch. tools-service is a fake that serves the wire rows
(GET /v1/grantable-operations) and changes its answer between two asks; the policy behind the rows is tested there.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import httpx
import pytest
from httpx import AsyncClient
from pydantic import SecretStr

from ops_agents.activities.tool_directory import CatalogTools, OperationRef, ToolsOperations
from ops_agents.store.tenancy import current_tenant
from ops_identity import ServiceClient, dev_service_signer
from ops_service_kit.settings import Settings
from tests.api.test_ask_first_chat import _ask  # pyright: ignore[reportPrivateUsage]
from tests.api.test_write_approval_policy import _client, person  # pyright: ignore[reportPrivateUsage]
from tests.conftest import SEED
from tests.unit.test_tool_directory import Clock, Tools

_CATALOG = CatalogTools.operations


@dataclass
class Team:
    """What tools-service answers for the team right now."""

    asks: bool = False


def _rows(operations: list[OperationRef], *, asks: bool) -> list[dict[str, Any]]:
    """The catalogue as tools-service lists it: request_document waits for a reviewer when the team asks, and runs
    at once when it does not."""
    return [
        {
            "name": o.name,
            "description": o.description,
            "access": o.access,
            "inputSchema": o.input_schema,
            "requiresApproval": asks if o.name == "request_document" else o.requires_approval,
            "moduleId": "mod_desk" if o.name == "request_document" else o.module_id,
            "moduleName": o.module_name,
            **({"answer": "reviewer", "reviewerRole": None} if o.name == "request_document" else {}),
        }
        for o in operations
    ]


@pytest.fixture
async def chat(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[tuple[AsyncClient, Team]]:
    team, tools = Team(), Tools({})
    http = httpx.AsyncClient(transport=httpx.MockTransport(tools.handler), base_url="http://tools")
    service = ServiceClient(http, dev_service_signer(), "agents", "tools", tenant=current_tenant)
    # One directory for the whole test, as the service has one: its kept list is what the second ask reads. The clock
    # never moves, so the list is never old enough to be read again.
    directory = ToolsOperations(service, ttl_s=30, clock=Clock())

    async def operations(self: CatalogTools) -> list[OperationRef]:
        tools.by_tenant[current_tenant()] = _rows(await _CATALOG(self), asks=team.asks)
        return await directory.operations()

    monkeypatch.setattr(CatalogTools, "operations", operations)
    settings = Settings(
        database_url="sqlite+aiosqlite://",
        seed_dir=SEED,
        environment="production",
        auth_mode="platform",
        platform_url="http://platform.invalid",
        review_key=SecretStr("r" * 40),
        secrets_key=SecretStr("ab" * 32),
    )
    async for c in _client(settings, platform=True):
        yield c, team


async def test_a_chat_write_asked_after_approvals_are_turned_on_holds_for_its_approval(
    chat: tuple[AsyncClient, Team],
) -> None:
    client, team = chat
    james = person("usr_james", ["team_ops"], role="approver", policies={"requesterMayDecide": True})
    # No gateway stands behind this chat, so a write that goes out reads "failed"; what matters is that it went out
    # with no approval card drawn.
    _, card, _ = await _ask(client, james)
    assert card is None, "the write should go out while approvals are off"
    team.asks = True
    _, card, _ = await _ask(client, james)
    assert card is not None, "the first write after approvals were turned on went out without asking"
