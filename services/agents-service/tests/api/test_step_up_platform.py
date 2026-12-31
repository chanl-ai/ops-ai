"""Step-up under platform sign-in, by failure mode: a step-up platform-service issued for the deciding person is
accepted; one for someone else, an expired or stale one, a session token presented as a step-up, and one under a key the
shared Auth does not hold are each refused with the reason the console shows. The app built for platform sign-in has no
development step-up routes and takes no step-up this service signed."""

from __future__ import annotations

import base64
import time
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any, cast

import pytest
from httpx import AsyncClient, Response

from ops_agents.api.auth import require_step_up, step_up_ref, step_up_signer
from ops_agents.api.deps import Runtime
from ops_agents.store.tenancy import tenant_scope
from ops_identity import Auth, Identity, ServiceAuth, service_verifiers
from ops_identity.jwks import JwksCache
from ops_identity.testing import TEST_TOKEN_TTL_S
from ops_policy import Ed25519Signer, mint, mint_step_up
from ops_service_kit.errors import StepUpRequired
from ops_service_kit.settings import Settings
from tests.api.test_chat import new_thread, send
from tests.conftest import SEED, FakeGraphModels, empty_engine, sse_events, started

PLATFORM = Ed25519Signer.generate("platform-test")
MAYA = "m.okafor@harborpine.example"


def platform_step_up(email: str, *, now: float | None = None, ttl_s: int = 300, **extra: Any) -> str:
    """What platform-service's POST /v1/auth/step-up mints (ops_platform.auth.Auth.step_up)."""
    claims: dict[str, Any] = {
        "sub": "usr_approver",
        "sid": "ses_1",
        "email": email,
        "tenant_id": "local",
        "kind": "step_up",
        "typ": "step_up",
        "aud": ["platform", "agents"],
    }
    return mint(claims | extra, PLATFORM, ttl_s=ttl_s, now=now)


async def runtime(signer: Ed25519Signer = PLATFORM) -> Runtime:
    """A Runtime holding the key set as the shared Auth caches it after the caller's own token was verified."""

    async def jwks() -> dict[str, Any]:
        return {"keys": [signer.public_jwk()]}

    keys = JwksCache(jwks, "agents")
    assert await keys.verifier(signer.kid) is not None
    return cast(Runtime, SimpleNamespace(settings=Settings(database_url="sqlite+aiosqlite://"), platform_keys=keys))


@pytest.fixture(autouse=True)
def local_tenant():
    with tenant_scope("local"):
        yield


async def test_a_platform_step_up_for_the_deciding_person_is_accepted() -> None:
    rt = await runtime()
    require_step_up(rt, MAYA, platform_step_up(MAYA))


async def test_this_services_own_step_up_is_still_accepted() -> None:
    rt = await runtime()
    require_step_up(rt, MAYA, mint_step_up(MAYA, step_up_signer(rt)))


async def test_a_platform_step_up_for_someone_else_is_refused() -> None:
    rt = await runtime()
    with pytest.raises(StepUpRequired, match="someone else"):
        require_step_up(rt, MAYA, platform_step_up("n.petrov@harborpine.example"))


async def test_a_platform_step_up_from_another_tenant_is_refused() -> None:
    rt = await runtime()
    with pytest.raises(StepUpRequired, match="someone else"):
        require_step_up(rt, MAYA, platform_step_up(MAYA, tenant_id="other"))


async def test_an_expired_or_stale_platform_step_up_is_refused() -> None:
    rt = await runtime()
    with pytest.raises(StepUpRequired, match="expired"):
        require_step_up(rt, MAYA, platform_step_up(MAYA, now=time.time() - 301))
    with pytest.raises(StepUpRequired, match="older than 5 minutes"):
        require_step_up(rt, MAYA, platform_step_up(MAYA, now=time.time() - 301, ttl_s=3600))


async def test_a_platform_session_token_is_not_a_step_up() -> None:
    rt = await runtime()
    session = mint(
        {"sub": "usr_approver", "email": MAYA, "tenant_id": "local", "kind": "person", "aud": ["agents"]},
        PLATFORM,
        ttl_s=900,
    )
    with pytest.raises(StepUpRequired, match="not a step-up"):
        require_step_up(rt, MAYA, session)


async def test_a_step_up_under_a_key_the_service_does_not_hold_is_refused() -> None:
    rt = await runtime(Ed25519Signer.generate("platform-other"))
    with pytest.raises(StepUpRequired, match="not issued by the identity service"):
        require_step_up(rt, MAYA, platform_step_up(MAYA))
    with pytest.raises(StepUpRequired, match="not issued by the identity service"):
        require_step_up(
            cast(Runtime, SimpleNamespace(settings=rt.settings, platform_keys=None)), MAYA, platform_step_up(MAYA)
        )


async def approval_widget(client: AsyncClient, content: str) -> tuple[str, str, dict[str, Any]]:
    thread = await new_thread(client)
    _, events = await send(client, thread["id"], {"content": content})
    widget = next(e["widget"] for e in events if e["type"] == "widget" and e["widget"]["kind"] == "approval")
    url = f"/chat/threads/{thread['id']}/messages/{events[0]['messageId']}/widgets/{widget['id']}/actions"
    return thread["id"], url, widget


async def test_a_decision_that_needed_no_step_up_records_none(client: AsyncClient) -> None:
    tid, url, _ = await approval_widget(client, "Place a 24-hour hold on wire W-88213")
    rejected = await client.post(url, json={"type": "reject", "reason": "Not this one."})
    assert rejected.status_code == 200, rejected.text
    review = (await client.get(f"/reviews/{tid}")).json()["data"]
    assert review["status"] == "rejected" and review["stepUpRef"] is None


async def sign_in_keys() -> dict[str, Any]:
    return {"keys": [PLATFORM.public_jwk()]}


async def no_api_key(_key: str) -> dict[str, Any] | None:
    return None


def session(email: str, role: str) -> dict[str, str]:
    claims = {
        "sub": f"usr_{email.split('@', maxsplit=1)[0]}",
        "email": email,
        "name": email,
        "kind": "person",
        "security_team": "team_security",
        "aud": ["agents"],
        "tenant_id": "local",
        "team_ids": ["team_ops"],
        "roles": {"team_ops": role},
    }
    return {"Authorization": f"Bearer {mint(claims, PLATFORM, ttl_s=TEST_TOKEN_TTL_S)}", "X-Team-Id": "team_ops"}


@pytest.fixture
async def deployed(database_url: str) -> AsyncIterator[tuple[AsyncClient, Runtime]]:
    """The app as an install runs it: platform sign-in in its settings and in its Auth, with no development caller."""
    settings = Settings(database_url=database_url, seed_dir=SEED, auth_mode="platform")
    auth = Auth(
        Identity(audience="agents", jwks=sign_in_keys, introspect=no_api_key, key_cache_s=0),
        ServiceAuth(audience="agents", verifiers=service_verifiers(settings, "agents")),
    )
    async with (
        empty_engine(database_url) as engine,
        started(engine, settings, FakeGraphModels(), auth=auth) as (app, c),
    ):
        yield c, app.state.runtime


async def test_a_deployed_install_has_no_development_step_up_routes(deployed: tuple[AsyncClient, Runtime]) -> None:
    client, _ = deployed
    who = session(MAYA, "admin")
    password = await client.post("/v1/auth/step-up", json={"password": "northfield-demo"}, headers=who)
    code = base64.b64encode(MAYA.encode()).decode()
    sso = await client.post("/v1/auth/step-up/sso", json={"code": code}, headers=who)
    assert (password.status_code, sso.status_code) == (404, 404)


async def held_for_step_up(client: AsyncClient, rt: Runtime, monkeypatch: pytest.MonkeyPatch) -> str:
    """A thread waiting on a hold whose operation asks for a step-up itself; nothing else about the approval does."""
    held = rt.catalog.tool("place_wire_hold")
    assert held is not None
    monkeypatch.setitem(held.__dict__, "step_up", True)
    requester = session("j.richardson@harborpine.example", "builder")
    made = await client.post("/chat/threads", json={"agentId": "ag_fraud", "kbIds": []}, headers=requester)
    assert made.status_code == 201, made.text
    tid = made.json()["data"]["id"]
    sent = await client.post(
        f"/chat/threads/{tid}/messages",
        json={"content": "Place a 24-hour hold on wire W-88213"},
        headers={**requester, "Accept": "text/event-stream"},
    )
    assert any(e["type"] == "widget" and e["widget"].get("stepUp") for e in sse_events(sent.text)), sent.text
    return tid


async def test_the_approvals_route_asks_for_the_step_up_a_tool_is_set_to_ask_for(
    deployed: tuple[AsyncClient, Runtime], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, rt = deployed
    url = f"/v1/threads/{await held_for_step_up(client, rt, monkeypatch)}/approvals"
    approver = session(MAYA, "admin")

    without = await client.post(url, json={}, headers=approver)
    assert without.status_code == 422 and without.json()["error"]["code"] == "step_up_required", without.text
    another = await client.post(
        url, json={"stepUpToken": platform_step_up("n.petrov@harborpine.example")}, headers=approver
    )
    assert another.status_code == 422 and "someone else" in another.json()["error"]["message"], another.text
    # The same person and call with her own step-up, so the refusals above are about the token alone.
    own = await client.post(url, json={"stepUpToken": platform_step_up(MAYA)}, headers=approver)
    assert own.status_code == 200 and own.json()["data"]["approvers"] == [MAYA], own.text


async def test_a_deployed_install_takes_only_platform_services_step_up(
    deployed: tuple[AsyncClient, Runtime], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, rt = deployed
    tid = await held_for_step_up(client, rt, monkeypatch)
    approver = session(MAYA, "admin")

    async def approve(token: str) -> Response:
        body = {"decision": "approved", "stepUpToken": token}
        return await client.post(f"/reviews/{tid}/decision", json=body, headers=approver)

    refused = await approve(mint_step_up(MAYA, step_up_signer(rt)))
    assert refused.status_code == 422, refused.text
    assert (await client.get(f"/reviews/{tid}", headers=approver)).json()["data"]["status"] == "pending"
    # The same person and case with platform-service's step-up, so the refusal above is about the token alone.
    token = platform_step_up(MAYA)
    accepted = await approve(token)
    assert accepted.status_code == 200, accepted.text
    decided = accepted.json()["data"]
    assert (decided["status"], decided["stepUpRef"]) == ("approved", step_up_ref(token))
    assert token not in decided["stepUpRef"]
