"""The chat builder's draft and try routes (docs/design/agents-v2/chat-builder.md), by failure mode: the drafter
rewrites an accepted part or proposes a skipped one again; a draft names what the save would refuse or the person may
not use; a draft writes a row, or a person without the cell drafts; the hourly limit counts per team; drafting spends
past its limits; a try sends a write or keeps a thread; a try hides a hand-over or runs the target. The model is
scripted at the gateway's provider, so the draft's budget is the gateway's own."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterable
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa
from httpx import AsyncClient

from ops_access import DEFAULT, Grant, Grids
from ops_agent_kernel.testing import (
    Answer,
    Reply,
    Structured,
    ToolCall,
    last_user_text,
    tool_names,
    trailing_tool_results,
)
from ops_agents.app.spec_drafts import PARTIAL, drafter_state
from ops_agents.domain.evals import turn_from_test
from ops_agents.store.base import metadata
from ops_engine.store import metadata as engine_metadata
from ops_identity.testing import TEST_TOKEN_TTL_S
from ops_policy import mint
from ops_service_kit.http import Json
from tests.api.test_chat_budget import rt_of, who
from tests.api.test_team_default_agent import move
from tests.api.test_write_approval_policy import PLATFORM
from tests.conftest import DRAFTED_SPEC, plan_first_refused, scripted
from tests.model_gateway import platform_through_gateway

DRAFT, TRY = "/v1/agents/spec/draft", "/v1/agents/spec/try"
BUILDER, VIEWER = who("usr_b1", "builder"), who("usr_v", "viewer")
ASK = "Answer loan servicing questions and prepare payoff quotes."
CAP = 20.0


def _drafted(messages: list[Json]) -> dict[str, Any] | None:
    text = last_user_text(messages)
    return drafter_state(text) if text.startswith("<draft-spec>") and not trailing_tool_results(messages) else None


OVERREACH: dict[str, Any] = {
    **DRAFTED_SPEC,
    "toolIds": ["lookup_account", "core_banking_close_loan", "place_hold"],
    "agents": [{"id": "ag_dispute", "use": "tool"}],
    "guardrails": {"blockedTopics": ["investment advice"]},
    "limits": {"budget": {"ceilingUsd": 900}},
    "hooks": {"beforeTool": ["pol_any"]},
    "sandbox": {"image": "python", "network": {"allow": ["files.example.com"]}},
}


def overreaching(messages: list[Json], tools: list[Json]) -> Answer:
    if _drafted(messages) is not None:
        return Structured({"reply": "Drafted.", "spec": OVERREACH})
    return scripted(messages, tools)


MISSHAPEN: dict[str, Any] = {
    **{k: v for k, v in DRAFTED_SPEC.items() if k != "role"},
    "instructions": {"overview": "Answer loan questions."},
    "output": {"channels": ["chat"], "format": "text"},
}


def misshapen(messages: list[Json], tools: list[Json]) -> Answer:
    """A drafter that guesses the spec's shape on its first answer, as a small real model did, and keeps to the
    schema once the turn's answer check names what is wrong."""
    if _drafted(messages) is not None:
        return Structured({"reply": "Drafted.", "spec": MISSHAPEN})
    if last_user_text(messages).endswith("Answer again, matching the schema."):
        return Structured({"reply": "Drafted.", "spec": OVERREACH})
    return scripted(messages, tools)


def revising(messages: list[Json], tools: list[Json]) -> Answer:
    """A drafter that rewrites every part on a revise, the accepted and skipped ones included."""
    body = _drafted(messages)
    if body is None:
        return scripted(messages, tools)
    spec: dict[str, Any] = {**DRAFTED_SPEC, "agents": [{"id": "ag_dispute", "use": "tool"}]}
    if body.get("draft"):
        spec["instructions"] = "Rewritten by the drafter."
    return Structured({"reply": "Drafted.", "spec": spec})


def looping(messages: list[Json], tools: list[Json]) -> Answer:
    if "find_tools" in tool_names(tools):
        return Reply(tool_calls=[ToolCall("find_tools", {"query": f"loan {len(messages)}"})])
    return "Still looking."


def searching_twice(messages: list[Json], tools: list[Json]) -> Answer:
    """A drafter that makes one search twice and then another, for as long as it is offered them; its reply names the
    searches it made."""
    made = sum(m.get("role") == "tool" for m in messages)
    if made < 3 and "find_tools" in tool_names(tools):
        name = "find_tools" if made < 2 else "find_skills"
        return Reply(tool_calls=[ToolCall(name, {"query": "loan"}, id=f"c{made}")])
    return Structured({"reply": f"{made} searches", "spec": DRAFTED_SPEC})


def acting(messages: list[Json], tools: list[Json]) -> Answer:
    """A tried agent that places a hold when asked and hands severe reports to the dispute desk."""
    offered, said = tool_names(tools), last_user_text(messages)
    if plan_first_refused(messages) or trailing_tool_results(messages):
        return scripted(messages, tools)
    if "place_hold" in offered and "Place a hold" in said:
        return Reply(tool_calls=[ToolCall("place_hold", {"accountId": "ACC-1"})])
    if "hand_over" in offered and "severe" in said:
        return Reply(tool_calls=[ToolCall("hand_over", {"agentId": "ag_dispute", "message": "A severe report."})])
    return scripted(messages, tools)


@pytest.fixture
def script() -> Any:
    return scripted


@pytest.fixture
async def api(database_url: str, script: Any) -> AsyncIterator[AsyncClient]:
    async with platform_through_gateway(database_url, script) as c:
        # The test gateway prices its alias at a dollar per thousand tokens, so a call reserves about a dollar.
        rt_of(c).settings = rt_of(c).settings.model_copy(update={"agents_builder_budget_usd": CAP})
        yield c


async def _rows(c: AsyncClient) -> dict[str, int]:
    tables = [*metadata.sorted_tables, *engine_metadata.sorted_tables]
    async with rt_of(c).db.begin() as conn:
        return {
            t.name: int((await conn.execute(sa.select(sa.func.count()).select_from(t))).scalar_one()) for t in tables
        }


def _section(body: Any, name: str) -> Any:
    return next(s for s in body["sections"] if s["name"] == name)


@pytest.mark.parametrize("script", [revising])
async def test_an_accepted_part_comes_back_unchanged_and_a_skipped_one_stays_empty(api: AsyncClient) -> None:
    first = await api.post(DRAFT, json={"description": ASK}, headers=BUILDER)
    assert first.status_code == 200, first.text
    draft = {**first.json()["data"]["spec"], "instructions": "Mine, as I wrote it."}
    body = {
        "description": ASK,
        "draft": draft,
        "accepted": ["instructions"],
        "skipped": ["helpers"],
        "message": "Again",
    }
    for _ in range(2):
        r = await api.post(DRAFT, json=body, headers=BUILDER)
        assert r.status_code == 200, r.text
        got = r.json()["data"]
        assert got["spec"]["instructions"] == "Mine, as I wrote it."
        assert _section(got, "instructions")["status"] == "unchanged"
        assert "agents" not in got["spec"] and _section(got, "helpers")["status"] == "empty"
        body["draft"] = got["spec"]


@pytest.mark.parametrize("script", [overreaching, misshapen])
async def test_a_draft_names_only_what_the_person_may_use_and_validates(api: AsyncClient) -> None:
    await move(rt_of(api), "ag_dispute", "team_fraud")
    r = await api.post(DRAFT, json={"description": ASK}, headers=BUILDER)
    assert r.status_code == 200, r.text
    got = r.json()["data"]
    spec = got["spec"]
    assert spec["toolIds"] == ["lookup_account", "place_hold"]
    assert "core_banking_close_loan" in _section(got, "tools")["why"]
    assert "agents" not in spec and "ag_dispute" in _section(got, "helpers")["why"]
    assert "budget" not in spec.get("limits", {}) and _section(got, "limits")["why"]
    assert "hooks" not in spec and _section(got, "hooks")["why"] == "Set by a security admin."
    assert "network" not in spec.get("sandbox", {}) and "Sandbox tab" in _section(got, "sandbox")["why"]
    tests = _section(got, "tests")["why"]
    assert "a change that pauses for approval" in tests and "a refusal" in tests, tests
    checked = await api.post("/v1/agents/spec/validate", json={"spec": spec}, headers=BUILDER)
    assert checked.json()["data"]["ok"] is True, checked.text


def rule_breaking(messages: list[Json], tools: list[Json]) -> Answer:
    """A drafter whose first answer breaks a spec rule (a hand-over helper without the swarm loop), and which fixes it
    when the problems are sent back."""
    body = _drafted(messages)
    if body is None:
        return scripted(messages, tools)
    fixed = str(body.get("message") or "").startswith("Fix these problems")
    helper: Json = {"id": "ag_dispute", "use": "tool" if fixed else "handoff"}
    spec: Json = {**DRAFTED_SPEC, "agents": [helper]}
    return Structured({"reply": "Drafted.", "spec": spec})


@pytest.mark.parametrize("script", [rule_breaking])
async def test_a_draft_that_breaks_a_rule_goes_back_to_the_drafter_once(api: AsyncClient) -> None:
    r = await api.post(DRAFT, json={"description": ASK}, headers=BUILDER)
    assert r.status_code == 200, r.text
    got = r.json()["data"]
    assert _section(got, "helpers")["status"] == "proposed", _section(got, "helpers")
    assert got["spec"]["agents"] == [{"id": "ag_dispute", "use": "tool"}]
    checked = await api.post("/v1/agents/spec/validate", json={"spec": got["spec"]}, headers=BUILDER)
    assert checked.json()["data"]["ok"] is True, checked.text


def rule_breaking_then_down(messages: list[Json], tools: list[Json]) -> Answer:
    """The same first answer, and a provider that fails when the problems are sent back."""
    body = _drafted(messages)
    if body is not None and str(body.get("message") or "").startswith("Fix these problems"):
        raise RuntimeError("provider down")
    return rule_breaking(messages, tools)


@pytest.mark.parametrize("script", [rule_breaking_then_down])
async def test_a_re_ask_that_fails_keeps_the_first_draft(api: AsyncClient) -> None:
    r = await api.post(DRAFT, json={"description": ASK}, headers=BUILDER)
    assert r.status_code == 200, r.text
    got = r.json()["data"]
    assert _section(got, "helpers")["status"] == "needs_change", _section(got, "helpers")


async def test_a_draft_writes_nothing_and_needs_the_cell(api: AsyncClient) -> None:
    before = await _rows(api)
    assert (await api.post(DRAFT, json={"description": ASK}, headers=BUILDER)).status_code == 200
    assert await _rows(api) == before
    refused = await api.post(DRAFT, json={"description": ASK}, headers=VIEWER)
    assert refused.status_code == 403, refused.text
    other = await api.post(DRAFT, json={"description": ASK, "agentId": "ag_fraud"}, headers=VIEWER)
    assert other.status_code == 403, other.text


async def test_the_hourly_limit_counts_each_person(api: AsyncClient) -> None:
    # The gateway's budgets outlive a test, so this hour's drafts are counted for people no other test drafts as.
    first, second = who(f"usr_{uuid4().hex[:8]}", "builder"), who(f"usr_{uuid4().hex[:8]}", "builder")
    rt = rt_of(api)
    rt.settings = rt.settings.model_copy(update={"agents_drafts_per_hour": 2})
    codes = [(await api.post(DRAFT, json={"description": ASK}, headers=first)).status_code for _ in range(2)]
    third = await api.post(DRAFT, json={"description": ASK}, headers=first)
    assert codes == [200, 200] and third.status_code == 429, third.text
    error = third.json()["error"]
    assert error["code"] == "drafts_limit" and error["details"]["retryAt"].endswith(":00:00Z"), error
    assert (await api.post(DRAFT, json={"description": ASK}, headers=second)).status_code == 200


@pytest.mark.parametrize("script", [looping])
async def test_a_drafter_that_keeps_going_stops_at_its_limits(api: AsyncClient) -> None:
    rt = rt_of(api)
    rt.settings = rt.settings.model_copy(update={"agents_builder_max_steps": 3})
    r = await api.post(DRAFT, json={"description": ASK}, headers=BUILDER)
    assert r.status_code == 200, r.text
    usage, reply = r.json()["data"]["usage"], r.json()["data"]["reply"]
    assert usage["partial"] is True and 0 < usage["calls"] <= 3, usage
    assert Decimal(usage["costUsd"]) <= Decimal(str(CAP)) and reply.startswith(PARTIAL), (usage, reply)


@pytest.mark.parametrize("script", [searching_twice])
async def test_a_drafter_goes_on_after_one_repeat_with_the_tool_rules_on(api: AsyncClient) -> None:
    rt = rt_of(api)
    rt.catalog = rt.catalog.model_copy(update={"tool_rules": True})
    r = await api.post(DRAFT, json={"description": ASK}, headers=BUILDER)
    assert r.status_code == 200, r.text
    assert r.json()["data"]["reply"] == "3 searches", r.json()["data"]["reply"]


@pytest.mark.parametrize("script", [acting])
async def test_a_try_never_sends_a_write_and_keeps_no_thread(api: AsyncClient) -> None:
    # An ungated write: the kernel would send it at once, so only the try's own tool port stands between it and the
    # system. The catalogue's list is the one the directory and the executor read.
    tools = rt_of(api).catalog.tools
    i = next(n for n, t in enumerate(tools) if t.name == "place_hold")
    gated, tools[i] = tools[i], tools[i].model_copy(update={"requires_approval": False})
    try:
        spec = {**DRAFTED_SPEC, "toolIds": ["place_hold"], "loop": {"kind": "single"}}
        before = await _rows(api)
        r = await api.post(TRY, json={"spec": spec, "say": "Place a hold on ACC-1"}, headers=BUILDER)
        assert r.status_code == 200, r.text
        got = r.json()["data"]
        assert got["wouldPause"]["tool"] == "place_hold", got
        holds = [e for e in got["events"] if e["type"] == "tool_call" and e["name"] == "place_hold"]
        assert holds and all(e["status"] != "ok" for e in holds), got["events"]
        assert await _rows(api) == before
    finally:
        tools[i] = gated


@pytest.mark.parametrize("script", [acting])
async def test_a_try_shows_the_hand_over_and_runs_no_target(api: AsyncClient) -> None:
    spec = {**DRAFTED_SPEC, "agents": [{"id": "ag_dispute", "use": "handoff"}], "loop": {"kind": "swarm"}}
    r = await api.post(TRY, json={"spec": spec, "say": "A severe report: my card was stolen"}, headers=BUILDER)
    assert r.status_code == 200, r.text
    got = r.json()["data"]
    handoffs = [e for e in got["events"] if e["type"] == "handoff"]
    assert handoffs == [
        {"type": "handoff", "to": "ag_dispute", "toName": handoffs[0]["toName"], "message": "A severe report."}
    ]
    assert got["handoff"]["to"] == "ag_dispute"
    assert turn_from_test({"reply": got["reply"], "handoff": got["handoff"]}).handoff == "ag_dispute"


def _author() -> dict[str, str]:
    """A custom role that may create agents but holds no tools or knowledge cell, as a workspace may define."""
    claims: dict[str, Any] = {
        "sub": "usr_author",
        "email": "author@harborpine.example",
        "name": "author",
        "kind": "person",
        "security_team": "team_security",
        "aud": ["agents"],
        "tenant_id": "local",
        "team_ids": ["team_ops"],
        "access": {"team_ops": ["agent_author"]},
        "perm_version": 1,
    }
    return {"Authorization": f"Bearer {mint(claims, PLATFORM, ttl_s=TEST_TOKEN_TTL_S)}", "X-Team-Id": "team_ops"}


async def test_a_spec_grants_nothing_its_creator_may_not_grant(
    api: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fetch(_t: str, _v: int, _ids: list[str]) -> dict[str, Iterable[Grant]]:
        return {"agent_author": [("agents", "view", "all"), ("agents", "create", "all"), ("agents", "edit", "all")]}

    monkeypatch.setattr(DEFAULT, "grids", Grids(fetch=fetch))
    await DEFAULT.grids.load("local", 1, ["agent_author"])
    before = await _rows(api)
    named = {**DRAFTED_SPEC, "toolIds": ["lookup_account"]}
    checked = (await api.post("/v1/agents/spec/validate", json={"spec": named}, headers=_author())).json()["data"]
    assert not checked["ok"] and [p["code"] for p in checked["problems"]] == ["grant_refused"], checked
    refused = await api.post("/v1/agents", json={"spec": named}, headers=_author())
    assert refused.status_code == 403, refused.text
    error = refused.json()["error"]
    assert error["code"] == "grant_refused" and error["details"]["problems"][0]["path"] == "/toolIds/0", error
    assert await _rows(api) == before
    made = await api.post("/v1/agents", json={"spec": DRAFTED_SPEC}, headers=_author())
    assert made.status_code == 201, made.text
    # A part the agent already holds stays: the author saves another tab of an agent a builder gave a tool.
    path = f"/v1/agents/{made.json()['data']['id']}/spec"

    async def save(spec: dict[str, Any], headers: dict[str, str]) -> Any:
        read = (await api.get(path, headers=headers)).json()["data"]
        return await api.put(
            path, json={"spec": spec, "baseVersion": read["version"], "baseDigest": read["digest"]}, headers=headers
        )

    assert (given := await save(named, BUILDER)).status_code == 200, given.text
    assert (kept := await save({**named, "role": "Quotes payoffs."}, _author())).status_code == 200, kept.text
    added = await save({**named, "toolIds": ["lookup_account", "place_hold"]}, _author())
    assert added.status_code == 403 and added.json()["error"]["details"]["problems"][0]["path"] == "/toolIds/1", (
        added.text
    )


async def test_hooks_hosts_and_a_raised_budget_need_their_grant(
    api: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fetch(_t: str, _v: int, _ids: list[str]) -> dict[str, Iterable[Grant]]:
        return {"agent_author": [("agents", "view", "all"), ("agents", "create", "all"), ("agents", "edit", "all")]}

    monkeypatch.setattr(DEFAULT, "grids", Grids(fetch=fetch))
    await DEFAULT.grids.load("local", 1, ["agent_author"])
    reach: dict[str, Any] = {
        **DRAFTED_SPEC,
        "hooks": {"beforeTool": ["pol_any"]},
        "sandbox": {"image": "python", "network": {"allow": ["api.example.com"]}},
        "limits": {"budget": {"ceilingUsd": 2.0}},
    }
    checked = (await api.post("/v1/agents/spec/validate", json={"spec": reach}, headers=_author())).json()["data"]
    refused = sorted(p["path"] for p in checked["problems"] if p["code"] == "grant_refused")
    assert refused == ["/hooks/beforeTool/0", "/limits/budget/ceilingUsd", "/sandbox/network/allow/0"], checked
    made = await api.post("/v1/agents", json={"spec": reach}, headers=_author())
    assert made.status_code == 403 and made.json()["error"]["code"] == "grant_refused", made.text
    # A budget the newest version already holds stays; raising it is refused.
    plain = await api.post("/v1/agents", json={"spec": DRAFTED_SPEC}, headers=_author())
    path = f"/v1/agents/{plain.json()['data']['id']}/spec"

    async def save(spec: dict[str, Any], headers: dict[str, str]) -> Any:
        read = (await api.get(path, headers=headers)).json()["data"]
        return await api.put(
            path, json={"spec": spec, "baseVersion": read["version"], "baseDigest": read["digest"]}, headers=headers
        )

    budget = {**DRAFTED_SPEC, "limits": {"budget": {"ceilingUsd": 2.0}}}
    assert (given := await save(budget, BUILDER)).status_code == 200, given.text
    assert (kept := await save({**budget, "role": "Quotes payoffs."}, _author())).status_code == 200, kept.text
    raised = await save({**budget, "limits": {"budget": {"ceilingUsd": 5.0}}}, _author())
    assert raised.status_code == 403, raised.text
