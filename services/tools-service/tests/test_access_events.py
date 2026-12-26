"""A workflow's request for a module's operations is reported as a service event, by failure mode: the request
saved with no event, so no run ever asks anyone; an event for the wrong team or with no asker, so the wrong people
decide or the requester rule has nobody to refuse; an event left behind by a request that was refused; and the relay
sending it somewhere agents-service does not read it."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_tools.store.modules import ModuleStore, module_operations, service_outbox, tool_modules
from ops_tools.store.relay import tools_relay

from .conftest import setup_tx
from .service_clients import claims, fake_service
from .test_module_roles import ACCESS, MODULES
from .test_review_decisions import signed_in  # noqa: F401  # pyright: ignore[reportUnusedImport]


async def _events(engine: AsyncEngine, tenant: str) -> list[dict[str, Any]]:
    async with setup_tx(engine, tenant, "team_ops") as c:
        # The access events only: loading the seed reports each module to the catalogue copy (`tool.` events).
        o = service_outbox.c
        q = sa.select(service_outbox).where(o.tenant_id == tenant, o.name.not_like("tool.%")).order_by(o.created_at)
        return [dict(r) for r in (await c.execute(q)).mappings()]


async def test_a_request_writes_its_event_for_the_deciding_team_and_the_asker(
    signed_in: tuple[httpx.AsyncClient, dict[str, dict[str, str]]],  # noqa: F811
    engine: AsyncEngine,
    tenant: str,
) -> None:
    c, people = signed_in
    r = await c.post(f"{MODULES}/mod_core_banking/approvals", json=ACCESS, headers=people["james"])
    assert r.status_code == 201, r.text
    approval = r.json()["data"]
    assert approval["reviewId"] == f"tool_access.requested:{approval['id']}"
    [event] = await _events(engine, tenant)
    assert (event["name"], event["event_key"], event["team_id"]) == (
        "tool_access.requested",
        approval["id"],
        approval["deciderTeam"],
    )
    p = event["payload"]
    # The run lives in the deciding team, where the asker may hold nothing: they are named for the requester rule only.
    assert (event["actor"], p["requestedByEmail"]) == (None, "james@bank.example")
    assert (p["moduleId"], p["approvalId"], p["workflowId"], p["operations"]) == (
        "mod_core_banking",
        approval["id"],
        ACCESS["workflowId"],
        ACCESS["operations"],
    )


async def test_a_refused_request_leaves_no_event(
    signed_in: tuple[httpx.AsyncClient, dict[str, dict[str, str]]],  # noqa: F811
    engine: AsyncEngine,
    tenant: str,
) -> None:
    c, people = signed_in
    assert (await c.post(f"{MODULES}/mod_core_banking/approvals", json=ACCESS, headers=people["james"])).is_success
    again = await c.post(f"{MODULES}/mod_core_banking/approvals", json=ACCESS, headers=people["james"])
    assert again.status_code == 409, again.text
    assert len(await _events(engine, tenant)) == 1


async def test_revoking_an_open_request_reports_it_so_its_task_closes(
    signed_in: tuple[httpx.AsyncClient, dict[str, dict[str, str]]],  # noqa: F811
    engine: AsyncEngine,
    tenant: str,
) -> None:
    c, people = signed_in
    url = f"{MODULES}/mod_core_banking"
    asked = (await c.post(f"{url}/approvals", json=ACCESS, headers=people["james"])).json()["data"]
    seeded = (await c.get(url, headers=people["maya"])).json()["data"]["approvals"]
    granted = next(a["id"] for a in seeded if a["status"] == "approved")
    body = {"ids": [asked["id"], granted], "reason": "No longer needed"}
    r = await c.post(f"{url}/approvals/revoke", json=body, headers=people["maya"])
    assert r.status_code == 200 and r.json()["data"]["updated"] == body["ids"], r.text
    # Only the open request has a task waiting; a grant already decided has none.
    revoked = [e for e in await _events(engine, tenant) if e["name"] == "tool_access.revoked"]
    assert [(e["event_key"], e["team_id"], e["actor"]) for e in revoked] == [
        (asked["id"], asked["deciderTeam"], None)
    ], revoked


async def test_the_relay_posts_each_event_to_agents_service_for_its_tenant_and_team(engine: AsyncEngine) -> None:
    got: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        c = claims(request)
        got.append(
            {"path": request.url.path, "tenant": c["tenant_id"], "team": c["team_id"], "scopes": c.get("scopes")}
        )
        got[-1]["body"] = json.loads(request.content)
        return httpx.Response(202, json={"success": True, "data": {"status": "started"}})

    body = {"name": "tool_access.requested", "key": "apr_1", "teamId": "team_ops", "payload": {"approvalId": "apr_1"}}
    await tools_relay(engine, fake_service(handler, "agents", ["events:emit"])).send(
        {"tenantId": "local", "body": body}
    )
    assert got == [
        {"path": "/v1/events", "tenant": "local", "team": "team_ops", "scopes": ["events:emit"], "body": body}
    ], got


async def test_a_request_for_a_module_no_team_owns_is_refused_plainly(
    signed_in: tuple[httpx.AsyncClient, dict[str, dict[str, str]]],  # noqa: F811
    engine: AsyncEngine,
    tenant: str,
) -> None:
    """A workspace-level module (the platform's tools) serves every team's runs with no grant, and no team
    would decide a request for it: the asker is told so, not answered 500."""
    c, people = signed_in
    m, o = tool_modules, module_operations
    async with engine.connect() as conn:
        q = sa.select(m.c.id, o.c.name).join(o, (o.c.module_id == m.c.id) & (o.c.tenant_id == m.c.tenant_id))
        found = (await conn.execute(q.where(m.c.tenant_id == tenant, m.c.team_id.is_(None)))).first()
    assert found is not None, "the seed holds a module no team owns"
    module, operation = found
    body = ACCESS | {"operations": [operation]}
    r = await c.post(f"{MODULES}/{module}/approvals", json=body, headers=people["james"])
    assert r.status_code == 422, r.text
    assert "belongs to no team" in r.json()["error"]["message"], r.text
    assert await _events(engine, tenant) == []


class TestRemovalOnBothDatabases:
    """A removal and the requests around it, on PostgreSQL and SQL Server (conftest.database_url)."""

    @pytest.fixture
    def engine(self, both_engine: AsyncEngine) -> AsyncEngine:
        return both_engine

    @pytest.mark.parametrize("how", ["one", "several"])
    async def test_removing_a_module_reports_its_open_requests_as_revoked(
        self,
        signed_in: tuple[httpx.AsyncClient, dict[str, dict[str, str]]],  # noqa: F811
        engine: AsyncEngine,
        tenant: str,
        how: str,
    ) -> None:
        c, people = signed_in
        url = f"{MODULES}/mod_core_banking"
        asked = (await c.post(f"{url}/approvals", json=ACCESS, headers=people["james"])).json()["data"]
        seeded = (await c.get(url, headers=people["maya"])).json()["data"]["approvals"]
        body = {"ids": [a["id"] for a in seeded if a["status"] == "approved"], "reason": "Module is being removed"}
        assert (await c.post(f"{url}/approvals/revoke", json=body, headers=people["maya"])).is_success
        if how == "one":
            r = await c.delete(url, headers=people["james"])
        else:
            r = await c.post(f"{MODULES}/bulk-delete", json={"ids": ["mod_core_banking"]}, headers=people["james"])
        assert r.is_success, r.text
        assert (await c.get(url, headers=people["james"])).status_code == 404, r.text
        revoked = [e for e in await _events(engine, tenant) if e["name"] == "tool_access.revoked"]
        assert [(e["event_key"], e["team_id"]) for e in revoked] == [(asked["id"], asked["deciderTeam"])], revoked
        # A request that comes after the removal finds no module and leaves no event.
        before = await _events(engine, tenant)
        late = await c.post(f"{url}/approvals", json=ACCESS, headers=people["james"])
        assert late.status_code == 404, late.text
        assert await _events(engine, tenant) == before

    @pytest.mark.parametrize(
        "case", [(lands, how) for lands in ("before", "after") for how in ("one", "several")], ids="-".join
    )
    async def test_a_request_filed_while_its_module_is_removed_is_not_left_open(
        self,
        signed_in: tuple[httpx.AsyncClient, dict[str, dict[str, str]]],  # noqa: F811
        engine: AsyncEngine,
        tenant: str,
        monkeypatch: pytest.MonkeyPatch,
        case: tuple[str, str],
    ) -> None:
        lands, how = case
        c, people = signed_in
        url = f"{MODULES}/mod_core_banking"
        seeded = (await c.get(url, headers=people["maya"])).json()["data"]["approvals"]
        body = {"ids": [a["id"] for a in seeded if a["status"] == "approved"], "reason": "Module is being removed"}
        assert (await c.post(f"{url}/approvals/revoke", json=body, headers=people["maya"])).is_success
        asked: list[dict[str, Any]] = []
        seen: list[str] = []

        async def file_one() -> None:
            seen.append("filed")
            asked.append((await c.post(f"{url}/approvals", json=ACCESS, headers=people["james"])).json()["data"])

        delete, held = ModuleStore.delete, ModuleStore._held  # pyright: ignore[reportPrivateUsage]

        async def filed_first(*args: Any, **kwargs: Any) -> Any:
            await file_one()
            return await delete(*args, **kwargs)

        async def filed_after_the_read(*args: Any) -> Any:
            found = await held(*args)
            if not seen:
                await file_one()
            return found

        if lands == "before":
            monkeypatch.setattr(ModuleStore, "delete", filed_first)
        else:
            monkeypatch.setattr(ModuleStore, "_held", filed_after_the_read)
        if how == "one":
            r = await c.delete(url, headers=people["james"])
        else:
            r = await c.post(f"{MODULES}/bulk-delete", json={"ids": ["mod_core_banking"]}, headers=people["james"])
        assert asked, r.text
        revoked = [e["event_key"] for e in await _events(engine, tenant) if e["name"] == "tool_access.revoked"]
        if lands == "before":
            assert r.is_success and asked[0]["id"] in revoked, (r.text, revoked)
        else:  # the delete gives way: the module and its open request stay
            if how == "one":
                assert r.status_code == 409, r.text
            else:
                assert [s["id"] for s in r.json()["data"]["skipped"]] == ["mod_core_banking"], r.text
            assert asked[0]["id"] not in revoked, revoked
            assert (await c.get(url, headers=people["james"])).is_success

    @pytest.mark.parametrize("how", ["one", "several"])
    async def test_access_granted_while_its_module_is_removed_stops_the_removal(
        self,
        signed_in: tuple[httpx.AsyncClient, dict[str, dict[str, str]]],  # noqa: F811
        engine: AsyncEngine,
        tenant: str,
        monkeypatch: pytest.MonkeyPatch,
        how: str,
    ) -> None:
        c, people = signed_in
        url = f"{MODULES}/mod_core_banking"
        seeded = (await c.get(url, headers=people["maya"])).json()["data"]["approvals"]
        body = {"ids": [a["id"] for a in seeded if a["status"] == "approved"], "reason": "Module is being removed"}
        assert (await c.post(f"{url}/approvals/revoke", json=body, headers=people["maya"])).is_success
        asked = (await c.post(f"{url}/approvals", json=ACCESS, headers=people["james"])).json()["data"]
        delete = ModuleStore.delete
        granted: list[str] = []

        async def granted_first(store: ModuleStore, tenant_id: str, module_id: str, **kwargs: Any) -> bool:
            m = await store.get(tenant_id, module_id)
            assert m is not None
            a = next(a for a in m["approvals"] if a["id"] == asked["id"])
            a["status"] = "approved"
            await store.put(m, expected_revision=m["revision"])
            granted.append(a["workflow_name"])
            return await delete(store, tenant_id, module_id, **kwargs)

        monkeypatch.setattr(ModuleStore, "delete", granted_first)
        if how == "one":
            r = await c.delete(url, headers=people["james"])
            assert r.status_code == 409, f"the removal answered {r.status_code}: {r.text}"
            said = r.json()["error"]["message"]
            assert said == f"{granted[0]} holds an approval for this module. Revoke it first.", said
        else:
            r = await c.post(f"{MODULES}/bulk-delete", json={"ids": ["mod_core_banking"]}, headers=people["james"])
            skipped = r.json()["data"]["skipped"]
            assert skipped == [{"id": "mod_core_banking", "reason": f"Approved for {granted[0]}"}], r.text
        assert (await c.get(url, headers=people["james"])).is_success

    async def test_a_held_module_stays_while_the_others_removed_with_it_go(
        self,
        signed_in: tuple[httpx.AsyncClient, dict[str, dict[str, str]]],  # noqa: F811
    ) -> None:
        """The refusal is caught and the request goes on in the same transaction, so nothing of the held module may
        have been written by then."""
        c, people = signed_in
        first, third = [
            (
                await c.post(
                    f"{MODULES}/blank", json={"displayName": n, "name": n, "type": "http"}, headers=people["james"]
                )
            ).json()["data"]["id"]
            for n in ("ledger-export", "branch-hours")
        ]
        held = f"{MODULES}/mod_core_banking"
        approvals = (await c.get(held, headers=people["james"])).json()["data"]["approvals"]
        holders = list(dict.fromkeys(a["workflowName"] for a in approvals if a["status"] == "approved"))
        assert holders, "the seed approves a workflow for this module"
        ids = [first, "mod_core_banking", third]
        r = await c.post(f"{MODULES}/bulk-delete", json={"ids": ids}, headers=people["james"])
        assert r.is_success, r.text
        said = holders[0] if len(holders) == 1 else f"{len(holders)} workflows"
        assert r.json()["data"] == {
            "updated": [first, third],
            "skipped": [{"id": "mod_core_banking", "reason": f"Approved for {said}"}],
        }, r.text
        gone = [(await c.get(f"{MODULES}/{m}", headers=people["james"])).status_code for m in (first, third)]
        assert gone == [404, 404]
        kept = await c.get(held, headers=people["james"])
        assert kept.is_success, kept.text
        assert kept.json()["data"]["approvals"] == approvals
