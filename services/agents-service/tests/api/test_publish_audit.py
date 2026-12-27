"""Publishing leaves a record, by failure mode: a kind goes live with no entry, or a new kind is added that can; an
entry names the setting that approved it instead of the person who asked, or holds the record's content; a publish asked
for again writes a second entry; a decision that was refused is recorded as if it was made; a web chat serves another
version, or is allowed on another website, with no entry."""

from __future__ import annotations

import ast
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, cast

import pytest
import sqlalchemy as sa
from httpx import AsyncClient, Request, Response

from ops_agents.api import engine_lifecycle
from ops_agents.api.agent_registry import registry
from ops_agents.store.agent_registry import REQUEST_PREFIXES
from ops_agents.store.base import metadata
from ops_agents.store.outbox import agents_outbox
from ops_agents.store.publish_log import WORDS
from ops_agents.store.tenancy import tenant_scope
from tests.api.test_publish_policy import (  # noqa: F401
    _deployment,  # pyright: ignore[reportPrivateUsage]
    _stack,  # pyright: ignore[reportPrivateUsage]
    fresh_modes,  # pyright: ignore[reportUnusedImport]
    set_mode,
)
from tests.api.test_publish_policy_contract import PUBLISHES
from tests.engine.test_lifecycle_rights import BUILDER, TENANT, person

SRC = Path(__file__).resolve().parents[2] / "src" / "ops_agents"
JAMES, MAYA = "james@harborpine.example", "maya@harborpine.example"
REVIEWER = person("maya", "team_ops", "approver")
# Two people whose sign-in gives no email: an entry names each by their id.
NO_EMAIL_BUILDER = person("usr_nia", "team_ops", "builder", email="")
NO_EMAIL_REVIEWER = person("usr_omar", "team_ops", "approver", email="")
CHAT = "Changed web chat Intranet chat"


def _data(r: Response) -> dict[str, Any]:
    assert r.status_code in (200, 201), r.text
    return r.json()["data"]


async def _type(c: AsyncClient, kind: str, source: str) -> Response:
    body = {"id": "vendor_change", "copyOf": {"id": source}, "name": "Vendor change"}
    _data(await c.post(f"/v1/{kind}", json=body, headers=BUILDER))
    return await c.post(f"/v1/{kind}/vendor_change/publish", json={"version": 1}, headers=BUILDER)


Publish = Callable[[AsyncClient], Awaitable[Response]]


async def _case_type(c: AsyncClient) -> Response:
    return await _type(c, "case-types", "complaint")


async def _task_type(c: AsyncClient) -> Response:
    return await _type(c, "task-types", "write_approval")


# Every way a version goes live: the publish routes of the policy's own table, which fails when a new one is missing,
# and the types, which need no review. Each with the entry's kind and name.
SAID = {
    "/v1/agents/{agent_id}/publish-requests": ("agent", "Payee checker"),
    "/v1/workflows/{workflow_id}/publish-requests": ("workflow", "Hold check"),
    "/v1/workflows/definitions/{workflow_id}/publish-requests": ("workflow", "Refund check"),
    "/v1/guardrails/{guardrail_id}/publish-requests": ("guardrail", "No investment advice"),
    "/v1/skills/{skill_id}/publish-requests": ("skill", "Hardship request triage"),
    "/v1/widgets/{widget_id}/publish-requests": ("widget", "Wire limit card"),
    "/v1/graphs/{name}/versions": ("workflow", "Hold check"),
}
KINDS: dict[str, tuple[Publish, str, str]] = {
    **{path: (PUBLISHES[path][1], *said) for path, said in SAID.items()},
    "/v1/case-types/{type_id}/publish": (_case_type, "case_type", "Vendor change"),
    "/v1/task-types/{type_id}/publish": (_task_type, "task_type", "Vendor change"),
}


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


async def test_a_web_chat_change_leaves_one_entry_applied_at_once_or_after_a_review() -> None:
    async for c in _stack(False):
        aid, did = await _deployment(c)
        _data(await c.post(f"/v1/agents/{aid}/publish-requests", json={"version": 2}, headers=BUILDER))

        async def change(
            c: AsyncClient = c, did: str = did, who: dict[str, str] = NO_EMAIL_BUILDER, **body: Any
        ) -> Response:
            return await c.patch(f"/v1/channels/{did}", json=body, headers=who)

        async def written(c: AsyncClient = c) -> list[dict[str, Any]]:
            return [e for e in await entries(c, "publish.published") if e["targetKind"] == "deployment"]

        for version, who in ((2, BUILDER), (2, BUILDER), ("latest", NO_EMAIL_BUILDER)):
            changed = await change(who=who, serves={"kind": "agent", "id": aid, "version": version})
            assert changed.status_code == 200, changed.text
        waits = await change(origins=["https://staff.example"])
        assert waits.status_code == 202, waits.text
        assert len(await written()) == 2, "a change that waits is not made yet"
        rid = waits.json()["data"]["reviewId"]
        decided = await c.post(
            f"/v1/publish-requests/{rid}/decision", json={"decision": "approved"}, headers=NO_EMAIL_REVIEWER
        )
        assert decided.status_code == 200, decided.text

        keys = ("fromVersion", "toVersion", "reviewId", "summary")
        seen = [(e["actor"], *(e["detail"].get(k) for k in keys)) for e in await written()]
        assert seen == [
            (JAMES, 1, 2, None, f"{CHAT}: serves v2 instead of v1"),
            ("usr_nia", 2, "latest", None, f"{CHAT}: serves the latest version instead of v2"),
            ("usr_omar", "latest", "latest", rid, f"{CHAT}: allowed on other websites"),
        ], "never the websites themselves"
        steps = [(e["action"], e["actor"]) for e in await entries(c) if e["detail"]["reviewId"] == rid]
        assert steps[:2] == [("publish.requested", "usr_nia"), ("publish.approved", "usr_omar")], steps
        held = {(e["teamId"], e["targetId"], e["detail"]["name"], *sorted(e["detail"])) for e in await written()}
        fields = ("fromVersion", "name", "reviewId", "summary", "toVersion")
        assert held == {("team_ops", did, "Intranet chat", *fields)}, held


# Makes a version live without an entry: what the install itself ships, which nobody published.
SHIPPED = {
    ("agent_registry.py", "create_if_absent"),
    ("typed_records.py", "ensure_seeds"),
    ("engine_seed.py", "load_seed"),
    ("guardrails.py", "load_seed"),
    ("skills.py", "load_seed"),
    ("service_events.py", "ensure_event_workflows"),
}
# Writes its callers' columns, and they are a workflow's draft, name and status; `point_to` moves its version.
DRAFTS = {("workflow_registry.py", "update")}


# The column that names the version a record serves: a web chat's is its agent's version.
SERVED = {"published_version", "agent_version"}
# The tables with such a column. A write of its caller's columns (`values(**values)`) to one may move it unseen.
SERVING_TABLES = {t.name for t in metadata.tables.values() if SERVED & set(t.c.keys())}


def _moves_live(call: ast.Call, passed: str | None) -> bool:
    """`<table>.update()….values(…)` naming the column of what the record serves, or holding what the function was
    `passed` (its `**` parameter) on a table that has one; a store's `update(…, published_version=…)`; the workflow
    store's `go_live`; or a record created live (`published=True`)."""
    if not isinstance(call.func, ast.Attribute):
        return False
    if call.func.attr == "go_live":
        return True
    if any(k.arg == "published" and getattr(k.value, "value", None) is True for k in call.keywords):
        return True
    inner = {n.attr for n in ast.walk(call.func.value) if isinstance(n, ast.Attribute)}
    tables = {n.id for n in ast.walk(call.func.value) if isinstance(n, ast.Name)}
    whole = {getattr(k.value, "id", None) for k in call.keywords if k.arg is None}
    named = any(k.arg in SERVED for k in call.keywords) or (passed in whole and bool(tables & SERVING_TABLES))
    return named and (call.func.attr == "update" or (call.func.attr == "values" and "update" in inner))


def test_no_code_moves_a_live_version_without_its_entry() -> None:
    """A kind added later goes live through `publish_log`, is in the table above and has its words, or this fails."""
    assert set(PUBLISHES) <= set(KINDS)
    assert {*REQUEST_PREFIXES, engine_lifecycle.KIND, "workflow"} <= set(WORDS)
    bare: list[tuple[str, str]] = []
    for path in SRC.rglob("*.py"):
        for fn in ast.walk(ast.parse(path.read_text())):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            calls = [n for n in ast.walk(fn) if isinstance(n, ast.Call)]
            said = {getattr(n.func, "id", getattr(n.func, "attr", "")) for n in calls}
            recorded = bool(said & {"record_live", "record_live_chat"})
            if any(_moves_live(n, fn.args.kwarg and fn.args.kwarg.arg) for n in calls) and not recorded:
                bare.append((path.name, fn.name))
    assert set(bare) == SHIPPED | DRAFTS, sorted(set(bare) ^ (SHIPPED | DRAFTS))
