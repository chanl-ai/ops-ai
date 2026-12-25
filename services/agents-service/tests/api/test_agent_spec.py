"""The agent spec routes (docs/design/agents-v2/agent-spec-file.md), by failure mode: an applied file reads back
different from what was applied; a bad spec is saved, or refused without the field's path; a diff does not name the
section that changed; a draft whose spec stopped validating after its save is published; another tenant's agent is
read or written through the spec routes."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import yaml
from httpx import AsyncClient

from ops_agents.api.deps import Runtime
from ops_agents.api.model_aliases import StaticModelAliases
from ops_identity.testing import TEST_TOKEN_TTL_S
from ops_policy import mint
from ops_service_kit.http import Json
from tests.api.test_agent_registry import _app  # pyright: ignore[reportPrivateUsage]
from tests.api.test_guardrail_switch import DEV_AGENTS
from tests.api.test_registry_tenant_pins import PLATFORM, TEAM, person, published_agent, started, tenants

DESIGN = Path(__file__).parents[4] / "docs" / "design" / "agents-v2"
# The one knob the examples and the agent page set, as a catalogued model offers it.
TEMPERATURE: Json = {"type": "object", "properties": {"temperature": {"type": "number", "minimum": 0, "maximum": 2}}}
# The examples' tools and knowledge bases, as the fixture catalogue names its own.
RECORDS = {
    "core_banking.get_loan": "lookup_account",
    "core_banking.list_payments": "lookup_customer",
    "core_banking.post_payoff_quote": "place_wire_hold",
    "itsm.search_tickets": "search_customers",
    "itsm.create_ticket": "request_document",
    "directory.get_user": "get_customer",
    "kb_lending_policy": "kb_lending",
    "kb_it_runbooks": "kb_support",
}


def _mapped(value: Any, ids: dict[str, str]) -> Any:
    if isinstance(value, dict):
        return {k: _mapped(v, ids) for k, v in cast(dict[str, Any], value).items()}
    if isinstance(value, list):
        return [_mapped(v, ids) for v in cast(list[Any], value)]
    return ids.get(value, value) if isinstance(value, str) else value


def _ok(r: Any, status: int = 200) -> Any:
    assert r.status_code == status, r.text
    return r.json()["data"]


async def _records(client: AsyncClient, rt: Runtime, tenant: str) -> dict[str, str]:
    """The records the examples name, made in `tenant`: helper agents, a skill and two guardrails, each published."""
    rt.model_aliases = StaticModelAliases({"chat-default", "chat-fallback"}, TEMPERATURE)
    who = person(tenant)
    ids = dict(RECORDS)
    for helper in ("ag_credit_policy", "ag_payoff_calculator", "ag_access_requests", "ag_device_support"):
        ids[helper] = await published_agent(client, rt, tenant, helper.removeprefix("ag_").replace("_", " ").title())
    skill = {
        "name": f"Payoff quote {tenant}",
        "useWhen": "A loan officer asks for the amount that pays a loan off on a given day.",
        "instructions": "Look the loan up, then state the payoff amount and the date it holds to.",
        "toolIds": ["lookup_account"],
        "knowledgeBases": ["kb_lending"],
        "guardrails": ["Never quote a figure the core banking system did not return"],
    }
    sid = _ok(await client.post("/v1/skills", json=skill, headers=who), 201)["id"]
    _ok(await client.post(f"/v1/skills/{sid}/publish-requests", json={"note": ""}, headers=who), 201)
    ids["sk_payoff_quote"] = sid
    for gid, topic in (("gr_no_investment_advice", "investment advice"), ("gr_no_password_sharing", "passwords")):
        rule = {"name": f"No {topic} {tenant}", "topics": [topic], "message": f"I can't help with {topic}."}
        made = _ok(await client.post("/v1/guardrails", json=rule, headers=who), 201)["id"]
        _ok(await client.post(f"/v1/guardrails/{made}/publish-requests", json={"version": 1}, headers=who), 201)
        ids[gid] = made
    return ids


def hooks_setter(tenant: str) -> dict[str, str]:
    """A builder who also admins the Security team: the examples carry hooks, which only a Security admin grants."""
    claims = {
        "sub": f"usr_{tenant}",
        "email": f"builder@{tenant}.example",
        "name": "Pat",
        "kind": "person",
        "security_team": "team_security",
        "aud": ["agents"],
        "tenant_id": tenant,
        "team_ids": [TEAM, "team_security"],
        "roles": {TEAM: "builder", "team_security": "admin"},
    }
    return {"Authorization": f"Bearer {mint(claims, PLATFORM, ttl_s=TEST_TOKEN_TTL_S)}", "X-Team-Id": TEAM}


def _example(name: str, ids: dict[str, str]) -> dict[str, Any]:
    raw = yaml.safe_load((DESIGN / name).read_text())
    spec = cast(dict[str, Any], _mapped(raw, ids))
    # The records made here are at version 1.
    for key in ("skills", "guardrails"):
        refs = cast(list[Any], spec.get(key) or [])
        for item in refs:
            if isinstance(item, dict) and "version" in item:
                item["version"] = 1
    # The command line uploads a local file and sends its id; the server never stores `from`.
    sandbox = cast(dict[str, Any], spec.get("sandbox") or {})
    for f in cast(list[dict[str, Any]], sandbox.get("files") or []):
        f["fileId"] = "fil_parse_syslog"
        del f["from"]
    return spec


async def _new_agent(client: AsyncClient, who: dict[str, str], name: str) -> dict[str, Any]:
    made = _ok(await client.post("/v1/agents", json={"name": name, "role": "Drafted"}, headers=who), 201)
    return cast(dict[str, Any], _ok(await client.get(f"/v1/agents/{made['id']}/spec", headers=who)))


async def _apply(client: AsyncClient, who: dict[str, str], view: dict[str, Any], spec: dict[str, Any]) -> Any:
    body = {"spec": spec, "baseVersion": view["version"], "baseDigest": view["digest"]}
    return await client.put(f"/v1/agents/{view['agentId']}/spec", json=body, headers=who)


async def test_both_examples_validate_and_read_back_as_applied(database_url: str) -> None:
    a, _ = tenants()
    async with started(database_url) as (client, rt):
        ids = await _records(client, rt, a)
        who = hooks_setter(a)
        for name in ("agent-spec-loan-ops.yaml", "agent-spec-it-helpdesk.yaml"):
            spec = _example(name, ids)
            checked = _ok(await client.post("/v1/agents/spec/validate", json={"spec": spec}, headers=who))
            assert checked["ok"], (name, checked["problems"])
            view = await _new_agent(client, who, spec["name"])
            _ok(await _apply(client, who, view, spec))
            back = _ok(await client.get(f"/v1/agents/{view['agentId']}/spec", headers=who))
            assert {k: v for k, v in back["spec"].items() if k != "governance"} == {**spec, "id": view["agentId"]}, name
            # The exported file, naming other people and another class: nothing to change, and a save takes none.
            other = {"owner": "a@harborpine.example", "sponsor": "b@harborpine.example", "dataClass": "restricted"}
            exported = {**back["spec"], "governance": other}
            path = f"/v1/agents/{view['agentId']}/spec"
            assert _ok(await client.post(f"{path}/diff", json={"spec": exported}, headers=who))["changes"] == [], name
            again = _ok(await _apply(client, who, back, exported))
            assert again["spec"] == back["spec"], name
            # The console's editor reads the same version.
            agent = _ok(await client.get(f"/v1/agents/{view['agentId']}", headers=who))
            assert agent["digest"] == again["digest"]


async def test_a_bad_spec_is_refused_with_the_field_path_and_nothing_is_saved(database_url: str) -> None:
    a, _ = tenants()
    async with started(database_url) as (client, rt):
        rt.model_aliases = StaticModelAliases({"chat-default"}, TEMPERATURE)
        who = person(a)
        view = await _new_agent(client, who, "Claims intake")
        spec = {
            "apiVersion": "ops.ai/v2",
            "name": "Claims intake",
            "role": "Opens insurance claims from a policyholder's first report.",
            "toolIds": ["lookup_customer", "claims.open_claim"],
            "loop": {"kind": "supervisor", "maxStepz": 4},
        }
        refused = await _apply(client, who, view, spec)
        assert refused.status_code == 422, refused.text
        error = refused.json()["error"]
        assert error["code"] == "spec_invalid"
        assert {(p["path"], p["code"]) for p in error["details"]["problems"]} == {("/loop/maxStepz", "schema")}
        del cast(dict[str, Any], spec["loop"])["maxStepz"]
        refused = await _apply(client, who, view, spec)
        assert refused.status_code == 422, refused.text
        assert [(p["path"], p["code"]) for p in refused.json()["error"]["details"]["problems"]] == [
            ("/toolIds/1", "unknown_tool")
        ]
        after = _ok(await client.get(f"/v1/agents/{view['agentId']}/spec", headers=who))
        assert (after["version"], after["digest"]) == (view["version"], view["digest"])


async def test_a_diff_names_the_section_that_changed(database_url: str) -> None:
    a, _ = tenants()
    async with started(database_url) as (client, rt):
        ids = await _records(client, rt, a)
        who = hooks_setter(a)
        spec = _example("agent-spec-loan-ops.yaml", ids)
        view = await _new_agent(client, who, spec["name"])
        _ok(await _apply(client, who, view, spec))
        changed = {**spec, "limits": {"budget": {"defaultUsd": 0.5, "ceilingUsd": 3.0}}}
        found = _ok(await client.post(f"/v1/agents/{view['agentId']}/spec/diff", json={"spec": changed}, headers=who))
        assert [(c["op"], c["path"], c["before"], c["after"]) for c in found["changes"]] == [
            ("replace", "/limits/budget/ceilingUsd", 2.0, 3.0)
        ]


async def test_a_draft_whose_helper_is_gone_is_not_published(database_url: str) -> None:
    a, _ = tenants()
    async with started(database_url) as (client, rt):
        ids = await _records(client, rt, a)
        who = hooks_setter(a)
        spec = _example("agent-spec-loan-ops.yaml", ids)
        view = await _new_agent(client, who, spec["name"])
        saved = _ok(await _apply(client, who, view, spec))
        gone = await client.delete(f"/v1/agents/{ids['ag_payoff_calculator']}", headers=who)
        assert gone.status_code == 204, gone.text
        asked = await client.post(
            f"/v1/agents/{view['agentId']}/publish-requests", json={"version": saved["version"]}, headers=who
        )
        assert asked.status_code == 422, asked.text
        assert asked.json()["error"]["code"] == "cannot_publish"
        assert "/agents/1/id, helper_unknown" in asked.json()["error"]["message"]


async def test_another_tenants_agent_is_not_found_on_every_spec_route(database_url: str) -> None:
    a, b = tenants()
    async with started(database_url) as (client, rt):
        rt.model_aliases = StaticModelAliases({"chat-default"}, TEMPERATURE)
        view = await _new_agent(client, person(a), "Shipment tracker")
        theirs = person(b)
        spec = {"apiVersion": "ops.ai/v2", "name": "Shipment tracker", "role": "Tracks freight shipments."}
        path = f"/v1/agents/{view['agentId']}/spec"
        read = await client.get(path, headers=theirs)
        assert read.status_code == 404, read.text
        write = await _apply(client, theirs, view, spec)
        assert write.status_code == 404, write.text
        compared = await client.post(f"{path}/diff", json={"spec": spec}, headers=theirs)
        assert compared.status_code == 404, compared.text
        mine = _ok(await client.get(path, headers=person(a)))
        assert (mine["version"], mine["digest"]) == (view["version"], view["digest"])


async def test_a_brief_saved_through_the_spec_is_the_prompt_the_runtime_reads(database_url: str) -> None:
    a, _ = tenants()
    async with started(database_url) as (client, rt):
        rt.model_aliases = StaticModelAliases({"chat-default"}, TEMPERATURE)
        who = person(a)
        view = await _new_agent(client, who, "Card disputes")
        brief = {
            "sections": [
                {"kind": "purpose", "heading": "Purpose", "text": "Opens a dispute for a card charge."},
                {"kind": "tone", "heading": "Tone", "text": "Plain and short."},
            ]
        }
        spec = {"apiVersion": "ops.ai/v2", "name": "Card disputes", "role": "Drafted", "brief": brief}
        _ok(await _apply(client, who, view, {**spec, "promptMode": "brief"}))
        aid = view["agentId"]
        agent = _ok(await client.get(f"/v1/agents/{aid}", headers=who))
        prompt = _ok(await client.get(f"/v1/agents/{aid}/prompt", headers=who))["text"]
        assert agent["promptMode"] == "brief", agent.get("promptMode")
        assert agent["brief"]["purpose"] == "Opens a dispute for a card charge."
        assert [(s["kind"], s["text"]) for s in agent["brief"]["sections"]] == [("tone", "Plain and short.")]
        assert "Opens a dispute for a card charge." in prompt and "Plain and short." in prompt, prompt
        back = _ok(await client.get(f"/v1/agents/{aid}/spec", headers=who))
        assert back["spec"]["brief"] == brief and back["spec"]["promptMode"] == "brief"
        # A list heading holds one item a line, and the brief saves back unchanged.
        never = {"sections": [{"kind": "never", "heading": "Never", "text": "Never quote a fee"}]}
        _ok(await _apply(client, who, back, {**back["spec"], "role": "Answers card questions.", "brief": never}))
        read = _ok(await client.get(f"/v1/agents/{aid}/spec", headers=who))
        assert [(s["kind"], s["text"]) for s in read["spec"]["brief"]["sections"]] == [("never", "Never quote a fee")]
        assert "instructions" not in read["spec"], read["spec"]
        again = _ok(await _apply(client, who, read, read["spec"]))
        assert _ok(await client.get(f"/v1/agents/{aid}", headers=who))["brief"]["never"] == ["Never quote a fee"]
        assert again["spec"]["brief"] == read["spec"]["brief"]
        # Validate refuses what the save would: a goal longer than the brief holds, at its section.
        long_goal = {**spec, "brief": {"sections": [{"kind": "goal", "heading": "Goal", "text": "x" * 700}]}}
        checked = _ok(await client.post("/v1/agents/spec/validate", json={"spec": long_goal}, headers=who))
        assert [(p["path"], p["code"]) for p in checked["problems"]] == [("/brief/sections/0", "brief_section")]


async def test_every_field_the_agent_page_saves_survives_a_spec_round_trip(database_url: str) -> None:
    a, _ = tenants()
    async with started(database_url) as (client, rt):
        rt.model_aliases = StaticModelAliases({"chat-default"}, TEMPERATURE)
        who = person(a)
        view = await _new_agent(client, who, "Wire transfers")
        aid = view["agentId"]
        # Each draft field of the agent page at its home in the spec (g-sdk-cli.html, part 4).
        page = {
            **view["spec"],
            "model": "chat-default",
            "modelSettings": {"temperature": 0.1, "thinking": "high"},
            "privacy": {"maskPersonalData": False},
            "whenUnsure": "ask",
            "guardrails": {"rules": [], "blockedTopics": ["crypto"]},
            "loop": {"kind": "auto", "maxSteps": 9, "maxToolCalls": 6, "parallelReads": False},
            "limits": {
                "allowedModels": ["chat-default"],
                "temperature": {"min": 0.1, "max": 0.9},
                "publicKeyMay": ["tools", "budget"],
                "callersMayAddInstructions": True,
                "conversationBudget": {"maxModelCalls": 40, "maxCostUsd": 2.5},
            },
        }
        _ok(await _apply(client, who, view, page))
        keys = ("guardrails", "limits", "patterns", "modelSettings", "model")
        before = _ok(await client.get(f"/v1/agents/{aid}", headers=who))
        read = _ok(await client.get(f"/v1/agents/{aid}/spec", headers=who))
        _ok(await _apply(client, who, read, read["spec"]))
        after = _ok(await client.get(f"/v1/agents/{aid}", headers=who))
        assert before["guardrails"] == {
            "redactPii": False,
            "maxToolCallsPerTurn": 6,
            "maxModelCallsPerTurn": 9,
            "maxModelCallsPerConversation": 40,
            "maxCostPerConversation": 2.5,
            "whenUnsure": "ask",
            "blockedTopics": ["crypto"],
        }, before["guardrails"]
        assert before["patterns"] == {"thinking": "high", "parallelReads": False}, before["patterns"]
        assert before["limits"]["temperature"] == {"min": 0.1, "max": 0.9, "default": 0.1}, before["limits"]
        assert {k: after.get(k) for k in keys} == {k: before.get(k) for k in keys}, json.dumps(
            [{k: (before.get(k), after.get(k)) for k in keys if before.get(k) != after.get(k)}, read["spec"]]
        )
        # The patterns have their place in the document, and a save there is what the runtime reads.
        assert read["spec"]["modelSettings"].get("thinking") == "high", read["spec"]
        assert read["spec"]["loop"].get("parallelReads") is False, read["spec"]
        moved = _ok(await client.get(f"/v1/agents/{aid}/spec", headers=who))
        spec = {**moved["spec"], "modelSettings": {"thinking": "low"}, "loop": {"kind": "auto"}}
        _ok(await _apply(client, who, moved, spec))
        saved = _ok(await client.get(f"/v1/agents/{aid}", headers=who))
        assert saved["patterns"] == {"thinking": "low", "parallelReads": True}, saved["patterns"]
        assert "thinking" not in saved["modelSettings"], saved["modelSettings"]
        bad = {**spec, "modelSettings": {"thinking": "hardest"}}
        checked = _ok(await client.post("/v1/agents/spec/validate", json={"spec": bad}, headers=who))
        assert [p["path"] for p in checked["problems"]] == ["/modelSettings/thinking"], checked


class _TemperatureAliases(StaticModelAliases):
    """Aliases whose model takes temperature, as a catalogued model does."""

    async def knobs(self, alias: str) -> Json:
        found = await super().knobs(alias)
        schema: Json = {"type": "number", "title": "Temperature", "minimum": 0, "maximum": 2}
        knobs: Json = {"type": "object", "additionalProperties": False, "properties": {"temperature": schema}}
        return {**found, "knobs": knobs}


async def test_a_model_temperature_outside_the_callers_range_is_refused_not_clamped(database_url: str) -> None:
    a, _ = tenants()
    async with started(database_url) as (client, rt):
        rt.model_aliases = _TemperatureAliases({"chat-default"})
        who = person(a)
        view = await _new_agent(client, who, "Card disputes")
        limits = {**view["spec"].get("limits", {}), "temperature": {"min": 0, "max": 0.7}}
        spec = {**view["spec"], "model": "chat-default", "modelSettings": {"temperature": 0.9}, "limits": limits}
        refused = await _apply(client, who, view, spec)
        assert refused.status_code == 422 and "limits.temperature.default" in refused.text, refused.text
        after = _ok(await client.get(f"/v1/agents/{view['agentId']}/spec", headers=who))
        assert after["version"] == view["version"], "nothing was saved"


async def test_create_from_a_spec_makes_the_agent_in_one_call_or_nothing(database_url: str) -> None:
    a, _ = tenants()
    async with started(database_url) as (client, rt):
        rt.model_aliases = StaticModelAliases({"chat-default"}, TEMPERATURE)
        who = person(a)
        spec = {
            "apiVersion": "ops.ai/v2",
            "name": "Payoff quotes",
            "role": "Quotes loan payoff amounts.",
            "model": "chat-default",
            "whenUnsure": "ask",
            "brief": {"sections": [{"kind": "never", "heading": "Never", "text": "Never waive a fee"}]},
        }
        made = _ok(await client.post("/v1/agents", json={"spec": spec}, headers=who), 201)
        read = _ok(await client.get(f"/v1/agents/{made['id']}/spec", headers=who))
        assert (read["version"], read["spec"]["name"], read["spec"]["whenUnsure"]) == (1, "Payoff quotes", "ask")
        assert read["spec"]["brief"] == spec["brief"]
        before = _ok(await client.get("/v1/agents", headers=who))
        bad = {**spec, "name": "Second", "toolIds": ["no.such_tool"]}
        refused = await client.post("/v1/agents", json={"spec": bad}, headers=who)
        assert refused.status_code == 422, refused.text
        problems = refused.json()["error"]["details"]["problems"]
        assert [(p["path"], p["code"]) for p in problems] == [("/toolIds/0", "unknown_tool")]
        assert len(_ok(await client.get("/v1/agents", headers=who))) == len(before)


async def test_a_patch_with_a_behaviour_field_is_sent_to_the_spec_and_a_rename_still_saves(database_url: str) -> None:
    a, _ = tenants()
    async with started(database_url) as (client, _rt):
        who = person(a)
        view = await _new_agent(client, who, "Card disputes")
        aid = view["agentId"]
        cur = _ok(await client.get(f"/v1/agents/{aid}", headers=who))
        base = {"baseVersion": cur["version"], "baseDigest": cur["digest"]}
        refused = await client.patch(f"/v1/agents/{aid}", json={"instructions": "Be brief.", **base}, headers=who)
        assert refused.status_code == 422 and refused.json()["error"]["code"] == "use_spec", refused.text
        assert refused.json()["error"]["details"]["fields"] == ["instructions"], refused.text
        renamed = _ok(await client.patch(f"/v1/agents/{aid}", json={"name": "Card disputes desk", **base}, headers=who))
        assert renamed["name"] == "Card disputes desk"


async def test_thinking_and_parallel_reads_saved_through_the_spec_reach_the_agent(database_url: str) -> None:
    a, _ = tenants()
    async with started(database_url) as (client, _rt):
        who = person(a)
        view = await _new_agent(client, who, "Payroll questions")
        spec = {**view["spec"], "modelSettings": {"thinking": "high"}, "loop": {"kind": "auto", "parallelReads": False}}
        _ok(await _apply(client, who, view, spec))
        agent = _ok(await client.get(f"/v1/agents/{view['agentId']}", headers=who))
        assert agent["patterns"] == {"thinking": "high", "parallelReads": False}, agent["patterns"]
        assert "thinking" not in (agent.get("modelSettings") or {}), agent.get("modelSettings")
        back = _ok(await client.get(f"/v1/agents/{view['agentId']}/spec", headers=who))["spec"]
        assert back["modelSettings"] == {"thinking": "high"} and back["loop"]["parallelReads"] is False, back


async def test_every_seeded_agents_spec_saves_back_as_read(tmp_path: Path) -> None:
    """Any tab saves the whole spec it read, so a spec the read builds from a stored agent must pass the save's own
    rules: a value the read writes that the save refuses leaves that agent unsavable from every tab."""
    seeded = [a["id"] for a in json.loads(DEV_AGENTS.read_text())]
    refused: dict[str, Any] = {}
    async with _app(str(tmp_path / "db.sqlite"), agents_seed_file=DEV_AGENTS) as c:
        for aid in seeded:
            view = _ok(await c.get(f"/v1/agents/{aid}/spec"))
            body = {"spec": view["spec"], "baseVersion": view["version"], "baseDigest": view["digest"]}
            r = await c.put(f"/v1/agents/{aid}/spec", json=body)
            if r.status_code != 200:
                refused[aid] = r.json()["error"].get("details", {}).get("problems") or r.text[:200]
    assert "ag_policy" in seeded and not refused, refused


async def test_a_spec_s_eval_cases_are_what_a_kept_run_scores_and_the_publish_gate_reads(database_url: str) -> None:
    a, _ = tenants()
    async with started(database_url) as (client, rt):
        rt.model_aliases = StaticModelAliases({"chat-default"})
        who = person(a)
        case = {"name": "finds the loan", "say": "Where is my loan?", "expect": {"contains": ["payoff is 1,200"]}}
        spec = {
            "apiVersion": "ops.ai/v2",
            "name": "Loan desk",
            "role": "Answers loan questions.",
            "model": "chat-default",
            "evals": {"gate": {"passRate": 1}, "cases": [case]},
        }
        aid = _ok(await client.post("/v1/agents", json={"spec": spec}, headers=who), 201)["id"]
        # The Evals page lists the agent by its spec's cases before any run, as the gate counts them.
        listed = _ok(await client.get("/v1/assurance/suites", headers=who))["data"]
        assert [(s["asset"]["id"], s["cases"]) for s in listed] == [(aid, 1)], listed
        run = _ok(await client.post(f"/v1/agents/{aid}/eval-runs", json={"trigger": "cli"}, headers=who))
        assert [(r["caseName"], r["draft"]["status"]) for r in run["results"]] == [("finds the loan", "fail")], run
        assert run["gate"]["blocked"] is True, run["gate"]
        refused = await client.post(f"/v1/agents/{aid}/publish-requests", json={"version": 1}, headers=who)
        assert refused.status_code == 422, refused.text
        problems = refused.json()["error"]["details"]["problems"]
        assert [p["kind"] for p in problems] == ["eval_failed"], problems
        # The scripted model answers that it could not find the record; a case that expects that passes.
        read = _ok(await client.get(f"/v1/agents/{aid}/spec", headers=who))
        fixed = {**case, "expect": {"contains": ["could not find"], "notCalls": ["place_wire_hold"]}}
        saved = _ok(
            await _apply(client, who, read, {**spec, "toolIds": ["place_wire_hold"], "evals": {"cases": [fixed]}})
        )
        run = _ok(await client.post(f"/v1/agents/{aid}/eval-runs", json={}, headers=who))
        assert [r["draft"]["status"] for r in run["results"]] == ["pass"], run["results"]
        assert len(run["results"][0]["draft"]["checks"]) == 2
        published = await client.post(
            f"/v1/agents/{aid}/publish-requests", json={"version": saved["version"]}, headers=who
        )
        assert published.status_code == 201, published.text


async def test_the_agents_tool_settings_round_trip_and_a_viewer_cannot_change_them(database_url: str) -> None:
    # Fails when the settings are dropped on save or read (spec, agent detail), when an agent with none gains a
    # `tools` key on read (every unchanged spec would then differ), when the detail lacks the install default the
    # console shows, when a viewer's save is not refused, or when an agent searching all the team's knowledge with no
    # bases of its own does not read back as team-wide on the detail and the list row (its switch would show off).
    a, _ = tenants()
    async with started(database_url) as (client, rt):
        who = person(a)
        view = await _new_agent(client, who, "Wealth desk")
        assert "tools" not in view["spec"], view["spec"]
        default = rt.catalog.max_builtin_calls
        agent = _ok(await client.get(f"/v1/agents/{view['agentId']}", headers=who))
        assert agent["tools"] == {
            "pinned": [],
            "discoveryCap": None,
            "knowledgeSearch": None,
            "discoveryCapDefault": default,
        }, agent["tools"]
        tools = {"pinned": ["lookup_account"], "discoveryCap": 0, "knowledgeSearch": False}
        spec = {
            **view["spec"],
            "toolIds": ["lookup_account", "lookup_customer"],
            "tools": tools,
            "collections": [],
            "allTeamKnowledgeBases": True,
        }
        refused = await _apply(client, person(a, role="viewer"), view, spec)
        assert refused.status_code == 403, refused.text
        _ok(await _apply(client, who, view, spec))
        back = _ok(await client.get(f"/v1/agents/{view['agentId']}/spec", headers=who))
        assert back["spec"]["tools"] == tools, back["spec"]
        agent = _ok(await client.get(f"/v1/agents/{view['agentId']}", headers=who))
        assert agent["tools"] == {**tools, "discoveryCapDefault": default}, agent["tools"]
        assert (agent["collections"], agent["allTeamKnowledgeBases"]) == ([], True), agent
        rows = _ok(await client.get("/v1/agents", headers=who))["data"]
        assert [r["allTeamKnowledgeBases"] for r in rows if r["id"] == view["agentId"]] == [True], rows


async def test_a_pin_must_be_granted_the_cap_in_range_and_removing_a_grant_drops_its_pin(database_url: str) -> None:
    # Fails when a pin grants a tool the agent was not given, when a cap outside 0-20 is saved or refused without its
    # own code, or when removing a pinned grant is refused instead of taking the pin with it.
    a, _ = tenants()
    async with started(database_url) as (client, _rt):
        who = person(a)
        view = await _new_agent(client, who, "Trade desk")
        spec = {
            **view["spec"],
            "toolIds": ["lookup_account"],
            "tools": {"pinned": ["place_wire_hold"], "discoveryCap": 21},
        }
        refused = await _apply(client, who, view, spec)
        assert refused.status_code == 422, refused.text
        assert {(p["path"], p["code"]) for p in refused.json()["error"]["details"]["problems"]} == {
            ("/tools/pinned/0", "pin_not_granted"),
            ("/tools/discoveryCap", "discovery_cap_out_of_range"),
        }
        granted = {**spec, "tools": {"pinned": ["lookup_account"]}}
        saved = _ok(await _apply(client, who, view, granted))
        removed = {**saved["spec"], "toolIds": ["lookup_customer"]}
        saved = _ok(await _apply(client, who, saved, removed))
        pins = cast(list[str], cast(dict[str, Any], saved["spec"].get("tools") or {}).get("pinned") or [])
        assert "lookup_account" not in pins, saved["spec"]
