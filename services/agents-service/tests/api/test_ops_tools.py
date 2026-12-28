"""The Ops tools, by failure mode: a tool reads a record of a team the person is not in; the model passes a
person, email or team to widen a read; the agent is offered a workflow the person may not start; an unattended turn
uses the tools as nobody; an agent other than the team's default is offered them. The tools and the cards follow the
view cell of the record's page, and an embedded page offers the helper agents its agent was given."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import pytest
from pydantic import JsonValue

from ops_agents.api import ops_tools
from ops_agents.api.agent_registry import registry
from ops_agents.api.auth import Principal
from ops_agents.api.chat_threads import MessageDraft
from ops_agents.api.child_runs import acting_for
from ops_agents.api.ops_tools import (
    REQUEST_APP,
    TOOLS,
    OpsReads,
    declared_args,
    ensure_ops_assistant,
    ops_assistant_id,
)
from ops_agents.store.cases import CaseStore
from ops_agents.store.engine import EngineTransactions
from ops_agents.store.tenancy import tenant_scope
from ops_contracts.chat import ToolCall
from ops_engine.store import RunStore
from ops_service_kit.narrow import json_list, json_object
from ops_store.isolation import scope
from tests.api.test_action_roles import ADMIN, VIEWER
from tests.api.test_case_routes import started_run
from tests.api.test_team_default_agent import (  # noqa: F401
    URL,  # pyright: ignore[reportUnusedImport]
    Stack,  # pyright: ignore[reportUnusedImport]
    say,  # pyright: ignore[reportUnusedImport]
    stack,  # pyright: ignore[reportUnusedImport]
    start,  # pyright: ignore[reportUnusedImport]
    viewer,  # pyright: ignore[reportUnusedImport]
)
from tests.engine.test_lifecycle_rights import BUILDER, CHAT_USER, TENANT
from tests.saves import save_agent

AID = ops_assistant_id(TENANT, "team_ops")

CARD_DISPUTE = json.loads(
    (Path(__file__).parents[4] / "scripts/sample-team/workflows/card_dispute_intake.json").read_text()
)


def builder() -> Principal:
    return Principal(
        name="jane",
        email="jane@harborpine.example",
        team_id="team_ops",
        tenant_id=TENANT,
        team_ids=("team_ops",),
        role="builder",
        roles={"team_ops": "builder"},
    )


def chats_only() -> Principal:
    return Principal(
        name="cora",
        email="cora@harborpine.example",
        team_id="team_ops",
        tenant_id=TENANT,
        team_ids=("team_ops",),
        role="chat_user",
        roles={"team_ops": "chat_user"},
    )


async def opened(stack_: Stack, team: str, subject: str) -> str:
    _, rt = stack_
    with scope(TENANT, team):
        case = await CaseStore(rt.db).open(
            team_id=team, subject=subject, priority="normal", by="seed@harborpine.example"
        )
    return str(case.case.id)


def ids(outcome: Any) -> list[str]:
    return [c["id"] for c in outcome.output["cards"]]


async def test_a_tool_reads_only_the_persons_own_team_and_ignores_a_team_or_email_from_the_model(stack: Stack) -> None:  # noqa: F811 - the shared fixture
    _, rt = stack
    ours = await opened(stack, "team_ops", "Duplicate card charge (ops)")
    theirs = await opened(stack, "team_fraud", "Duplicate card charge (fraud)")
    ops = OpsReads(rt)
    with scope(TENANT, "team_ops"), acting_for(viewer()):
        found = await ops.run("find_cases", {"search": "Duplicate card charge"})
        assert found.ok and ids(found) == [ours], found.output
        other = await ops.run("get_case", {"caseId": theirs})
        assert not other.ok and theirs in other.output["error"], "another team's case is not found"
        widened = await ops.run(
            "find_cases", {"search": "Duplicate card charge", "teamId": "team_fraud", "team": "team_fraud"}
        )
        assert ids(widened) == [ours], "a team the model names changes nothing"
        named = await ops.run("my_human_tasks", {"which": "mine", "email": "maya@harborpine.example", "person": "maya"})
        plain = await ops.run("my_human_tasks", {"which": "mine"})
        assert named.output == plain.output, "an email or person the model names changes nothing"
    assert declared_args("my_human_tasks", {"which": "mine", "email": "x@y", "teamId": "t"}) == {"which": "mine"}


async def test_the_agent_is_not_offered_a_workflow_the_person_may_not_start(
    stack: Stack,  # noqa: F811 - the shared fixture
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, rt = stack
    row = {"workflow_id": CARD_DISPUTE["id"], "team_id": "team_ops", "definition": CARD_DISPUTE}

    async def workflows(_rt: Any) -> list[dict[str, Any]]:
        return [row]

    monkeypatch.setattr(ops_tools, "engine_workflows", workflows)
    ops = OpsReads(rt)
    with scope(TENANT, "team_ops"):
        with acting_for(builder()):
            may = await ops.run("list_startable_workflows", {})
            form = await ops.run("start_workflow_form", {"workflowId": CARD_DISPUTE["id"]})
        with acting_for(viewer()):
            may_not = await ops.run("list_startable_workflows", {})
            refused = await ops.run("start_workflow_form", {"workflowId": CARD_DISPUTE["id"]})
    assert CARD_DISPUTE["id"] in may.output["summary"], may.output
    assert form.ok and form.output["cards"] == [{"type": "start", "id": CARD_DISPUTE["id"]}], form.output
    assert CARD_DISPUTE["id"] not in may_not.output["summary"], "a viewer may not run workflows, so none is offered"
    assert not refused.ok, refused.output


async def test_only_the_team_default_is_offered_the_tools_and_never_without_a_person(stack: Stack) -> None:  # noqa: F811 - the shared fixture
    c, rt = stack
    assert (await c.put(URL, json={"agentId": "ag_branch"}, headers=ADMIN)).status_code == 200
    thread = (await start(c, VIEWER))["id"]
    ops = OpsReads(rt)
    with scope(TENANT, "team_ops"):
        with acting_for(viewer()):
            assert {g.name for g in await ops.offers_in("ag_branch", thread)} == set(TOOLS) - {REQUEST_APP}, (
                "the default gets them all"
            )
            assert all(g.access == "read" for g in await ops.offers_in("ag_branch", thread)), (
                "every Ops tool only reads"
            )
            assert await ops.offers_in("ag_dispute", thread) == [], "an agent that is not the default gets none"
        assert await ops.offers_in("ag_branch", thread) == [], "an unattended turn is offered none"
        nobody = await ops.run("find_cases", {"search": "x"})
        assert not nobody.ok, "and calling one as nobody is refused"


async def test_a_card_is_filled_from_its_record_as_the_reader_and_says_so_when_out_of_reach(stack: Stack) -> None:  # noqa: F811 - the shared fixture
    c, _ = stack
    ours = await opened(stack, "team_ops", "Charged twice at Northwind Travel")
    theirs = await opened(stack, "team_fraud", "Card skimmed at a fuel pump")
    assert (await c.put(URL, json={"agentId": "ag_branch"}, headers=ADMIN)).status_code == 200
    thread = (await start(c, VIEWER))["id"]
    for case in (ours, theirs):
        events = await say(c, thread, f'call get_case {{"caseId": "{case}"}}', VIEWER)
        assert any(e.get("type") == "tool_end" for e in events), events
    messages = cast(
        list[dict[str, Any]], (await c.get(f"/v1/chat/threads/{thread}", headers=VIEWER)).json()["data"]["messages"]
    )
    calls = [cast(dict[str, Any], t) for m in messages for t in cast(list[Any], m.get("toolCalls") or [])]
    got = {str(t["input"]["caseId"]): t for t in calls if t["name"] == "get_case"}
    filled = cast(list[dict[str, Any]], got[ours]["output"]["cards"])
    assert filled[0]["type"] == "case" and filled[0]["view"]["subject"] == "Charged twice at Northwind Travel", filled
    theirs_out = cast(dict[str, Any], got[theirs]["output"])
    theirs_cards = cast(list[dict[str, Any]], theirs_out.get("cards") or [])
    assert not theirs_cards or theirs_cards[0].get("missing"), "another team's case is never drawn"


async def test_a_team_with_no_default_gets_one_ops_assistant_and_the_tools_follow_the_default(
    stack: Stack,  # noqa: F811 - the shared fixture
) -> None:
    c, rt = stack
    with scope(TENANT, "team_ops"):
        first_made = await ensure_ops_assistant(rt, "team_ops")
        # A second first chat in another process: its catalogue has not served the assistant yet, so it inserts again,
        # meets the first's row and serves it instead of failing.
        rt.catalog.drop_agent(AID)
        second_made = await ensure_ops_assistant(rt, "team_ops")
        rows = [r for r in await registry(rt).rows() if r.id == AID]
    assert first_made.id == second_made.id == AID, "two first chats make one assistant"
    assert len(rows) == 1 and rows[0].team_id == "team_ops", rows
    first = (await start(c, VIEWER))["id"]
    ops = OpsReads(rt)
    with scope(TENANT, "team_ops"), acting_for(viewer()):
        assert {g.name for g in await ops.offers_in(AID, first)} == set(TOOLS) - {REQUEST_APP}, "the default gets them"
    assert (await c.put(URL, json={"agentId": "ag_branch"}, headers=ADMIN)).status_code == 200
    with scope(TENANT, "team_ops"), acting_for(viewer()):
        assert await ops.offers_in(AID, first) == [], "a team admin's default takes the tools over"
        assert {g.name for g in await ops.offers_in("ag_branch", first)} == set(TOOLS) - {REQUEST_APP}


async def test_a_call_missing_a_required_argument_is_refused_not_a_failed_turn(stack: Stack) -> None:  # noqa: F811 - the shared fixture
    _, rt = stack
    with scope(TENANT, "team_ops"), acting_for(viewer()):
        refused = await OpsReads(rt).run("get_run", {})
    assert not refused.ok and "runId" in refused.output["error"], refused.output


async def test_three_or_more_cases_draw_as_one_table_and_fewer_as_cards(stack: Stack) -> None:  # noqa: F811 - the shared fixture
    # A list of applications came back as a stack of cards, so "which are waiting" never read as a table; drawn both
    # ways it would show each case twice.
    _, rt = stack
    for name in ("Brightside Bakery", "Coastal Freight", "Nguyen Pharmacy"):
        await opened(stack, "team_ops", f"Loan application: {name}")
    ops = OpsReads(rt)
    with scope(TENANT, "team_ops"), acting_for(viewer()):
        many = await ops.run("find_cases", {"search": "Loan application"})
        few = await ops.run("find_cases", {"search": "Coastal Freight"})
    part = json_object((many.view or {})["part"])
    rows = json_list(part["data"])
    assert part["shape"] == "rows" and many.output["cards"] == [], many
    assert len(rows) == 3
    assert {"subject", "customer", "status", "due", "id"} == set(json_object(rows[0]))
    assert few.view is None and len(few.output["cards"]) == 1, few


async def test_a_case_found_and_then_read_is_drawn_once_in_the_reply(stack: Stack) -> None:  # noqa: F811 - the shared fixture
    # A prep turn drew one case three times: find_cases, then get_case on it twice.
    _, rt = stack
    case = await opened(stack, "team_ops", "Client meeting 2:00 pm: Okafor Family Trust annual review")
    ref: JsonValue = {"type": "case", "id": case}
    calls = [
        ToolCall(
            id=f"c{i}",
            name=name,
            server="ops",
            input={},
            output={"cards": [ref], "summary": ""},
            status="success",
            duration_ms=1,
        )
        for i, name in enumerate(("find_cases", "get_case", "get_case"))
    ]
    message = MessageDraft(id="m1", role="assistant", content="", at="2026-11-07T00:00:00Z", tool_calls=calls)
    with scope(TENANT, "team_ops"):
        await ops_tools.fill_cards(rt, viewer(), [message])
    drawn = [
        json_object(c)["id"] for call in message.tool_calls or [] for c in json_list(json_object(call.output)["cards"])
    ]
    assert drawn == [case], drawn


async def test_a_case_read_brings_its_customer_due_date_and_notes(stack: Stack) -> None:  # noqa: F811 - the shared fixture
    # "Prep me for my 2 pm meeting" named no client or prep points: the model saw the subject and status only.
    _, rt = stack
    with scope(TENANT, "team_ops"):
        store = CaseStore(rt.db)
        made = await store.open(
            team_id="team_ops",
            subject="Client meeting 2:00 pm: annual review",
            priority="high",
            by="seed@harborpine.example",
            customer_name="Okafor Family Trust",
        )
        cid = str(made.case.id)
        await store.add_event(
            cid, "note", ref=None, detail={"text": "Risk profile last refreshed 14 months ago."}, by="x"
        )
    ops = OpsReads(rt)
    with scope(TENANT, "team_ops"), acting_for(viewer()):
        read = await ops.run("get_case", {"caseId": cid})
        found = await ops.run("find_cases", {"search": "annual review"})
    for summary in (read.output["summary"], found.output["summary"]):
        assert "Okafor Family Trust" in summary and "Risk profile last refreshed 14 months ago." in summary, summary


async def test_a_start_card_is_drawn_only_where_the_person_may_run_the_workflows_owning_team(stack: Stack) -> None:  # noqa: F811 - the shared fixture
    # A builder in one team and a viewer in another: a workflow the second team owns is never drawn as a start card,
    # acting in either team, while the first team's is.
    from ops_agents.api.routers.engine import definitions  # noqa: PLC0415 - the routers import this module's neighbours

    _, rt = stack
    for workflow, team in (("wf_ops_start", "team_ops"), ("wf_fraud_start", "team_fraud")):
        with scope(TENANT, team):
            await definitions(rt).publish(
                workflow,
                name=workflow,
                definition=CARD_DISPUTE,
                digest=workflow,
                now="2026-11-18T00:00:00Z",
                by="seed@harborpine.example",
                team=team,
            )

    def jane_in(team: str) -> Principal:
        return Principal(
            name="jane",
            email="jane@harborpine.example",
            team_id=team,
            tenant_id=TENANT,
            team_ids=("team_ops", "team_fraud"),
            role="builder",
            roles={"team_ops": "builder", "team_fraud": "viewer"},
        )

    async def drawn(team: str, workflow: str) -> dict[str, Any]:
        call = ToolCall(
            id="c1",
            name="start_workflow_form",
            server="ops",
            input={},
            output={"cards": [{"type": "start", "id": workflow}], "summary": ""},
            status="success",
            duration_ms=1,
        )
        message = MessageDraft(id="m1", role="assistant", content="", at="2026-11-18T00:00:00Z", tool_calls=[call])
        with scope(TENANT, team):
            await ops_tools.fill_cards(rt, jane_in(team), [message])
        # fill_cards puts a filled copy of each call on the message; the call built here is left as sent.
        (filled,) = message.tool_calls or []
        return cast(dict[str, Any], cast(dict[str, Any], filled.output)["cards"][0])

    assert "view" in await drawn("team_ops", "wf_ops_start"), "a builder of the owning team gets the form"
    assert (await drawn("team_ops", "wf_fraud_start")).get("missing"), "another team's workflow is never drawn"
    assert (await drawn("team_fraud", "wf_fraud_start")).get("missing"), "a viewer of the owning team may not run it"


async def test_a_viewer_asking_the_agent_about_a_task_reads_its_personal_data_masked(stack: Stack) -> None:  # noqa: F811 - the shared fixture
    # The chat tools named a waiting task by its title, the customer's SSN in it, to a Viewer who may not decide it,
    # while the task's own page masked it.
    c, rt = stack
    run = await started_run(c, BUILDER, "pii_task")
    waiting = {"node": "review", "iteration": 1, "interruptId": "i1",
               "payload": {"kind": "review", "node": "review", "iteration": 1,
                           "title": "Check SSN 123-45-6789 on file"}}  # fmt: skip
    with tenant_scope(TENANT):
        await RunStore(EngineTransactions(rt.db)).update(run, status="waiting", waiting=waiting)
    ops = OpsReads(rt)
    with scope(TENANT, "team_ops"), acting_for(viewer()):
        listed = await ops.run("my_human_tasks", {"which": "team"})
        one = await ops.run("get_human_task", {"taskId": run})
    assert listed.ok and one.ok, (listed.output, one.output)
    for shown in (listed.output["summary"], one.output["summary"]):
        assert "123-45-6789" not in shown and "[SSN]" in shown, shown
    with scope(TENANT, "team_ops"), acting_for(builder()):
        real = await ops.run("get_human_task", {"taskId": run})
    assert "123-45-6789" in real.output["summary"], "whoever may decide it reads what they approve"


async def test_the_tools_and_the_cards_follow_the_view_cell_of_the_records_page(
    stack: Stack,  # noqa: F811 - the shared fixture
) -> None:
    c, rt = stack
    case = await opened(stack, "team_ops", "Charged twice at Northwind Travel")
    run = await started_run(c, BUILDER, "chat_only")
    waiting = {"node": "review", "iteration": 1, "interruptId": "i1",
               "payload": {"node": "review", "iteration": 1, "title": "Refund for Northwind Travel"}}  # fmt: skip
    with tenant_scope(TENANT):
        await RunStore(EngineTransactions(rt.db)).update(run, status="waiting", waiting=waiting)
    assert (await c.put(URL, json={"agentId": "ag_branch"}, headers=ADMIN)).status_code == 200
    asks = {
        "find_cases": {"search": "Northwind"},
        "get_case": {"caseId": case},
        "my_human_tasks": {"which": "team"},
        "get_human_task": {"taskId": run},
        "get_run": {"runId": run},
    }
    read: dict[str, set[str]] = {}
    for who, headers in (("viewer", VIEWER), ("chats only", CHAT_USER)):
        thread = (await start(c, headers))["id"]
        for tool, args in asks.items():
            await say(c, thread, f"call {tool} {json.dumps(args)}", headers)
        page = (await c.get(f"/v1/chat/threads/{thread}", headers=headers)).json()["data"]
        messages = cast(list[dict[str, Any]], page["messages"])
        calls = [cast(dict[str, Any], t) for m in messages for t in cast(list[Any], m.get("toolCalls") or [])]
        read[who] = {str(t["name"]) for t in calls if json_object(t["output"]).get("cards")}
    assert read == {"viewer": set(asks), "chats only": set()}, read

    # A reply kept from before a role changed holds the references; each card is read with the reader's rights now.
    refs: list[JsonValue] = [{"type": "case", "id": case}, {"type": "task", "id": run}, {"type": "run", "id": run}]
    for reader, drawn in ((viewer(), True), (chats_only(), False)):
        call = ToolCall(
            id="c1", name="find_cases", server="ops", input={}, output={"cards": refs}, status="success", duration_ms=1
        )
        message = MessageDraft(id="m1", role="assistant", content="", at="2026-11-18T00:00:00Z", tool_calls=[call])
        with scope(TENANT, "team_ops"):
            await ops_tools.fill_cards(rt, reader, [message])
        (filled,) = message.tool_calls or []
        cards = [json_object(k) for k in json_list(json_object(filled.output)["cards"])]
        assert [("view" in k) for k in cards] == [drawn] * 3, (reader.name, cards)


async def test_a_look_up_that_was_not_offered_is_refused_when_it_is_called(stack: Stack) -> None:  # noqa: F811 - the shared fixture
    c, rt = stack
    case = await opened(stack, "team_ops", "Charged twice at Northwind Travel")
    assert (await c.put(URL, json={"agentId": "ag_branch"}, headers=ADMIN)).status_code == 200
    thread = (await start(c, CHAT_USER))["id"]
    ops = OpsReads(rt)
    with scope(TENANT, "team_ops"), acting_for(chats_only()):
        offered = {g.name for g in await ops.offers_in("ag_branch", thread)}
        called = await ops.run("get_case", {"caseId": case})
    assert not offered & set(ops_tools.PAGE_OF), offered
    assert not called.ok and "cards" not in called.output, called.output


class AppsOff:
    """tools-service's answer for a team that has an installed app off."""

    async def cards(self, person: str | None, team: str | None) -> list[dict[str, Any]]:
        return [{"id": "plugin:opsai.github", "name": "GitHub", "appState": "off", "appGroup": "needs_admin"}]


async def visitor(c: Any, agent: str) -> Any:
    """A chat of an embedded page's visitor with `agent`, as the function that sends a message and reads the calls the
    reply made: each one's name, and its output."""
    origin = "https://intranet.bank.example"
    made = await c.post(
        "/v1/widget-deployments", json={"name": "Help", "agentId": agent, "origins": [origin]}, headers=BUILDER
    )
    assert made.status_code == 201, made.text
    base = f"/v1/widget/{made.json()['data']['id']}"
    opened_ = await c.post(f"{base}/session", headers={**VIEWER, "Origin": origin})
    assert opened_.status_code == 201, opened_.text
    page = {"X-Widget-Session": opened_.json()["data"]["session"], "Origin": origin}

    async def ask(text: str) -> list[tuple[str, str]]:
        thread = (await c.post(f"{base}/threads", headers=page)).json()["data"]["id"]
        sent = await c.post(f"{base}/threads/{thread}/messages", json={"content": text}, headers=page)
        assert sent.status_code == 200, sent.text
        data = (await c.get(f"{base}/threads/{thread}", headers=page)).json()["data"]
        messages = cast(list[dict[str, Any]], data["messages"])
        calls = [cast(dict[str, Any], t) for m in messages for t in cast(list[Any], m.get("toolCalls") or [])]
        return [(str(t["name"]), json.dumps(t["output"])) for t in calls]

    return ask


async def test_the_look_ups_are_for_members_of_the_team(stack: Stack) -> None:  # noqa: F811 - the shared fixture
    c, rt = stack
    assert (await c.put(URL, json={"agentId": "ag_branch"}, headers=ADMIN)).status_code == 200
    rt.app_states = cast(Any, AppsOff())
    asked = 'call request_app {"app": "GitHub"}'
    member = (await start(c, VIEWER))["id"]
    events = await say(c, member, asked, VIEWER)
    assert "APP_OFF_FOR_TEAM" in json.dumps(events), "a member is shown the card that asks a team admin"
    ask = await visitor(c, "ag_branch")
    answered = await ask(asked)
    assert "APP_OFF_FOR_TEAM" not in json.dumps(answered), answered


async def test_an_embedded_page_offers_the_helpers_its_agent_was_given(
    stack: Stack,  # noqa: F811 - the shared fixture
) -> None:
    c, rt = stack
    assert (await c.put(URL, json={"agentId": "ag_branch"}, headers=ADMIN)).status_code == 200
    held = rt.catalog.agent("ag_branch")
    assert held is not None
    tools = {"toolIds": [*held.tools, "agent:ag_dispute"]}
    saved = await save_agent(c, "ag_branch", tools, headers=BUILDER)
    assert saved.status_code == 200, saved.text
    version = {"version": saved.json()["data"]["version"], "note": "one helper"}
    live = await c.post("/v1/agents/ag_branch/publish-requests", json=version, headers=BUILDER)
    assert live.status_code in (200, 201), live.text
    ask = await visitor(c, "ag_branch")
    answers = {a: await ask(f'call agent__{a} {{"question": "Can I dispute it?"}}') for a in ("ag_dispute", "ag_fraud")}
    assert '"answered"' in json.dumps(answers["ag_dispute"]).replace('\\"', '"'), answers["ag_dispute"]
    assert '"answered"' not in json.dumps(answers["ag_fraud"]).replace('\\"', '"'), answers["ag_fraud"]
