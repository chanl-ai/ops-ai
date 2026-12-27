"""A save's model settings are checked against the knobs of the agent's alias, as models-service answers them: a knob
the model does not take, or a value outside its range, is refused naming the knob; one that fits is saved and read
back. models-service is faked at the alias port, with the knobs reply of a Claude model."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from httpx import ASGITransport, AsyncClient
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import create_async_engine

from ops_agents.api.app import create_app
from ops_agents.store.base import metadata
from ops_engine.store import metadata as engine_metadata
from ops_identity import dev_service_signer
from ops_identity.testing import service_token
from ops_service_kit.http import Json
from ops_service_kit.settings import Settings

from ..conftest import SEED, FakeGraphModels, fixture_knowledge, scripted_model
from ..contract import response_checker
from ..saves import save_agent

CLAUDE: Json = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "temperature": {"type": "number", "title": "Temperature", "minimum": 0, "maximum": 1, "default": 1},
        "thinking_budget": {"type": "integer", "title": "Thinking budget (tokens)", "minimum": 0, "x-minimum-on": 1024},
    },
}


# gpt-5-mini takes no temperature: OpenAI refuses one, so the catalog offers only its effort and answer length.
GPT5_MINI: Json = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "reasoning_effort": {
            "type": "string",
            "title": "Thinking effort",
            "enum": ["minimal", "low", "medium", "high"],
        },
    },
}


class Knobs:
    async def chat_models(self) -> list[Json]:
        return [{"name": "bank-standard", "kind": "chat"}, {"name": "fast-reasoner", "kind": "chat"}]

    async def knobs(self, alias: str) -> Json:
        if alias == "fast-reasoner":
            return {"alias": alias, "version": 1, "modelId": "gpt-5-mini", "catalogued": True, "knobs": GPT5_MINI}
        return {"alias": alias, "version": 1, "modelId": "claude-sonnet-4-6", "catalogued": True, "knobs": CLAUDE}


async def test_a_save_is_held_to_the_alias_knobs(tmp_path: Path) -> None:
    url = f"sqlite+aiosqlite:///{tmp_path / 'db.sqlite'}"
    engine = create_async_engine(url)
    async with engine.begin() as c:
        await c.run_sync(metadata.create_all)
        await c.run_sync(engine_metadata.create_all)
    app = create_app(
        Settings(database_url=url, seed_dir=SEED),
        model=scripted_model(),
        engine=engine,
        checkpointer=InMemorySaver(),
        graph_models=FakeGraphModels(),
        knowledge=fixture_knowledge(),
    )
    hooks = {"response": [response_checker(app)]}
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://t", event_hooks=hooks) as c,
    ):
        app.state.runtime.model_aliases = Knobs()
        made = await c.post(
            "/v1/agents", json={"name": "Claims Helper", "role": "answers claims", "model": "bank-standard"}
        )
        assert made.status_code == 201, made.text

        async def save(settings: dict[str, Any]) -> Any:
            return await save_agent(c, made.json()["data"]["id"], {"modelSettings": settings})

        too_hot, unsupported, too_small = (
            await save({"temperature": 1.5}),
            await save({"top_k": 40}),
            await save({"thinking_budget": 100}),
        )
        refused = [
            (r.status_code, r.json()["error"]["code"], r.json()["error"]["message"])
            for r in (too_hot, unsupported, too_small)
        ]
        assert [(s, code) for s, code, _ in refused] == [(422, "model_setting_invalid")] * 3, refused
        assert "Temperature" in refused[0][2] and "top_k" in refused[1][2] and "1024" in refused[2][2], refused

        kept = await save({"temperature": 0.2, "thinking_budget": 0})
        assert kept.status_code == 200, kept.text
        assert kept.json()["data"]["modelSettings"] == {"temperature": 0.2, "thinking_budget": 0}, kept.json()["data"]

        # A model that takes no temperature: a saved one, or a range callers may pick from, is refused naming the
        # model, since every call would carry a setting the provider refuses.
        cool = await c.post(
            "/v1/agents", json={"name": "Quick Triage", "role": "sorts claims", "model": "fast-reasoner"}
        )
        assert cool.status_code == 201, cool.text
        cool_id = cool.json()["data"]["id"]
        set_hot = await save_agent(c, cool_id, {"modelSettings": {"temperature": 0.2}})
        ranged = await save_agent(c, cool_id, {"limits": {"temperature": {"min": 0, "max": 0.7}}})
        for r in (set_hot, ranged):
            assert r.status_code == 422 and r.json()["error"]["code"] == "model_setting_invalid", r.text
            assert "gpt-5-mini" in r.json()["error"]["message"] and "temperature" in r.json()["error"]["message"], (
                r.text
            )

        # A turn may switch to any allowed model and still carries the range's default temperature, so every allowed
        # model is held to it, not only the agent's own.
        switchable = await save_agent(
            c,
            made.json()["data"]["id"],
            {"limits": {"allowedModels": ["fast-reasoner"], "temperature": {"min": 0, "max": 0.7}}},
        )
        assert switchable.status_code == 422, switchable.text
        assert "gpt-5-mini" in switchable.json()["error"]["message"], switchable.text


async def test_the_alias_uses_count_each_agent_naming_an_alias_once(tmp_path: Path) -> None:
    url = f"sqlite+aiosqlite:///{tmp_path / 'db.sqlite'}"
    engine = create_async_engine(url)
    async with engine.begin() as c:
        await c.run_sync(metadata.create_all)
        await c.run_sync(engine_metadata.create_all)
    app = create_app(
        Settings(database_url=url, seed_dir=SEED),
        model=scripted_model(),
        engine=engine,
        checkpointer=InMemorySaver(),
        graph_models=FakeGraphModels(),
        knowledge=fixture_knowledge(),
    )
    token = service_token(
        dev_service_signer(), service="models", audience="agents", tenant_id="local", scopes=["agents:view"]
    )
    models = {"Authorization": f"Bearer {token}"}
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c,
    ):
        app.state.runtime.model_aliases = Knobs()
        for name in ("Claims Helper", "Claims Reviewer"):
            made = await c.post("/v1/agents", json={"name": name, "role": "answers claims", "model": "bank-standard"})
            assert made.status_code == 201, made.text
        # A newer draft beside the published version: the agent is counted once, not per version.
        held = made.json()["data"]
        published = await c.post(f"/v1/agents/{held['id']}/publish-requests", json={"version": held["version"]})
        assert published.status_code == 201, published.text
        edited = await save_agent(c, held["id"], {"role": "reviews claims"})
        assert edited.status_code == 200, edited.text
        counted = await c.get("/v1/model-alias-uses", params={"aliases": "bank-standard,unused"}, headers=models)
        bare = service_token(dev_service_signer(), service="models", audience="agents", tenant_id="local")
        unscoped = await c.get(
            "/v1/model-alias-uses", params={"aliases": "bank-standard"}, headers={"Authorization": f"Bearer {bare}"}
        )
    assert counted.status_code == 200 and counted.json()["data"] == {"bank-standard": 2, "unused": 0}, counted.text
    assert unscoped.status_code == 403, unscoped.text


async def test_a_temperature_range_saved_before_its_alias_is_served_is_held_at_publish(tmp_path: Path) -> None:
    url = f"sqlite+aiosqlite:///{tmp_path / 'db.sqlite'}"
    engine = create_async_engine(url)
    async with engine.begin() as c:
        await c.run_sync(metadata.create_all)
        await c.run_sync(engine_metadata.create_all)
    app = create_app(
        Settings(database_url=url, seed_dir=SEED),
        model=scripted_model(),
        engine=engine,
        checkpointer=InMemorySaver(),
        graph_models=FakeGraphModels(),
        knowledge=fixture_knowledge(),
    )

    class Later(Knobs):
        """`new-reasoner` is not served until the test maps it, and then onto a model that takes no temperature."""

        served = False

        async def chat_models(self) -> list[Json]:
            fresh: list[Json] = [{"name": "new-reasoner", "kind": "chat"}] if self.served else []
            return [*await super().chat_models(), *fresh]

        async def knobs(self, alias: str) -> Json:
            return await super().knobs("fast-reasoner" if alias == "new-reasoner" else alias)

    hooks = {"response": [response_checker(app)]}
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://t", event_hooks=hooks) as c,
    ):
        aliases = Later()
        app.state.runtime.model_aliases = aliases
        made = await c.post(
            "/v1/agents", json={"name": "Claims Helper", "role": "answers claims", "model": "bank-standard"}
        )
        assert made.status_code == 201, made.text
        agent_id = made.json()["data"]["id"]
        limits = {"allowedModels": ["new-reasoner"], "temperature": {"min": 0, "max": 0.7}}
        saved = await save_agent(c, agent_id, {"limits": limits})
        assert saved.status_code == 200, saved.text

        aliases.served = True
        r = await c.post(f"/v1/agents/{agent_id}/publish-requests", json={"version": saved.json()["data"]["version"]})
    assert r.status_code == 422 and r.json()["error"]["code"] == "model_setting_invalid", r.text
    assert "gpt-5-mini" in r.json()["error"]["message"] and "temperature" in r.json()["error"]["message"], r.text
