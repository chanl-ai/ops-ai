"""Agent limits callers override within, by failure mode: a version saved before limits has no
limits or ones wider than the owner's defaults; a draft's limits reach what is live before a publish, or a publish
does not carry them to the served definition and the reviewer; a limit that disagrees with itself or its version is
saved instead of refused with 422 naming the field; a model change leaves a stale default model; an allowed model
models-service does not serve is published."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, cast

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import create_async_engine

from ops_agents.activities.agent_limits import wire
from ops_agents.api.app import create_app
from ops_agents.api.deps import Runtime
from ops_agents.api.model_aliases import StaticModelAliases
from ops_agents.store.base import metadata
from ops_engine.store import metadata as engine_metadata
from ops_service_kit.settings import Settings
from tests.conftest import fixture_knowledge

from ..conftest import SEED, FakeGraphModels, scripted_model
from ..contract import response_checker
from ..saves import save_agent
from .test_agent_registry import _models_service  # pyright: ignore[reportPrivateUsage]
from .test_agent_spec import TEMPERATURE

FRAUD = "ag_fraud"
LIMITS: dict[str, Any] = {
    "allowedModels": ["bank-standard", "bank-mini"],
    "defaultModel": "bank-standard",
    "temperature": {"min": 0, "max": 0.7, "default": 0.2},
    "budget": {"ceilingUsd": 2, "defaultUsd": 0.5},
    "allowedKnowledgeBaseIds": ["kb_people", "kb_eng", "kb_support"],
    "switchableToolIds": ["place_wire_hold"],
    "callersMayAddInstructions": True,
    "publicKeyMay": ["tools", "knowledge"],
}


def _spec(limits: dict[str, Any]) -> dict[str, Any]:
    """The page's limits as the spec holds them: the caller's temperature range stays with the limits, and the
    default temperature is the agent's own model setting; the default model is the agent's model."""
    out = {k: v for k, v in limits.items() if k not in ("defaultModel", "temperature")}
    fields: dict[str, Any] = {"limits": out}
    if t := limits.get("temperature"):
        out["temperature"] = {"min": t["min"], "max": t["max"]}
        fields["modelSettings"] = {"temperature": t["default"]}
    return fields


@asynccontextmanager
async def _app(tmp_path: Path, **settings: Any) -> AsyncGenerator[tuple[AsyncClient, FastAPI]]:
    url = f"sqlite+aiosqlite:///{tmp_path / 'db.sqlite'}"
    engine = create_async_engine(url)
    async with engine.begin() as c:
        await c.run_sync(metadata.create_all)
        await c.run_sync(engine_metadata.create_all)
    app = create_app(
        Settings(database_url=url, seed_dir=SEED, **settings),
        model=scripted_model(),
        engine=engine,
        checkpointer=InMemorySaver(),
        graph_models=FakeGraphModels(),
        knowledge=fixture_knowledge(),
        models_client=_models_service() if "models_url" in settings else None,
    )
    async with (
        app.router.lifespan_context(app),
        AsyncClient(
            transport=ASGITransport(app=app), base_url="http://t", event_hooks={"response": [response_checker(app)]}
        ) as c,
    ):
        # The default temperature is a model setting, checked against the knobs of the agent's model.
        app.state.runtime.model_aliases = StaticModelAliases({"default", "bank-standard", "bank-mini"}, TEMPERATURE)
        yield c, app


def _data(r: Any, status: int = 200) -> Any:
    assert r.status_code == status, r.text
    return r.json()["data"]


def served(app: FastAPI, agent_id: str) -> dict[str, Any]:
    rt: Runtime = app.state.runtime
    agent = rt.catalog.agent(agent_id)
    assert agent is not None and agent.limits is not None
    return wire(agent.limits)


async def test_a_version_saved_before_limits_gets_the_owners_defaults(tmp_path: Path) -> None:
    async with _app(tmp_path) as (c, app):
        fraud = _data(await c.get(f"/v1/agents/{FRAUD}"))
        assert fraud["limits"] == {
            "allowedModels": [fraud["model"]],
            "defaultModel": fraud["model"],
            "allowedKnowledgeBaseIds": fraud["collections"],
            "switchableToolIds": fraud["toolIds"],
            "callersMayAddInstructions": False,
            # Every pinned widget may be switched off by default; FRAUD pins none.
            "switchableWidgetIds": [],
            "publicKeyMay": ["tools", "knowledge", "budget", "outputSchema", "variables"],
        }
        assert served(app, FRAUD) == fraud["limits"]


async def test_limits_go_live_only_through_a_reviewed_publish(tmp_path: Path) -> None:
    async with _app(tmp_path, models_url="http://models") as (c, app):
        before = served(app, FRAUD)
        await save_agent(c, FRAUD, {"model": "bank-standard", **_spec({**LIMITS, "allowedModels": ["bank-standard"]})})
        draft = _data(await c.get(f"/v1/agents/{FRAUD}"))
        assert draft["limits"]["temperature"] == {"min": 0, "max": 0.7, "default": 0.2}
        assert served(app, FRAUD) == before, "a draft's limits are not what callers get"
        versions = _data(await c.get(f"/v1/agents/{FRAUD}/versions"))
        assert "Changed caller limits" in versions[0]["changes"]

        review = _data(await c.post(f"/v1/agents/{FRAUD}/publish-requests", json={"version": draft["version"]}), 201)
        assert review["agentPublish"]["limits"] == draft["limits"], "the reviewer sees the limits being approved"
        assert served(app, FRAUD) == draft["limits"]


async def test_a_limit_that_disagrees_with_itself_or_its_version_is_refused_naming_it(tmp_path: Path) -> None:
    model = "default"
    good = {**LIMITS, "allowedModels": [model, "bank-mini"], "defaultModel": model}
    cases: list[tuple[dict[str, Any], str]] = [
        ({"temperature": {"min": 0.8, "max": 0.2, "default": 0.5}}, "limits.temperature"),
        # The default is the agent's model setting; one outside the callers' range is refused, never clamped into it.
        ({"temperature": {"min": 0, "max": 0.7, "default": 0.9}}, "limits.temperature.default"),
        ({"budget": {"ceilingUsd": 2, "defaultUsd": 3}}, "limits.budget.defaultUsd"),
        ({"switchableToolIds": ["issue_provisional_credit"]}, "limits.switchableToolIds"),
    ]
    async with _app(tmp_path) as (c, _):
        fraud = _data(await c.get(f"/v1/agents/{FRAUD}"))
        assert fraud["model"] == model
        for change, field in cases:
            r = await save_agent(c, FRAUD, _spec({**good, **change}))
            assert r.status_code == 422, (change, r.text)
            error = cast(dict[str, Any], r.json()["error"])
            # The spec's own rules answer spec_invalid naming the path; the rules across fields answer invalid_limits.
            details = cast(dict[str, Any], error.get("details") or {})
            problems = cast(list[dict[str, Any]], details.get("problems") or [])
            paths = [p["path"] for p in problems]
            named = str(error["message"]).startswith(field) or "/" + field.replace(".", "/") in paths
            assert error["code"] in ("invalid_limits", "spec_invalid") and named, (change, r.text)
        assert _data(await c.get(f"/v1/agents/{FRAUD}"))["version"] == fraud["version"], "nothing was saved"

        _data(await save_agent(c, FRAUD, _spec(good)))
        # The agent's own model is always an allowed model, so a model change never leaves a stale default.
        moved = _data(await save_agent(c, FRAUD, {"model": "bank-mini"}))
        assert (moved["limits"]["defaultModel"], "bank-mini" in moved["limits"]["allowedModels"]) == ("bank-mini", True)
        dropped = await save_agent(c, FRAUD, {"toolIds": ["lookup_account"]})
        assert dropped.status_code == 422 and "switchableToolIds" in dropped.json()["error"]["message"], dropped.text


async def test_an_allowed_model_models_service_does_not_serve_is_not_published(tmp_path: Path) -> None:
    async with _app(tmp_path, models_url="http://models") as (c, _):
        limits = {**LIMITS, "allowedModels": ["bank-standard", "bank-embed"]}
        agent = _data(await save_agent(c, FRAUD, {"model": "bank-standard", **_spec(limits)}))
        r = await c.post(f"/v1/agents/{FRAUD}/publish-requests", json={"version": agent["version"]})
        assert r.status_code == 422 and r.json()["error"]["code"] == "unknown_model_alias", r.text
        assert "bank-embed" in r.json()["error"]["message"]
