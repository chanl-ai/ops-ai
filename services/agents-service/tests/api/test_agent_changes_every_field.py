"""A change to any field of an agent's spec is named on the version it makes and on that version's publish request,
and a change of loop kind waits for review.
The fields are read from the spec the save route takes, so a field added to it without a change here fails the test,
and one added here without a change line fails it too. The case drives the real routes on PostgreSQL and SQL Server."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from dataclasses import dataclass
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from ops_agents.domain.agent_spec import AgentSpec
from ops_identity import Auth, Identity, ServiceAuth, service_verifiers
from ops_service_kit.settings import Settings
from ops_store.testing import DATABASES, NO_SQL_SERVER, sql_server_schema
from tests.api.test_agent_model_settings_save import Knobs
from tests.conftest import SEED, FakeGraphModels, emptied, started
from tests.engine.test_lifecycle_rights import introspect, jwks, person
from tests.saves import save_agent

BUILDER_A = person("alf", "team_a", "builder")
ADMIN_A = person("ann", "team_a", "admin")
# The Security team's admins: the only people who may attach a hook, so the hooks change is theirs.
SECURITY = person("sam", "team_security", "admin")
SECURITY_REVIEWER = person("sue", "team_security", "admin")
SKILL = {
    "name": "Hardship request triage",
    "useWhen": "The customer says they cannot make a payment because of job loss, illness or another hardship.",
    "instructions": "Steps: confirm the customer, record the reason, offer the hardship form.",
}
RULE = {"name": "No investment advice", "topics": ["investment advice"], "message": "I can't give investment advice."}

# The spec's fields no save changes, each with the reason no change line is asked of it.
LEFT_OUT = {
    "apiVersion": "one fixed word; a save with another is refused",
    "id": "names the agent the save is for; it never differs between two versions of one agent",
    "governance": "the agent's owner, sponsor and data class, kept on the agent and never in a version: they "
    "change through PUT /governance, each with an audit entry, and a save ignores the block",
}


class EveryAccount:
    """The tools service's answer to which of a team's accounts carry a name: one account of that name."""

    async def accounts(self, *_: Any, name: str = "", **__: Any) -> list[dict[str, str]]:
        return [{"name": name}]


@pytest.fixture(scope="module", params=DATABASES)
def url(request: pytest.FixtureRequest) -> Iterator[str]:
    if request.param == "postgresql":
        yield request.getfixturevalue("database_url")
        return
    with sql_server_schema("agents", os.environ.get("OPS_MSSQL_SERVER"), os.environ.get("MSSQL_SA_PASSWORD")) as ms:
        if ms is None:
            pytest.skip(NO_SQL_SERVER)
        yield ms


@pytest.fixture
async def reviewed(url: str, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[AsyncClient]:
    """The app with every publish waiting in Reviews, a tools service that knows every account asked of it and a models
    service with two aliases, one of which takes a temperature."""
    engine: AsyncEngine = create_async_engine(url)
    settings = Settings(database_url=url, seed_dir=SEED, registry_auto_approve=False)
    auth = Auth(
        Identity(audience="agents", jwks=jwks, introspect=introspect, key_cache_s=0),
        ServiceAuth(audience="agents", verifiers=service_verifiers(settings, "agents")),
    )
    try:
        if url.startswith("postgresql"):
            await emptied(engine)
        async with (
            started(engine, settings, FakeGraphModels(), auth=auth) as (app, _),
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c,
        ):
            monkeypatch.setattr(app.state.runtime, "app_states", EveryAccount())
            monkeypatch.setattr(app.state.runtime, "model_aliases", Knobs())
            yield c
    finally:
        await engine.dispose()


def _data(r: Any, status: int = 200) -> Any:
    assert r.status_code == status, r.text
    return r.json()["data"]


async def approved(c: AsyncClient, request_id: str, by: dict[str, str] = ADMIN_A) -> None:
    body = {"decision": "approved"}
    assert _data(await c.post(f"/v1/publish-requests/{request_id}/decision", json=body, headers=by))


async def live_agent(
    c: AsyncClient,
    name: str,
    first: dict[str, Any] | None = None,
    people: tuple[dict[str, str], dict[str, str]] = (BUILDER_A, ADMIN_A),
) -> str:
    """An agent with version 1 live, holding `first` when given; `people` are who builds it and who approves it."""
    builder, admin = people
    body = {"name": name, "role": "Checks", "model": "bank-standard"}
    made = _data(await c.post("/v1/agents", json=body, headers=builder), 201)
    if first:
        assert _data(await save_agent(c, made["id"], first, headers=builder))["version"] == 1
    ask = f"/v1/agents/{made['id']}/publish-requests"
    await approved(c, _data(await c.post(ask, json={"version": 1, "note": "go"}, headers=builder), 201)["id"], admin)
    return str(made["id"])


async def a_live_skill(c: AsyncClient) -> Any:
    made = _data(await c.post("/v1/skills", json=SKILL, headers=BUILDER_A), 201)
    asked = _data(await c.post(f"/v1/skills/{made['id']}/publish-requests", json={"note": ""}, headers=BUILDER_A), 201)
    await approved(c, asked["pendingReviewId"])
    return [made["id"]]


async def a_live_guardrail(c: AsyncClient) -> Any:
    made = _data(await c.post("/v1/guardrails", json=RULE, headers=BUILDER_A), 201)
    ask = f"/v1/guardrails/{made['id']}/publish-requests"
    await approved(c, _data(await c.post(ask, json={"version": 1}, headers=BUILDER_A), 201)["pendingRequestId"])
    return [made["id"]]


async def a_helper(c: AsyncClient) -> Any:
    return [{"id": await live_agent(c, "Helper"), "use": "tool"}]


def _goal(text: str) -> dict[str, Any]:
    return {"sections": [{"kind": "goal", "heading": "Goal", "text": text}]}


Made = Callable[[AsyncClient], Awaitable[Any]]


@dataclass(frozen=True)
class Change:
    """One field set on version 2: the words the change line names it by, its value (or `made`, which makes the
    value first), what version 1 holds before it when the change needs a start other than a new agent's, and who
    builds and approves the agent."""

    names: str
    field: str
    value: Any = None
    made: Made | None = None
    first: dict[str, Any] | None = None
    people: tuple[dict[str, str], dict[str, str]] = (BUILDER_A, ADMIN_A)


# One change per way a field is stored. The caps a turn runs under (privacy, what to do when unsure, the conversation
# budget) are stored with the guardrails and named as them.
CHANGES: dict[str, Change] = {
    "name": Change("name", "name", "Checker of claims"),
    "role": Change("role", "role", "Checks claims twice"),
    "instructions": Change("instructions", "instructions", "Answer in one line."),
    "brief": Change(
        "brief",
        "brief",
        _goal("Close the claim today."),
        first={"brief": _goal("Close the claim."), "instructions": None},
    ),
    "prompt mode": Change("prompt mode", "promptMode", "full"),
    "model": Change("model", "model", "fast-reasoner"),
    "model settings": Change("model settings", "modelSettings", {"temperature": 0.7}),
    "fallback model": Change("model fallback", "modelSettings", {"fallback": "fast-reasoner"}),
    "thinking": Change("thinking", "modelSettings", {"thinking": "high"}),
    "channels": Change("channels", "channels", ["chat", "api"]),
    "tools granted": Change("tools", "toolIds", ["lookup_account"]),
    "tool use": Change("pinned tools", "tools", {"discoveryCap": 3}),
    "knowledge bases": Change("knowledge bases", "collections", ["kb_people"]),
    "all team knowledge bases": Change("Switched all of the team's knowledge bases on", "allTeamKnowledgeBases", True),
    "skills": Change("skill pins", "skills", made=a_live_skill),
    "skill menu": Change("skill menu", "skillMenu", "off"),
    "accounts": Change("accounts", "accounts", {"zendesk": "Support desk"}),
    "guardrail rules": Change("guardrail pins", "guardrails", made=a_live_guardrail),
    "blocked topics": Change("guardrails", "guardrails", {"rules": [], "blockedTopics": ["tax advice"]}),
    "privacy": Change("guardrails", "privacy", {"maskPersonalData": False}),
    "when unsure": Change("guardrails", "whenUnsure", "ask"),
    "memory": Change("memory", "memory", {"enabled": False}),
    "widgets": Change("widget settings", "widgets", {"compose": True}),
    "caller limits": Change("caller limits", "limits", {"callersMayAddInstructions": True}),
    "conversation budget": Change("guardrails", "limits", {"conversationBudget": {"maxModelCalls": 7}}),
    "loop": Change("loop", "loop", {"kind": "plan_execute"}),
    "helper agents": Change("helper agents", "agents", made=a_helper),
    "sandbox": Change("sandbox", "sandbox", {"image": "python"}),
    "hooks": Change("hooks", "hooks", {"beforeModel": ["mask_cards"]}, people=(SECURITY, SECURITY_REVIEWER)),
    "output": Change("output format", "output", {"rubric": "Names the claim number."}),
    "evals": Change("evals", "evals", {"repeat": 2}),
}


async def test_a_change_to_any_spec_field_is_named_on_its_version_and_on_its_publish_request(
    reviewed: AsyncClient,
) -> None:
    c = reviewed
    fields = {f.alias or name for name, f in AgentSpec.model_fields.items()}
    uncovered = fields - set(LEFT_OUT) - {change.field for change in CHANGES.values()}
    assert not uncovered, f"spec fields with no change tried here and no reason to leave them out: {sorted(uncovered)}"

    not_saved: dict[str, str] = {}
    unnamed: dict[str, str] = {}
    for label, change in CHANGES.items():
        builder, admin = change.people
        agent_id = await live_agent(c, f"Checker {label}", change.first, change.people)
        value = await change.made(c) if change.made is not None else change.value
        saved = await save_agent(c, agent_id, {change.field: value}, headers=builder)
        if saved.status_code != 200 or saved.json()["data"]["version"] != 2:
            not_saved[label] = saved.text[:300]
            continue
        ask = f"/v1/agents/{agent_id}/publish-requests"
        asked = _data(await c.post(ask, json={"version": 2, "note": "one change"}, headers=builder), 201)
        request = _data(await c.get(f"/v1/publish-requests/{asked['id']}", headers=admin))
        versions = _data(await c.get(f"/v1/agents/{agent_id}/versions", headers=admin))
        named = {
            "version": next(v["changes"] for v in versions if v["version"] == 2),
            "request": request["agentPublish"]["changes"],
            "review": request["reasoning"],
        }
        if not all(any(change.names in line for line in lines) for lines in named.values()):
            unnamed[label] = ", ".join(f"{where} {lines}" for where, lines in named.items())
    assert not not_saved, f"changes the save refused, so nothing was checked: {not_saved}"
    assert not unnamed, f"changes no line names: {unnamed}"


async def test_a_change_of_loop_kind_waits_for_review_and_the_live_version_keeps_serving(reviewed: AsyncClient) -> None:
    c = reviewed
    agent_id = await live_agent(c, "Checker")
    saved = _data(await save_agent(c, agent_id, {"loop": {"kind": "plan_execute"}}, headers=BUILDER_A))
    assert saved["version"] == 2, saved
    ask = f"/v1/agents/{agent_id}/publish-requests"
    asked = _data(await c.post(ask, json={"version": 2, "note": "plans first"}, headers=BUILDER_A), 201)
    now = _data(await c.get(f"/v1/agents/{agent_id}", headers=ADMIN_A))["publishedVersion"]
    assert (asked["status"], now) == ("pending", 1), f"the request is {asked['status']} and v{now} is published"


# What each field reads as when a spec leaves it out.
DEFAULTS: dict[str, Any] = {
    "modelSettings": {},
    "channels": ["chat"],
    "toolIds": [],
    "tools": {},
    "collections": [],
    "allTeamKnowledgeBases": False,
    "skills": [],
    "skillMenu": "team",
    "accounts": {},
    "guardrails": [],
    "privacy": {"maskPersonalData": True},
    "whenUnsure": "handoff",
    "memory": {"enabled": True},
    "widgets": {},
    "limits": {},
    "loop": {"kind": "auto", "replans": 2},
    "agents": [],
    "hooks": {},
    "output": {},
    # No save reads the block, so one naming another owner makes no version at all.
    "governance": {"owner": "someone.else@harborpine.example", "sponsor": None, "dataClass": "restricted"},
}
# The fields with no default to write out, each with the reason.
NO_DEFAULT = {
    **LEFT_OUT,
    "name": "required",
    "role": "required",
    "model": "unset is the install's model, which no alias names",
    "instructions": "unset is a line written from the name and the role",
    "brief": "unset is no brief; an empty one is refused beside instructions",
    "promptMode": "unset follows whether there is a brief",
    "sandbox": "unset is no workspace; one names its image",
    "evals": "unset is the agent's saved cases; an empty one is the version's own case list, with no case in it",
}


async def test_a_field_saved_at_its_default_is_no_change_and_needs_no_review(reviewed: AsyncClient) -> None:
    c = reviewed
    fields = {f.alias or name for name, f in AgentSpec.model_fields.items()}
    assert fields == set(DEFAULTS) | set(NO_DEFAULT), sorted(fields ^ (set(DEFAULTS) | set(NO_DEFAULT)))

    wrong: dict[str, str] = {}
    for field, default in DEFAULTS.items():
        agent_id = await live_agent(c, f"Checker {field}")
        saved = await save_agent(c, agent_id, {field: default}, headers=BUILDER_A)
        if saved.status_code != 200:
            wrong[field] = f"the save was refused: {saved.text[:200]}"
            continue
        if saved.json()["data"]["version"] == 1:
            continue
        if field in LEFT_OUT:
            wrong[field] = "the save made version 2 of a field no version holds"
            continue
        ask = f"/v1/agents/{agent_id}/publish-requests"
        asked = _data(await c.post(ask, json={"version": 2, "note": "as it was"}, headers=BUILDER_A), 201)
        versions = _data(await c.get(f"/v1/agents/{agent_id}/versions", headers=ADMIN_A))
        lines = next(v["changes"] for v in versions if v["version"] == 2)
        if lines != ["No changes"] or asked["status"] != "approved":
            wrong[field] = f"version 2 lists {lines} and its request is {asked['status']}"
    assert not wrong, f"defaults that read as a change: {wrong}"


FAILING = {"name": "calls lookup", "input": "Hello", "checks": [{"type": "calls_tool", "tool": "lookup_account"}]}


async def test_a_version_failing_its_evals_is_not_published_unreviewed_by_saving_empty_evals(
    reviewed: AsyncClient,
) -> None:
    c = reviewed
    agent_id = await live_agent(c, "Checker")
    _data(await c.put(f"/v1/agents/{agent_id}/eval-cases", json={"cases": [FAILING]}, headers=ADMIN_A))
    # A rename alone needs no review, so the failed case is all that keeps version 2 from going live.
    assert _data(await save_agent(c, agent_id, {"name": "Checker of claims"}, headers=BUILDER_A))["version"] == 2
    run = _data(await c.post(f"/v1/agents/{agent_id}/eval-runs", json={}, headers=ADMIN_A))
    assert run["gate"]["blocked"] is True, run["gate"]
    ask = f"/v1/agents/{agent_id}/publish-requests"
    held = await c.post(ask, json={"version": 2, "note": "renamed"}, headers=BUILDER_A)
    assert held.status_code == 422, held.text

    assert _data(await save_agent(c, agent_id, {"evals": {}}, headers=BUILDER_A))["version"] == 2
    asked = await c.post(ask, json={"version": 2, "note": "renamed"}, headers=BUILDER_A)
    status = asked.json().get("data", {}).get("status")
    now = _data(await c.get(f"/v1/agents/{agent_id}", headers=ADMIN_A))["publishedVersion"]
    went = f"after saving empty evals the publish answered {asked.status_code} {status} and v{now} is published"
    assert (asked.status_code, status) in ((422, None), (201, "pending")), went
    assert now == 1, went
