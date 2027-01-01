"""/v1/agents over the registry. Failure modes: a seeded agent stops serving once it is a row; a draft edit leaks
into what is live; a publish does not reach chat or the agent's graph; a publish of the wrong version or a second
open request goes through; pause leaves the agent startable; a restart forgets what was published, or is stopped by
one agent it cannot read; the test turn acts on a write tool instead of stopping at its gate."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from httpx import ASGITransport, AsyncClient
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import event
from sqlalchemy.ext.asyncio import create_async_engine
from structlog.testing import capture_logs

from ops_agents.api.app import create_app
from ops_agents.api.model_aliases import HttpModelAliases, ModelsUnavailable, chat_aliases
from ops_agents.api.sweeper import sweep_once
from ops_agents.store.agent_registry import registry_agent_versions
from ops_agents.store.base import metadata
from ops_agents.store.template_copies import TemplateCopies
from ops_agents.store.tenancy import LOCAL_TENANT
from ops_engine.store import metadata as engine_metadata
from ops_identity import ServiceClient, dev_service_signer
from ops_service_kit.settings import Settings
from ops_store.testing import held_by_request
from tests.conftest import fixture_knowledge

from ..conftest import SEED, FakeGraphModels, empty_engine, scripted_model, sse_events, started, with_sign_in
from ..contract import response_checker
from ..saves import save_agent

FRAUD = "ag_fraud"


def _ok(r: Any, status: int = 200) -> Any:
    assert r.status_code == status, r.text
    return r.json()["data"]


@asynccontextmanager
async def _app(db: str, **settings: Any) -> AsyncGenerator[AsyncClient]:
    """The app on a SQLite file, so a second app on the same file is a restart."""
    url = f"sqlite+aiosqlite:///{db}"
    engine = create_async_engine(url)
    async with engine.begin() as c:
        await c.run_sync(metadata.create_all)
        await c.run_sync(engine_metadata.create_all)
    config = Settings(database_url=url, seed_dir=SEED, **settings)
    app = create_app(
        config,
        model=scripted_model(),
        engine=engine,
        checkpointer=InMemorySaver(),
        graph_models=FakeGraphModels(),
        knowledge=fixture_knowledge(),
        auth=with_sign_in(config),
    )
    async with (
        app.router.lifespan_context(app),
        AsyncClient(
            transport=ASGITransport(app=app), base_url="http://t", event_hooks={"response": [response_checker(app)]}
        ) as c,
    ):
        yield c


async def _agent(client: AsyncClient, aid: str) -> dict[str, Any]:
    r = await client.get(f"/v1/agents/{aid}")
    assert r.status_code == 200, r.text
    return r.json()["data"]


async def _create(client: AsyncClient, name: str = "Payee Checker") -> dict[str, Any]:
    r = await client.post("/v1/agents", json={"name": name, "role": "Checks new payees"})
    assert r.status_code == 201, r.text
    return r.json()["data"]


async def _publish(client: AsyncClient, aid: str, version: int) -> Any:
    return await client.post(f"/v1/agents/{aid}/publish-requests", json={"version": version, "note": "go"})


async def _graph_reply(client: AsyncClient, graph: str, message: str) -> str:
    tid = (await client.post("/v1/threads", json={"graph": graph})).json()["data"]["threadId"]
    raw = (await client.post(f"/v1/threads/{tid}/runs/stream", json={"input": {"message": message}})).text
    assert sse_events(raw)[-1]["event"] == "end", raw
    return (await client.get(f"/v1/threads/{tid}/state")).json()["data"]["values"]["reply"]


async def test_seeded_agents_are_published_rows_and_still_serve_chat(client: AsyncClient) -> None:
    body = (await client.get("/v1/agents?page=1&pageSize=25")).json()["data"]
    assert {a["id"] for a in body["data"]} == {"ag_fraud", "ag_dispute", "ag_branch"}
    assert body["pagination"]["total"] == 3 and body["facets"]["availability"] == {"published": 3}
    fraud = await _agent(client, FRAUD)
    assert fraud["publishedVersion"] == fraud["version"] == 7 and fraud["toolIds"] == [
        "lookup_account",
        "place_wire_hold",
    ]
    chat_ids = {a["id"] for a in (await client.get("/chat/agents")).json()["data"]}
    assert chat_ids == {"ag_fraud", "ag_dispute", "ag_branch"}
    graphs = {g["name"]: g for g in (await client.get("/v1/graphs")).json()["data"]}
    assert graphs["agent:ag_fraud"]["title"] == "Wire Fraud Sentinel"


async def test_a_draft_edit_changes_nothing_live_until_published(client: AsyncClient) -> None:
    r = await save_agent(client, FRAUD, {"instructions": "Answer only in French.", "note": "fr"})
    assert r.status_code == 200, r.text
    assert (r.json()["data"]["version"], r.json()["data"]["publishedVersion"]) == (8, 7)
    chat = {a["id"]: a for a in (await client.get("/chat/agents")).json()["data"]}
    assert chat[FRAUD]["version"] == 7
    versions = (await client.get(f"/v1/agents/{FRAUD}/versions")).json()["data"]
    assert [(v["version"], v["state"]) for v in versions] == [(8, "draft"), (7, "published")]
    assert versions[0]["changes"] == ["Changed instructions"]

    review = await _publish(client, FRAUD, 8)
    assert review.status_code == 201, review.text
    assert review.json()["data"]["kind"] == "agent_publish" and review.json()["data"]["status"] == "approved"
    chat = {a["id"]: a for a in (await client.get("/chat/agents")).json()["data"]}
    assert chat[FRAUD]["version"] == 8
    states = [v["state"] for v in (await client.get(f"/v1/agents/{FRAUD}/versions")).json()["data"]]
    assert states == ["published", "superseded"]


async def test_created_agent_serves_only_after_publish(client: AsyncClient) -> None:
    a = await _create(client)
    assert a["availability"] == "not_published" and a["version"] == 1 and a["slug"] == "payee-checker"
    graphs = {g["name"] for g in (await client.get("/v1/graphs")).json()["data"]}
    assert f"agent:{a['id']}" not in graphs
    assert (await client.post("/v1/threads", json={"graph": f"agent:{a['id']}"})).status_code == 400

    assert (await _publish(client, a["id"], 1)).status_code == 201
    a = await _agent(client, a["id"])
    assert a["availability"] == "published" and a["wrapperWorkflowId"] == f"agent:{a['id']}"
    assert await _graph_reply(client, f"agent:{a['id']}", "hello") == "I could not find that."
    chat = await client.post("/chat/threads", json={"agentId": a["id"], "kbIds": []})
    assert chat.status_code in (200, 201), chat.text
    # One thread on its graph and one chat: both count.
    assert (await _agent(client, a["id"]))["tasks24h"] == 2


async def test_publish_refuses_an_old_version_and_a_second_open_request(tmp_path: Path) -> None:
    async with _app(str(tmp_path / "db.sqlite"), registry_auto_approve=False) as client:
        a = await _create(client)
        first = await _publish(client, a["id"], 1)
        assert first.status_code == 201 and first.json()["data"]["status"] == "pending"
        assert (await _agent(client, a["id"]))["availability"] == "not_published"
        second = await _publish(client, a["id"], 1)
        assert second.status_code == 409 and second.json()["error"]["code"] == "review_open"
        # An edit while v1 is in review opens v2; v1 is then no longer the newest draft.
        await save_agent(client, a["id"], {"role": "Checks payees twice"})
        r = await _publish(client, a["id"], 1)
        assert r.status_code == 422 and r.json()["error"]["code"] == "not_newest_draft", r.text
        states = [
            (v["version"], v["state"]) for v in (await client.get(f"/v1/agents/{a['id']}/versions")).json()["data"]
        ]
        assert states == [(2, "draft"), (1, "in_review")], states


async def test_pause_stops_new_threads_and_resume_serves_again(client: AsyncClient) -> None:
    never = await _create(client, "Never Published")
    r = await client.post(f"/v1/agents/{never['id']}/paused", json={"paused": True})
    assert r.status_code == 409

    r = await client.post(f"/v1/agents/{FRAUD}/paused", json={"paused": True})
    assert r.json()["data"]["availability"] == "paused"
    paused = await client.post("/v1/threads", json={"graph": f"agent:{FRAUD}"})
    assert paused.status_code == 409 and paused.json()["error"]["code"] == "agent_paused"
    assert FRAUD not in {a["id"] for a in (await client.get("/chat/agents")).json()["data"]}

    await client.post(f"/v1/agents/{FRAUD}/paused", json={"paused": False})
    assert (await client.post("/v1/threads", json={"graph": f"agent:{FRAUD}"})).status_code == 201


async def test_restore_copies_into_a_new_draft_and_delete_waits_for_its_workflows(client: AsyncClient) -> None:
    await save_agent(client, FRAUD, {"instructions": "Changed."})
    r = await client.post(f"/v1/agents/{FRAUD}/versions/7/restore")
    a = r.json()["data"]
    # The edit and the restore both land in the one draft after the published v7.
    assert (a["version"], a["publishedVersion"]) == (8, 7) and a["instructions"].startswith("You are Wire Fraud")

    # A workflow runs it: the delete is refused naming that workflow, and the agent stays until it is removed.
    refused = await client.delete(f"/v1/agents/{FRAUD}")
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "in_use", refused.text
    assert [u["name"] for u in refused.json()["error"]["details"]["usedBy"]] == ["Wire hold review"]
    assert (await client.get(f"/v1/agents/{FRAUD}")).status_code == 200
    assert (await client.delete("/v1/workflows/wire_hold_review")).status_code == 204
    assert (await client.delete(f"/v1/agents/{FRAUD}")).status_code == 204
    assert (await client.get(f"/v1/agents/{FRAUD}")).status_code == 404
    assert "agent:ag_fraud" not in {g["name"] for g in (await client.get("/v1/graphs")).json()["data"]}


async def test_delete_waits_for_the_chat_embeds_that_serve_the_agent(client: AsyncClient) -> None:
    """An embed on a customer's page answers from the agent; deleting the agent under it would break that page."""
    a = await _create(client)
    assert (await _publish(client, a["id"], 1)).status_code == 201
    embed = _ok(
        await client.post(
            "/v1/widget-deployments",
            json={"name": "Help site", "agentId": a["id"], "origins": ["https://help.example"]},
        ),
        201,
    )
    refused = await client.delete(f"/v1/agents/{a['id']}")
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "in_use", refused.text
    assert refused.json()["error"]["details"]["usedBy"] == [{"kind": "embed", "id": embed["id"], "name": "Help site"}]
    assert (await client.post(f"/v1/channels/{embed['id']}/retire")).status_code == 200
    assert (await client.delete(f"/v1/agents/{a['id']}")).status_code == 204


async def test_a_delete_that_fails_part_way_keeps_the_agent(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The delete removes the agent and stops its copies counting in one transaction: when the second write fails the
    agent is still there to delete again, never half gone."""
    created = await _create(client)

    async def fails(*_: Any) -> None:
        raise RuntimeError("the copies table is unavailable")

    monkeypatch.setattr(TemplateCopies, "removed_record", fails)
    failed = await client.delete(f"/v1/agents/{created['id']}")
    assert failed.status_code == 500, failed.text
    monkeypatch.undo()
    assert (await _agent(client, created["id"]))["id"] == created["id"]
    assert (await client.delete(f"/v1/agents/{created['id']}")).status_code == 204


async def test_test_turn_stops_at_the_gate_on_a_write_tool(client: AsyncClient) -> None:
    r = await client.post(f"/v1/agents/{FRAUD}/test", json={"message": "Hold wire W-88213 for 24 hours"})
    assert r.status_code == 200, r.text
    turn = r.json()["data"]
    assert turn["wouldPause"]["reviewers"], turn
    assert all(c["name"] != "place_wire_hold" or not c["output"] for c in turn["toolCalls"]), turn


async def test_what_was_published_survives_a_restart(tmp_path: Path) -> None:
    db = str(tmp_path / "db.sqlite")
    async with _app(db) as c:
        created = await _create(c)
        assert (await _publish(c, created["id"], 1)).status_code == 201
        await c.post("/v1/agents/ag_branch/paused", json={"paused": True})
    async with _app(db) as c:
        graphs = {g["name"] for g in (await c.get("/v1/graphs")).json()["data"]}
        assert f"agent:{created['id']}" in graphs and "agent:ag_branch" not in graphs
        assert (await _agent(c, "ag_branch"))["availability"] == "paused"
        assert (await _agent(c, created["id"]))["availability"] == "published"


@pytest.mark.parametrize("unread", ["a field", "not an object"])
async def test_a_start_leaves_out_an_agent_it_cannot_read_and_serves_the_others(database_url: str, unread: str) -> None:
    """The unreadable one is a seeded agent, whose seed file version is in the catalogue before the registry is read: it
    may not take the published version's place, for a new chat or for a reply under way. Its role differs from the
    seed file's too, so the start also tries to bring it up to the seed file."""
    settings = Settings(database_url=database_url, seed_dir=SEED)
    async with empty_engine(database_url) as engine:
        async with started(engine, settings, FakeGraphModels()) as (_, c):
            created = await _create(c)
            assert (await _publish(c, created["id"], 1)).status_code == 201
            live = int((await _agent(c, FRAUD))["publishedVersion"])
        async with engine.begin() as conn:
            row = sa.and_(registry_agent_versions.c.agent_id == FRAUD, registry_agent_versions.c.version == live)
            spec = (await conn.execute(sa.select(registry_agent_versions.c.spec).where(row))).scalar_one()
            pins = [{"skillId": "sk_private_pin", "version": 1}]
            kept: Any = {**spec, "role": "Saved from an older seed file", "skillPins": pins}
            if unread == "not an object":
                kept = "sk_private_pin"
            await conn.execute(sa.update(registry_agent_versions).where(row).values(spec=kept))
        with capture_logs() as logged:
            async with started(engine, settings, FakeGraphModels()) as (app, c):
                offered = {a["id"] for a in _ok(await c.get("/chat/agents"))}
                refused = await c.post("/chat/threads", json={"agentId": FRAUD, "kbIds": []})
                under_way = app.state.runtime.catalog.agent_in_flight(FRAUD)
                named = {"name": "Payee check", "trigger": "Payee added", "template": "approval"}
                named["agentSlug"] = "wire-fraud-sentinel"
                wf = _ok(await c.post("/v1/workflows", json=named), 201)["id"]
                graph = _ok(await c.get(f"/v1/workflows/{wf}"))["draft"]["graph"]
                checked = _ok(await c.post(f"/v1/workflows/{wf}/validate", json={"graph": graph, "target": "draft"}))
    assert created["id"] in offered and FRAUD not in offered, offered
    assert refused.status_code >= 400 and under_way is None, (refused.text, under_way)
    said = [e for e in logged if e["log_level"] == "error"]
    assert [(e["event"], e["agent"], e["version"], e["tenant"]) for e in said] == [
        ("published_agent_not_served", FRAUD, live, LOCAL_TENANT)
    ], said
    failures = [r["draft"]["failure"] for r in checked["results"] if not r["draft"]["passed"]]
    assert failures == [f"wire-fraud-sentinel v{live} cannot be read; publish a corrected version of it."], checked
    assert "sk_private_pin" not in str(logged), "the log holds part of the agent's settings"


async def test_agents_the_start_could_not_read_are_served_once_the_database_answers(database_url: str) -> None:
    """Until then none of them is offered, a seeded one from its seed file neither. They come back as they stand when
    they are read: one paused meanwhile stays out."""
    settings = Settings(database_url=database_url, seed_dir=SEED)
    asked = "SELECT registry_agent_versions.agent_id, registry_agent_versions.version, registry_agent_versions.spec"
    lost: list[str] = []

    def lose(_c: Any, _cursor: Any, statement: str, _p: Any, _ctx: Any, _many: bool) -> None:
        if statement.startswith(asked) and len(lost) < 2:
            lost.append(statement)
            raise ConnectionError("the database went away")

    async with empty_engine(database_url) as engine:
        async with started(engine, settings, FakeGraphModels()) as (_, c):
            kept, paused = (await _create(c))["id"], (await _create(c))["id"]
            for aid in (kept, paused):
                assert (await _publish(c, aid, 1)).status_code == 201
        event.listen(engine.sync_engine, "before_cursor_execute", lose)
        async with started(engine, settings, FakeGraphModels()) as (app, c):
            rt = app.state.runtime
            ours = {kept, paused, FRAUD}

            async def offered() -> set[str]:
                return ours & {a["id"] for a in _ok(await c.get("/chat/agents"))}

            assert len(lost) == 1 and await offered() == set(), "an agent nobody could read was offered"
            assert rt.catalog.agent_in_flight(FRAUD) is None, "a reply would go on with the seed file's version"
            _ok(await c.post(f"/v1/agents/{paused}/paused", json={"paused": True}))
            await sweep_once(rt)
            assert len(lost) == 2 and await offered() == set(), "the second read failed too"
            await sweep_once(rt)
            assert await offered() == {kept, FRAUD}


async def test_tool_ids_come_from_the_catalogue_listing(client: AsyncClient) -> None:
    listed = await client.get("/v1/tools", params={"pageSize": 200})
    tools = {t["id"]: t for t in listed.json()["data"]["data"]}
    assert tools["place_wire_hold"]["access"] == "write" and tools["place_wire_hold"]["approval"]
    r = await save_agent(client, FRAUD, {"toolIds": ["tl_1"]})
    problems = r.json()["error"].get("details", {}).get("problems", [])
    assert r.status_code == 422 and [p["code"] for p in problems] == ["unknown_tool"], r.text
    r = await save_agent(client, FRAUD, {"toolIds": ["lookup_account"]})
    assert r.status_code == 200 and r.json()["data"]["toolIds"] == ["lookup_account"]


def _models_service() -> httpx.AsyncClient:
    """A stand-in models-service that serves one chat alias besides the runtime's."""

    def answer(request: httpx.Request) -> httpx.Response:
        rows = [{"name": "bank-standard", "kind": "chat"}, {"name": "bank-embed", "kind": "embedding"}]
        paging = {"page": 1, "pageSize": 20, "total": 2, "totalPages": 1, "hasNext": False, "hasPrev": False}
        return httpx.Response(200, json={"success": True, "data": {"data": rows, "pagination": paging, "facets": {}}})

    return httpx.AsyncClient(transport=httpx.MockTransport(answer), base_url="http://models")


async def test_an_agents_model_alias_is_checked_at_publish_and_used_by_its_turns(tmp_path: Path) -> None:
    url = f"sqlite+aiosqlite:///{tmp_path / 'db.sqlite'}"
    engine = create_async_engine(url)
    async with engine.begin() as c:
        await c.run_sync(metadata.create_all)
        await c.run_sync(engine_metadata.create_all)
    settings = Settings(database_url=url, seed_dir=SEED, models_url="http://models")
    app = create_app(
        settings,
        model=scripted_model(),
        engine=engine,
        checkpointer=InMemorySaver(),
        graph_models=FakeGraphModels(),
        models_client=_models_service(),
        knowledge=fixture_knowledge(),
    )
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c,
    ):
        unset = await _create(c, "No Alias")
        turn = _ok(await c.post(f"/v1/agents/{unset['id']}/test", json={"message": "hello"}))
        assert turn["model"] == settings.model_alias, "an agent that names no alias runs on the runtime's"

        named = await _create(c, "Named Alias")
        # An embedding alias is no chat model: the spec save refuses it, so no draft can name it at publish.
        refused = await save_agent(c, named["id"], {"model": "bank-embed"})
        problems = refused.json()["error"].get("details", {}).get("problems", [])
        assert refused.status_code == 422 and [p["path"] for p in problems] == ["/model"], refused.text

        await save_agent(c, named["id"], {"model": "bank-standard"})
        assert (await _publish(c, named["id"], 1)).status_code == 201
        turn = _ok(await c.post(f"/v1/agents/{named['id']}/test", json={"message": "hello"}))
        assert turn["model"] == "bank-standard", "the agent's own alias, not the runtime's"


async def test_the_alias_picker_lists_exactly_what_publish_accepts(client: AsyncClient, tmp_path: Path) -> None:
    alone = _ok(await client.get("/v1/model-aliases"))
    assert alone == [{"name": Settings().model_alias, "kind": "chat"}], "without models-service, the runtime alias"

    url = f"sqlite+aiosqlite:///{tmp_path / 'db.sqlite'}"
    engine = create_async_engine(url)
    async with engine.begin() as c:
        await c.run_sync(metadata.create_all)
        await c.run_sync(engine_metadata.create_all)
    app = create_app(
        Settings(database_url=url, seed_dir=SEED, models_url="http://models"),
        model=scripted_model(),
        engine=engine,
        checkpointer=InMemorySaver(),
        graph_models=FakeGraphModels(),
        models_client=_models_service(),
        knowledge=fixture_knowledge(),
    )
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c,
    ):
        offered = [a["name"] for a in _ok(await c.get("/v1/model-aliases"))]
        assert offered == ["bank-standard"], "chat aliases only; bank-embed is an embedding alias"
        # What the picker leaves out the spec save refuses, so publish never meets it.
        for name, saved in (("bank-standard", 200), ("bank-embed", 422)):
            agent = await _create(c, f"Picker {name}")
            assert (await save_agent(c, agent["id"], {"model": name})).status_code == saved, name
        assert (await _publish(c, agent["id"], 1)).status_code == 201


async def test_models_service_aliases_are_its_chat_aliases_and_an_outage_is_503() -> None:
    pages = {
        "1": [{"name": "bank-embed", "kind": "embedding"}],
        "2": [{"name": "bank-standard", "kind": "chat"}],
    }

    def answer(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"].startswith("Bearer ")
        page = request.url.params.get("page", "1")
        paging = {"page": int(page), "pageSize": 1, "total": 2, "totalPages": 2}
        paging |= {"hasNext": page == "1", "hasPrev": page == "2"}
        listed = {"data": pages[page], "pagination": paging, "facets": {}}
        return httpx.Response(200, json={"success": True, "data": listed})

    def models(handler: Any) -> ServiceClient:
        http = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://m")
        return ServiceClient(http, dev_service_signer(), "agents", "models", tenant=lambda: "acme")

    up = HttpModelAliases(models(answer))
    assert await chat_aliases(up) == {"bank-standard"}

    def outage(_: httpx.Request) -> httpx.Response:
        return httpx.Response(502)

    down = HttpModelAliases(models(outage))
    with pytest.raises(ModelsUnavailable):
        await chat_aliases(down)


async def test_the_instructions_editor_offers_only_placeholders_a_run_fills(client: AsyncClient) -> None:
    """A placeholder no turn fills fails the turn (ops_agent_kernel/context.py), so the editor lists none."""
    assert _ok(await client.get("/v1/prompts/variables")) == []


# (method, path, body, the outside calls the route makes): tools-service's directory for stale grants (`_directory`),
# platform-service for the team's name, its publish policy (`team_document`) and its eval and owner rules
# (`_rules_unread`, `_rules_asked`), and the model.
ASKS: list[tuple[str, str, Any, set[str]]] = [
    ("get", "/v1/agents", None, {"_directory"}),
    ("post", "/v1/agents", {"name": "Held check", "role": "Checks"}, {"_directory"}),
    ("get", f"/v1/agents/{FRAUD}", None, {"_directory", "team_name"}),
    ("get", "/v1/agents/{new}/publish-preview?version=1", None, {"team_document", "_rules_unread", "_rules_asked"}),
    ("get", "/v1/agents/{new}/publish-check?version=1", None, {"_rules_asked"}),
    ("post", f"/v1/agents/{FRAUD}/test", {"message": "What is the payee rule?"}, {"one_test_turn"}),
]


async def test_no_connection_is_held_while_an_agent_route_asks_another_party(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The routes left off the request transaction ask another service or the model between their reads: none holds a
    connection while it answers."""
    from ops_agents.api.routers import agents  # noqa: PLC0415 - the module whose seams are watched

    new = (await _create(client, "Preview check"))["id"]
    seen: list[tuple[str, int, dict[str, set[int]]]] = []
    with held_by_request(httpx.ASGITransport) as held:
        asked: dict[str, set[int]] = {}
        for name in ("_directory", "team_name", "team_document", "_rules_unread", "_rules_asked", "one_test_turn"):
            real = getattr(agents, name)

            async def watched(*args: Any, _name: str = name, _real: Any = real, **kwargs: Any) -> Any:
                asked.setdefault(_name, set()).add(held())
                return await _real(*args, **kwargs)

            monkeypatch.setattr(agents, name, watched)
        for method, path, body, _ in ASKS:
            asked.clear()
            url = path.replace("{new}", new)
            r = await client.request(method, url, **({} if body is None else {"json": body}))
            seen.append((path, r.status_code // 100, dict(asked)))
    assert seen == [(p, 2, {n: {0} for n in names}) for _, p, _, names in ASKS], seen
