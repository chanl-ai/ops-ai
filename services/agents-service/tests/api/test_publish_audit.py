"""Publishing leaves a record, by failure mode: an agent or a workflow goes live with no entry; an entry names the
setting that approved it instead of the person who asked, or holds the record's content; a publish asked for again
writes a second entry; a decision that was refused is recorded as if it was made."""

from __future__ import annotations

from typing import Any, cast

import pytest
import sqlalchemy as sa
from httpx import AsyncClient, Request, Response

from ops_agents.api.agent_registry import registry
from ops_agents.store.outbox import agents_outbox
from ops_agents.store.tenancy import tenant_scope
from tests.api.test_publish_policy import (  # noqa: F401
    _stack,  # pyright: ignore[reportPrivateUsage]
    fresh_modes,  # pyright: ignore[reportUnusedImport]
    set_mode,
)
from tests.api.test_publish_policy_contract import PUBLISHES
from tests.engine.test_lifecycle_rights import BUILDER, TENANT, person

JAMES, MAYA = "james@harborpine.example", "maya@harborpine.example"
REVIEWER = person("maya", "team_ops", "approver")


def _data(r: Response) -> dict[str, Any]:
    assert r.status_code in (200, 201), r.text
    return r.json()["data"]


# Every way an agent or a workflow goes live, each with the entry's kind and name.
SAID = {
    "/v1/agents/{agent_id}/publish-requests": ("agent", "Payee checker"),
    "/v1/workflows/{workflow_id}/publish-requests": ("workflow", "Hold check"),
    "/v1/workflows/definitions/{workflow_id}/publish-requests": ("workflow", "Refund check"),
    "/v1/graphs/{name}/versions": ("workflow", "Hold check"),
}
KINDS = {path: (PUBLISHES[path][1], *said) for path, said in SAID.items()}


async def entries(c: AsyncClient, *actions: str) -> list[dict[str, Any]]:
    """The publish entries written so far, oldest first, each with its actor and team."""
    engine = cast(Any, c)._transport.app.state.runtime.db
    async with engine.connect() as conn:
        rows = (await conn.execute(sa.select(agents_outbox).order_by(agents_outbox.c.created_at))).mappings().all()
    found = [{**r["payload"], "actor": r["actor"], "teamId": r["team_id"]} for r in rows]
    return [
        e for e in found if str(e.get("action", "")).startswith("publish.") and (e["action"] in actions or not actions)
    ]


@pytest.mark.parametrize("path", sorted(KINDS))
async def test_a_publish_leaves_one_entry_and_the_same_publish_again_leaves_none(path: str) -> None:
    publish, kind, name = KINDS[path]
    sent: list[Request] = []

    async def keep(request: Request) -> None:
        sent.append(request)

    async for c in _stack(True):
        c.event_hooks["request"] = [keep]
        _data(await publish(c))
        written = await entries(c, "publish.published")
        assert len(written) == 1, written
        entry = written[0]
        assert (entry["actor"], entry["teamId"], entry["targetKind"]) == (JAMES, "team_ops", kind), entry
        detail = entry["detail"]
        assert (detail["name"], detail["fromVersion"], detail["toVersion"]) == (name, None, 1), detail
        assert set(detail) <= {"name", "fromVersion", "toVersion", "reviewId", "summary"}, "never the content"
        assert name in detail["summary"] and "v1" in detail["summary"], detail
        again = Request("POST", sent[-1].url, headers=sent[-1].headers, content=sent[-1].content)
        await c.send(again)
        assert await entries(c, "publish.published") == written


async def test_only_the_decisions_that_were_made_are_recorded() -> None:
    async for c in _stack(False):
        await set_mode(c, "agents", "always")
        agent = _data(await c.post("/v1/agents", json={"name": "Payee checker", "role": "Checks"}, headers=BUILDER))
        aid = agent["id"]

        async def ask(c: AsyncClient = c, aid: str = aid) -> str:
            r = await c.post(f"/v1/agents/{aid}/publish-requests", json={"version": 1}, headers=BUILDER)
            return str(_data(r)["id"])

        async def decide(
            rid: str, who: dict[str, str], decision: str, reason: str | None = None, c: AsyncClient = c
        ) -> int:
            body = {"decision": decision, "reason": reason}
            return (await c.post(f"/v1/publish-requests/{rid}/decision", json=body, headers=who)).status_code

        first = await ask()
        assert await decide(first, BUILDER, "approved") == 403, "their own request"
        assert await decide(first, REVIEWER, "rejected") == 400, "no reason"
        assert await decide(first, REVIEWER, "rejected", "Names no limit") == 200
        assert await decide(first, REVIEWER, "approved") == 409, "already decided"
        assert await decide(await ask(), REVIEWER, "returned", "Add the limit") == 200
        withdrawn = await ask()
        assert (await c.post(f"/v1/publish-requests/{withdrawn}/withdraw", headers=BUILDER)).status_code == 200
        assert await decide(await ask(), REVIEWER, "approved", "Good") == 200

        seen = [(e["action"].removeprefix("publish."), e["actor"], e["detail"].get("reason")) for e in await entries(c)]
        assert seen == [
            ("requested", JAMES, None),
            ("rejected", MAYA, "Names no limit"),
            ("requested", JAMES, None),
            ("returned", MAYA, "Add the limit"),
            ("requested", JAMES, None),
            ("withdrawn", JAMES, None),
            ("requested", JAMES, None),
            ("approved", MAYA, "Good"),
            ("published", MAYA, None),
        ]
        said = {(e["targetKind"], e["targetId"], e["teamId"], e["detail"]["name"]) for e in await entries(c)}
        assert said == {("agent", aid, "team_ops", "Payee checker")}, said


# What a request kept in this service asks for when the record is another service's, or not a version.
BODIES: dict[str, tuple[str, dict[str, Any], str]] = {
    "deployment": ("dep_1", {"deploymentName": "Branch chat"}, "Branch chat"),
    "tool_module": ("mod_1", {"moduleName": "Ledger", "moduleVersion": "2.1.0"}, "Ledger"),
    "egress_host": ("api.ledger.example", {"host": "api.ledger.example", "app": "Ledger"}, "api.ledger.example"),
}


@pytest.mark.parametrize("kind", sorted(BODIES))
async def test_a_request_about_another_services_record_is_in_that_teams_log(kind: str) -> None:
    subject, body, name = BODIES[kind]
    async for c in _stack(True):
        reg = registry(cast(Any, c)._transport.app.state.runtime)
        with tenant_scope(TENANT):
            asked = await reg.open_request(
                kind, subject, 1, note="", by=JAMES, body={**body, "teamId": "team_fraud"}, approved=False
            )
            assert await reg.decide_request(asked.id, "approved", MAYA, None)
        written = await entries(c)
        assert [e["action"] for e in written] == ["publish.requested", "publish.approved"], written
        assert {(e["teamId"], e["targetKind"], e["detail"]["name"]) for e in written} == {("team_fraud", kind, name)}
        assert all(name in e["detail"]["summary"] for e in written), written
