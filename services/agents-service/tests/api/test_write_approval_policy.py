"""The review service applies each operation's write approval policy, by failure mode: the person who
asked approving their own write without Approvals decide in the team, read from the platform token, or refused while
they hold it; the workspace's stepUp policy not asking for a step-up on a write whose operation
asks for none. Who decides is the thread's team: test_approval_in_the_runs_team.py. tools-service's
side (the policy, and OPA counting approvers) is tested there; here the policy is what tools-service would answer."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from typing import Any, cast

import pytest
from httpx import ASGITransport, AsyncClient
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import StaticPool

from ops_agents.api import hitl_facade
from ops_agents.api.app import create_app
from ops_agents.api.tool_access import WritePolicy
from ops_agents.store.base import metadata
from ops_engine.store import metadata as engine_metadata
from ops_identity import Auth, Identity, ServiceAuth, service_verifiers
from ops_identity.testing import TEST_TOKEN_TTL_S
from ops_policy import Ed25519Signer, mint
from ops_service_kit.settings import Settings
from tests.conftest import SEED, FakeGraphModels, fixture_knowledge, scripted_model, sse_events, step_up
from tests.contract import response_checker

PLATFORM = Ed25519Signer.generate("platform-test")
WRITE = 'call request_document {"customerId": "C-1042", "document": "proof of address", "reason": "Moved"}'


def person(
    sub: str,
    teams: list[str],
    *,
    auth_method: str | None = None,
    policies: dict[str, Any] | None = None,
    role: str = "approver",
) -> dict[str, str]:
    """`auth_method="dev"` is a person platform-service signed in with the dev password, as on a dev stack."""
    claims = {
        "sub": sub,
        "email": f"{sub}@harborpine.example",
        "name": sub,
        "kind": "person",
        "security_team": "team_security",
        "aud": ["agents"],
        "tenant_id": "local",
        "team_ids": teams,
        "roles": dict.fromkeys(teams, role),
        **({"auth_method": auth_method} if auth_method else {}),
        **({"policies": policies} if policies is not None else {}),
    }
    return {"Authorization": f"Bearer {mint(claims, PLATFORM, ttl_s=TEST_TOKEN_TTL_S)}", "X-Team-Id": teams[0]}


async def jwks() -> dict[str, Any]:
    return {"keys": [PLATFORM.public_jwk()]}


async def introspect(_key: str) -> dict[str, Any] | None:
    return None


async def _client(settings: Settings, *, platform: bool) -> AsyncIterator[AsyncClient]:
    engine = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    async with engine.begin() as c:
        await c.run_sync(metadata.create_all)
        await c.run_sync(engine_metadata.create_all)
    auth = (
        Auth(
            Identity(audience="agents", jwks=jwks, introspect=introspect, key_cache_s=0),
            ServiceAuth(audience="agents", verifiers=service_verifiers(settings, "agents")),
        )
        if platform
        else None
    )
    app = create_app(
        settings,
        model=scripted_model(),
        engine=engine,
        checkpointer=InMemorySaver(),
        graph_models=FakeGraphModels(),
        auth=auth,
        knowledge=fixture_knowledge(),
    )
    hooks = {"response": [response_checker(app)]}
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test", event_hooks=hooks) as client,
    ):
        app.state.runtime.team_names = _Names()
        yield client


class _Names:
    """Team names as platform-service answers them (team_names.PlatformTeamNames)."""

    async def name(self, team_id: str) -> str | None:
        return {"team_ops": "Operations", "team_fraud": "Fraud Operations"}.get(team_id)


@pytest.fixture
async def production() -> AsyncIterator[AsyncClient]:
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
        yield c


@pytest.fixture
async def dev_platform() -> AsyncIterator[AsyncClient]:
    async for c in _client(Settings(database_url="sqlite+aiosqlite://", seed_dir=SEED), platform=True):
        yield c


def policy() -> Callable[..., Any]:
    async def fake(_rt: Any, _tool: str) -> WritePolicy:
        return WritePolicy("write", 1)

    return fake


async def held(client: AsyncClient, asker: dict[str, str]) -> tuple[str, list[dict[str, Any]], dict[str, Any]]:
    """Asks ag_dispute for a write: the thread, the reply's frames and its approval widget."""
    res = await client.post("/chat/threads", json={"agentId": "ag_dispute", "kbIds": []}, headers=asker)
    assert res.status_code == 201, res.text
    thread = res.json()["data"]["id"]
    sent = await client.post(
        f"/chat/threads/{thread}/messages", json={"content": WRITE}, headers={**asker, "Accept": "text/event-stream"}
    )
    events = sse_events(sent.text)
    widget = next(e["widget"] for e in events if e["type"] == "widget" and e["widget"]["kind"] == "approval")
    return thread, events, widget


async def drafted(client: AsyncClient, asker: dict[str, str]) -> str:
    """Asks ag_dispute for a write and returns the approval widget's action URL."""
    thread, events, widget = await held(client, asker)
    return f"/chat/threads/{thread}/messages/{events[0]['messageId']}/widgets/{widget['id']}/actions"


async def test_an_askers_own_chat_write_waits_for_their_click_and_their_card_offers_approve(
    production: AsyncClient,
) -> None:
    """Every approval is a decision someone clicked: James decides Operations' reviews and the workspace lets an asker
    decide, so the live card offers him Approve, and the write does not run until he clicks it. With the two-person
    rule on, Maya decides it."""
    james = person("usr_james", ["team_ops"], role="admin")
    res = await production.post("/chat/threads", json={"agentId": "ag_dispute", "kbIds": []}, headers=james)
    thread = res.json()["data"]["id"]
    sent = await production.post(
        f"/chat/threads/{thread}/messages", json={"content": WRITE}, headers={**james, "Accept": "text/event-stream"}
    )
    events = sse_events(sent.text)
    card = next(e["widget"] for e in events if e["type"] == "widget" and e["widget"]["kind"] == "approval")
    assert (card["state"], card.get("canDecide")) == ("pending", True), card

    def ran(messages: list[dict[str, Any]]) -> int:
        """The request_document calls that went out; a held one reads awaiting_approval."""
        return sum(
            1
            for m in messages
            for c in cast(list[dict[str, Any]], m.get("toolCalls") or [])
            if c["name"] == "request_document"
            and c["status"] == "success"
            and cast(dict[str, Any], c.get("output") or {}).get("status") != "awaiting_approval"
        )

    read = (await production.get(f"/chat/threads/{thread}", headers=james)).json()["data"]["messages"]
    assert ran(read) == 0, "the write ran before anyone clicked Approve"
    url = f"/chat/threads/{thread}/messages/{events[0]['messageId']}/widgets/{card['id']}/actions"
    clicked = await production.post(url, json={"type": "approve"}, headers=james)
    assert clicked.status_code == 200, clicked.text
    read = (await production.get(f"/chat/threads/{thread}", headers=james)).json()["data"]["messages"]
    assert ran(read) == 1, read

    james, maya = person("usr_james", ["team_ops"]), person("usr_maya", ["team_ops"])
    url = await drafted(production, james)
    own = await production.post(url, json={"type": "approve"}, headers=james)
    assert (own.status_code, own.json()["error"]["code"]) == (403, "own_request"), own.text
    assert (await production.post(url, json={"type": "approve"}, headers=maya)).status_code == 200


async def test_a_chat_write_says_what_approving_does_and_which_team_decides(
    dev_platform: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The showcase run: a write drafted in chat showed an empty "If you approve" card and never said who decides."""
    monkeypatch.setattr(hitl_facade, "policy_of", policy())
    james = person("usr_james", ["team_ops"])
    thread = (await drafted(dev_platform, james)).split("/")[3]
    review = (await dev_platform.get(f"/reviews/{thread}", headers=james)).json()["data"]
    assert (
        review["consequence"] == "Ask a customer to provide a document (receipt, statement, proof of address, ID)."
    ), review
    assert {"label": "Document", "value": "proof of address"} in review["actionFields"], review["actionFields"]
    assert review["decidingTeam"] == {"id": "team_ops", "name": "Operations"}, review


async def test_a_held_write_names_the_team_that_decides_it_as_it_is_sent_and_when_read_again(
    dev_platform: AsyncClient,
) -> None:
    """The operation's template names Card Services, whose people may not decide it: Operations' reviewers do."""
    james = person("usr_james", ["team_ops"])
    thread, events, sent = await held(dev_platform, james)
    message = (await dev_platform.get(f"/chat/threads/{thread}", headers=james)).json()["data"]["messages"][-1]
    read = next(w for w in message["widgets"] if w["id"] == sent["id"])
    assert (sent["waitingOn"], read["waitingOn"]) == ("Operations", "Operations")
    assert "Card Services" not in json.dumps([events, message])


async def test_a_person_signed_in_with_the_dev_password_approves_only_in_the_threads_team(
    dev_platform: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A dev stack signs people in through platform-service with the demo password; they keep their teams, unlike the
    dev header caller, so a Fraud Operations approver does not reach Operations' write, and Operations' does."""
    monkeypatch.setattr(hitl_facade, "policy_of", policy())
    # A viewer does not decide reviews, so their write waits for an approver (builders decide since D59).
    url = await drafted(dev_platform, person("usr_james", ["team_ops"], auth_method="dev", role="viewer"))
    omar = person("usr_omar", ["team_fraud"], auth_method="dev")
    assert (await dev_platform.post(url, json={"type": "approve"}, headers=omar)).status_code == 404
    maya = person("usr_maya", ["team_ops"], auth_method="dev")
    r = await dev_platform.post(url, json={"type": "approve"}, headers=maya)
    assert r.status_code == 200, r.text


async def test_the_workspace_step_up_policy_asks_every_approver_to_step_up() -> None:
    dana = {"X-Dev-User": "dana@harborpine.example"}
    # The dev asker holds every cell, Approvals decide among them, so the step-up policy is what each run tests.
    loose: dict[str, bool] = {}
    async for c in _client(
        Settings(database_url="sqlite+aiosqlite://", seed_dir=SEED, dev_policies=loose), platform=False
    ):
        # The operation asks for no step-up and step-up is off: the dev asker, who passes every role rule, approves
        # their own write with one click.
        own = await c.post(await drafted(c, dana), json={"type": "approve"}, headers=dana)
        assert own.status_code == 200, own.text
    strict = Settings(database_url="sqlite+aiosqlite://", seed_dir=SEED, dev_policies={"stepUp": True, **loose})
    async for c in _client(strict, platform=False):
        url = await drafted(c, dana)
        bare = await c.post(url, json={"type": "approve"}, headers=dana)
        assert (bare.status_code, bare.json()["error"]["code"]) == (422, "step_up_required"), bare.text
        token = await step_up(c, "dana@harborpine.example")
        stepped = await c.post(url, json={"type": "approve", "stepUpToken": token}, headers=dana)
        assert stepped.status_code == 200, stepped.text
