"""The Turn on window's "Give the team's assistant this app's read tools", by failure mode: the assistant gets the
app's write tools (other than those its skills name) or another app's tools; the app's skills are not pinned; a second
turn-on makes another version for nothing; someone who may not edit the team's agents changes the assistant; a
draft someone is editing is stepped over; and a default agent that is paused is replaced or brought back by it.
"""

from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace
from typing import Any, cast

import pytest

from ops_agents.activities.tool_directory import OperationRef
from ops_agents.api.agent_registry import registry
from ops_agents.api.ops_tools import ops_assistant_id
from ops_agents.store.team_defaults import TeamDefaults
from ops_agents.store.tenancy import LOCAL_TENANT, tenant_scope
from tests.api.test_team_default_agent import URL as DEFAULT_AGENT
from tests.api.test_team_default_agent import Stack, stack, start  # noqa: F401  # pyright: ignore[reportUnusedImport]
from tests.engine.test_lifecycle_rights import ADMIN, TENANT, VIEWER

URL = "/v1/team-assistant/app-tools"
AID = ops_assistant_id(LOCAL_TENANT, "team_ops")
SALESFORCE = "mod_plugin_salesforce"


def op(name: str, access: str, module: str) -> OperationRef:
    return OperationRef(name, name, access, {"type": "object"}, False, module, module)


class Directory:
    async def operations(self) -> list[OperationRef]:
        return [
            op("salesforce_query", "read", SALESFORCE),
            op("salesforce_get_record", "read", SALESFORCE),
            op("salesforce_update_record", "write", SALESFORCE),
            op("github_list_issues", "read", "mod_plugin_github"),
        ]


async def give(c: Any, headers: dict[str, str]) -> Any:
    return await c.post(URL, json={"moduleIds": [SALESFORCE]}, headers=headers)


async def test_the_assistant_gets_the_apps_read_tools_once_and_nothing_else(stack: Stack) -> None:  # noqa: F811
    c, rt = stack
    rt.tool_directory = Directory()
    await start(c, ADMIN)
    r = await give(c, ADMIN)
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert (data["state"], data["agentId"], data["tools"]) == (
        "given",
        AID,
        ["salesforce_get_record", "salesforce_query"],
    )
    live = rt.catalog.agent(AID)
    assert live is not None and {"salesforce_query", "salesforce_get_record"} <= set(live.tools), live
    assert not {"salesforce_update_record", "github_list_issues"} & set(live.tools), live.tools
    with tenant_scope(TENANT):
        before = (await registry(rt).row(AID)).version
    again = (await give(c, ADMIN)).json()["data"]
    with tenant_scope(TENANT):
        after = (await registry(rt).row(AID)).version
    assert again["state"] == "already" and before == after, again


async def test_someone_who_may_not_edit_agents_changes_nothing(stack: Stack) -> None:  # noqa: F811
    c, rt = stack
    rt.tool_directory = Directory()
    await start(c, ADMIN)
    r = await give(c, VIEWER)
    assert r.status_code == 403, r.text


async def test_a_draft_someone_is_editing_is_not_stepped_over(stack: Stack) -> None:  # noqa: F811
    c, rt = stack
    rt.tool_directory = Directory()
    await start(c, ADMIN)
    with tenant_scope(TENANT):
        reg = registry(rt)
        spec = dict((await reg.version(AID, cast(int, (await reg.row(AID)).published_version))).spec)
        await reg.save(AID, {**spec, "role": "Our desk helper"}, by="jane@harborpine.example")
    data = (await give(c, ADMIN)).json()["data"]
    live = rt.catalog.agent(AID)
    assert data["state"] == "waiting" and live is not None and "salesforce_query" not in live.tools, data


async def test_a_paused_default_agent_gets_the_tools_and_stays_the_default_and_paused(stack: Stack) -> None:  # noqa: F811
    c, rt = stack
    rt.tool_directory = Directory()
    assert (await c.put(DEFAULT_AGENT, json={"agentId": "ag_branch"}, headers=ADMIN)).status_code == 200
    paused = await c.post("/v1/agents/ag_branch/paused", json={"paused": True}, headers=ADMIN)
    assert paused.status_code == 200, paused.text
    data = (await give(c, ADMIN)).json()["data"]
    default = (await c.get(DEFAULT_AGENT, headers=ADMIN)).json()["data"]["agentId"]
    assert (data["agentId"], data["state"], default) == ("ag_branch", "given", "ag_branch"), data
    agent = (await c.get("/v1/agents/ag_branch", headers=ADMIN)).json()["data"]
    assert agent["paused"] and "salesforce_query" in agent["toolIds"], agent
    assert rt.catalog.agent("ag_branch") is None and rt.catalog.agent(AID) is None
    with tenant_scope(TENANT):
        await TeamDefaults(rt.db).set_agent("team_ops", "ag_deleted", by="test")
    assert (await give(c, ADMIN)).json()["data"]["agentId"] == AID, "a deleted default makes way"


def skill(tid: str, name: str, tools: list[str], source: str = "plugin:opsai.salesforce") -> dict[str, Any]:
    return {
        "source": source,
        "kind": "skill",
        "id": tid,
        "version": 1,
        "title": name,
        "requires": {"tools": tools},
        "body": {"name": name, "useWhen": f"When {name.lower()} helps", "instructions": f"How to use {name}."},
    }


def digested(t: dict[str, Any]) -> dict[str, Any]:
    """The template as tools-service lists it: with the digest of its body, which moves when the plugin changes it."""
    body = json.dumps(t["body"], sort_keys=True, separators=(",", ":")).encode()
    return {**t, "digest": hashlib.sha256(body).hexdigest()}


class Templates:
    """tools-service's plugin templates for the team: two skills the team can use, one naming a tool it lacks, and
    another plugin's skill that names no tool."""

    async def get(self, path: str, **_: Any) -> list[dict[str, Any]]:
        assert path == "/v1/plugin-templates"
        return [
            skill("salesforce-clients", "Salesforce clients", ["salesforce_query", "salesforce_get_record"]),
            skill(
                "salesforce-opportunities", "Salesforce opportunities", ["salesforce_query", "salesforce_update_record"]
            ),
            skill("salesforce-saving", "Salesforce saving", ["salesforce_save_records"]),
            skill("qa", "Clarifying questions", [], source="plugin:opsai.starters"),
        ]


async def test_turning_an_app_on_pins_its_skills_with_the_tools_they_name_once(stack: Stack) -> None:  # noqa: F811
    # Routing comes from the app's own skills: an app turned on gave the assistant tools but no way to use them.
    c, rt = stack
    rt.tool_directory = Directory()
    rt.tool_reviews = SimpleNamespace(tools=Templates())  # type: ignore[assignment]
    await start(c, ADMIN)
    data = (await give(c, ADMIN)).json()["data"]
    assert sorted(data["skills"]) == ["Salesforce clients", "Salesforce opportunities"], data
    live = rt.catalog.agent(AID)
    assert live is not None
    assert sorted(s.name for s in live.skills) == ["Salesforce clients", "Salesforce opportunities"]
    # A skill's write tool comes with it, gated on every call; one naming a tool the team has not added is not pinned.
    assert "salesforce_update_record" in live.tools and "salesforce_save_records" not in live.tools
    again = (await give(c, ADMIN)).json()["data"]
    assert again["state"] == "already" and again["skills"] == [], again


class ChangingTemplates:
    """One skill whose text the plugin changes in a later release, at the same template version."""

    def __init__(self) -> None:
        self.instructions = "Read the client with six queries."

    async def get(self, path: str, **_: Any) -> list[dict[str, Any]]:
        t = skill("salesforce-clients", "Salesforce clients", ["salesforce_query"])
        return [digested({**t, "body": {**t["body"], "instructions": self.instructions}})]


async def test_a_plugin_release_that_changes_a_skill_reaches_the_assistant_on_the_next_turn_on(stack: Stack) -> None:  # noqa: F811
    # Salesforce 0.3.1 read a client in one query, but the assistant kept the six-query text it copied at first turn-on.
    c, rt = stack
    rt.tool_directory = Directory()
    templates = ChangingTemplates()
    rt.tool_reviews = SimpleNamespace(tools=templates)  # type: ignore[assignment]
    await start(c, ADMIN)
    await give(c, ADMIN)
    templates.instructions = "Read the client in one query with its related records."
    data = (await give(c, ADMIN)).json()["data"]
    assert data["skills"] == ["Salesforce clients"], data
    live = rt.catalog.agent(AID)
    assert live is not None
    [pinned] = live.skills
    assert pinned.version == 2 and "one query" in pinned.instructions, pinned
    assert (await give(c, ADMIN)).json()["data"]["state"] == "already"


async def test_a_turn_on_that_waited_pins_the_skills_new_text_the_next_time(
    stack: Stack,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Someone saves a draft of the assistant after the skill took its app's new text, and discards it later."""
    from ops_agents.api.routers import team_assistant  # noqa: PLC0415 - the step interleaved is beside it
    from ops_agents.api.skills import skills  # noqa: PLC0415

    c, rt = stack
    rt.tool_directory = Directory()
    templates = ChangingTemplates()
    rt.tool_reviews = SimpleNamespace(tools=templates)  # type: ignore[assignment]
    await start(c, ADMIN)
    await give(c, ADMIN)
    templates.instructions = "Read the client in one query with its related records."
    change = team_assistant.save_platform_change

    async def a_draft_comes_first(*a: Any, **named: Any) -> bool:
        row = await registry(rt).row(AID)
        spec = (await registry(rt).version(AID, row.version)).spec
        await registry(rt).save(AID, {**spec, "role": "Our desk helper"}, by="jane@harborpine.example")
        return await change(*a, **named)

    with monkeypatch.context() as meanwhile:
        meanwhile.setattr(team_assistant, "save_platform_change", a_draft_comes_first)
        assert (await give(c, ADMIN)).json()["data"]["state"] == "waiting"
    with tenant_scope(TENANT):
        await registry(rt).discard_draft(AID, by="jane@harborpine.example")
    given = (await give(c, ADMIN)).json()["data"]
    assert (given["state"], given["skills"]) == ("given", ["Salesforce clients"])
    live = rt.catalog.agent(AID)
    assert live is not None and [s.version for s in live.skills] == [2]
    # The team's own later version, deprecated since, takes no attaches: the turn-on keeps the pin it has.
    with tenant_scope(TENANT):
        [sid] = [r.id for r in await skills(rt).rows() if r.published_version is not None]
        newest = (await skills(rt).versions(sid))[0]
        own = {**newest.content, "description": "Our own words"}
        n = await skills(rt).save_draft(sid, own, by="jane@harborpine.example", note="Ours")
        await skills(rt).publish(sid, n, by="jane@harborpine.example", review_id="rev_ours")
        await skills(rt).deprecate(sid, "Replaced", by="jane@harborpine.example")
    again = await give(c, ADMIN)
    assert again.status_code == 200 and again.json()["data"]["state"] == "already", again.text
    live = rt.catalog.agent(AID)
    assert live is not None and [s.version for s in live.skills] == [2]


async def test_a_skill_draft_saved_while_the_plugin_update_is_built_is_never_written_over(
    stack: Stack,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The update names the version it read, so a draft another builder saves before it saves is kept and the turn-on
    answers 409 stale_base."""
    from ops_agents.api.routers import team_assistant  # noqa: PLC0415 - the step interleaved is private
    from ops_agents.api.routers import templates as template_routes  # noqa: PLC0415
    from ops_agents.api.skills import skills  # noqa: PLC0415

    c, rt = stack
    rt.tool_directory = Directory()
    templates = ChangingTemplates()
    rt.tool_reviews = SimpleNamespace(tools=templates)  # type: ignore[assignment]
    await start(c, ADMIN)
    await give(c, ADMIN)
    templates.instructions = "Read the client in one query with its related records."
    build = template_routes._skill_content  # pyright: ignore[reportPrivateUsage]

    async def build_then_lose_the_race(runtime: Any, team: str, t: Any, name: str, kbs: list[str]) -> Any:
        content = await build(runtime, team, t, name, kbs)
        [row] = [r for r in await skills(runtime).rows() if r.published_version is not None]
        newest = (await skills(runtime).versions(row.id))[0].content
        await skills(runtime).save_draft(
            row.id, {**newest, "instructions": "Edited by someone else."}, by="other@x", note="meanwhile"
        )
        return content

    monkeypatch.setattr(team_assistant, "_skill_content", build_then_lose_the_race)
    refused = await give(c, ADMIN)
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "stale_base", refused.text
