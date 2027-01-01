"""Steps worded once, by the API, by failure mode: an Activity row titled with a tool's name; Activity and the
run page wording the same step differently; Activity reading the directory or the steps once per row; a tool the
catalogue does not know shown by its name."""

from __future__ import annotations

import json
import re
from typing import Any, cast
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event

from ops_agents.activities.catalog import load_catalog
from ops_agents.api.actors import actors
from ops_agents.api.auth import step_up_signer
from ops_agents.api.chat_threads import AssistantBuilder, MessageDraft
from ops_agents.api.review_text import describe_call
from ops_agents.store.activity import Activity
from ops_agents.store.cases import CaseStore
from ops_agents.store.engine import EngineTransactions
from ops_agents.store.events import EventLog
from ops_agents.store.reviews import ReviewStore
from ops_agents.store.tenancy import tenant_scope, tenant_tx
from ops_contracts.chat import ApprovalWidget, WidgetEvent
from ops_engine.journal import StepRow
from ops_engine.store import DefinitionStore, RunStore, SqlJournal
from ops_engine.store.tables import engine_definitions
from ops_policy import mint_step_up
from ops_service_kit.http import Json
from ops_store.team_scope import acting_as
from tests.api.test_activity import activity
from tests.api.test_case_page import REVIEWER, _waiting_with, data, typed_case  # pyright: ignore[reportPrivateUsage]
from tests.api.test_case_routes import started_run
from tests.api.test_memory import chat
from tests.api.test_reply_pins import FIXTURES, compare, scrubbed
from tests.api.test_team_default_agent import Stack, stack  # noqa: F401  # pyright: ignore[reportUnusedImport]
from tests.api.test_write_approval_policy import (  # noqa: F401
    dev_platform,  # pyright: ignore[reportUnusedImport]
    drafted,  # pyright: ignore[reportUnusedImport]
    person,  # pyright: ignore[reportUnusedImport]
)
from tests.conftest import SEED
from tests.engine.review_flows import flow
from tests.engine.test_lifecycle_rights import BUILDER, TENANT
from tests.store.test_cases import store  # noqa: F401  # pyright: ignore[reportUnusedImport]


async def _tool_steps(s: Stack, run: str, calls: list[tuple[str, str, dict[str, Any]]]) -> None:
    """Journal finished tool steps on `run`: (node, operation, input) each."""
    _, rt = s
    journal = SqlJournal(EngineTransactions(rt.db))
    with tenant_scope(TENANT):
        for node, operation, given in calls:
            given_input = {"operation": operation, "input": given}
            key = f"{run}:{node}:1:1"
            row = StepRow(run, node, 1, 1, "running", "read", key, input=given_input, node_type="ops.action.tool")
            await journal.begin(row)


class _Directory:
    """The team's tool directory, counting its reads. It keeps the team's operations, so the run's workflow, whose
    step calls get_customer, still publishes."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner
        self.reads = 0

    async def operations(self) -> list[Any]:
        self.reads += 1
        return list(await self.inner.operations())


async def test_activity_never_titles_a_call_with_its_tool_name(stack: Stack) -> None:  # noqa: F811
    c, rt = stack
    run = await started_run(c, BUILDER, "wording_check")
    await _tool_steps(stack, run, [("lookup", "get_customer", {"customer_id": "CUS-1002"})])
    thread = await chat(c, BUILDER)
    await EventLog(rt.db).append(
        thread_id=thread, team_id="team_ops", run_id=None, type_="tool_end", node="agent",
        data={"tool": "list_accounts", "status": "ok", "input": {"customerId": "CUS-1002"}},
    )  # fmt: skip
    titles = [r["title"] for r in (await activity(c, BUILDER, kind="tool_call"))["data"]]
    assert titles and not any(t in ("get_customer", "list_accounts", "lookup") or "_" in t for t in titles), titles


async def test_activity_and_the_run_page_say_a_step_alike(stack: Stack) -> None:  # noqa: F811
    c, _ = stack
    run = await started_run(c, BUILDER, "wording_alike")
    await _tool_steps(stack, run, [("lookup", "get_customer", {"customer_id": "CUS-1002"})])
    [row] = [r for r in (await activity(c, BUILDER, kind="tool_call"))["data"] if r["ref"]["id"] == run]
    detail = (await c.get(f"/v1/runs/{run}", headers=BUILDER)).json()["data"]
    told = [x["text"] for x in detail["story"]["lines"]]
    assert row["title"] in told, (row["title"], told)


async def test_activity_describes_a_page_of_calls_in_fixed_reads(
    stack: Stack,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    c, rt = stack
    directory = _Directory(rt.directory())
    monkeypatch.setattr(rt, "directory", lambda: directory)
    statements: list[str] = []

    def count(_c: Any, _cur: Any, statement: str, *_: Any) -> None:
        statements.append(statement)

    async def read_with(n: int) -> int:
        run = await started_run(c, BUILDER, f"wording_reads_{n}")
        await _tool_steps(stack, run, [(f"step{i}", "get_customer", {"customer_id": f"CUS-{i}"}) for i in range(n)])
        statements.clear()
        directory.reads = 0
        event.listen(rt.db.sync_engine, "before_cursor_execute", count)
        try:
            await activity(c, BUILDER, kind="tool_call", pageSize=50)
        finally:
            event.remove(rt.db.sync_engine, "before_cursor_execute", count)
        assert directory.reads == 1, directory.reads
        return len(statements)

    assert await read_with(2) == await read_with(20)


async def test_an_unknown_tool_reads_as_words_everywhere(stack: Stack) -> None:  # noqa: F811
    c, _ = stack
    run = await started_run(c, BUILDER, "wording_unknown")
    await _tool_steps(stack, run, [("lookup", "frobnicate_widget", {})])
    [row] = [r for r in (await activity(c, BUILDER, kind="tool_call"))["data"] if r["ref"]["id"] == run]
    assert row["title"] == "Frobnicate widget", row


async def test_every_held_call_decides_who_must_approve(stack: Stack) -> None:  # noqa: F811
    """Who must approve is read from every call the step holds, one that no choice sends too. A task another program
    posted holds no call, and previews the one its values name."""
    strict = await _review(stack, {"call": WIRE, "options": [{"name": "less", "call": LESS}, {"name": "keep"}]})
    assert (strict["approvalsNeeded"], strict["policy"]["fourEyes"], strict["risk"]) == (2, True, "high"), strict
    assert strict["stepUp"] is True, strict
    values: Json = {"title": "Decide it", "call": HOLD}
    posted = await _review(stack, {"taskType": {"id": "write_approval"}, "params": values})
    held = await _review(stack, {"call": HOLD})
    previews = [r["data"]["fields"] for r in posted["task"]["regions"] if r["region"] == "write_preview"]
    assert previews == [held["actionFields"]], previews


async def test_a_review_shows_only_the_call_it_sends(stack: Stack) -> None:  # noqa: F811
    """A task type's values can name a call of their own: the step's, or those of the version now serving the workflow,
    which draws a review older than typed steps. A review that holds a call shows that one alone, and one that
    holds none shows none of the live version's."""
    c, rt = stack
    sent: Json = {"tool": "place_hold", "input": {"accountId": "CHQ-2219", "amount": 3250, "currency": "CAD"}}
    other: Json = {"tool": "place_hold", "input": {"accountId": "CHQ-7777", "amount": 9999, "currency": "CAD"}}
    values: Json = {"title": "Hold the funds", "call": other}
    typed: Json = {"taskType": {"id": "write_approval"}, "params": values}
    for name, payload, live in (
        ("typed", {"call": sent, **typed}, False),
        ("untyped", {"call": sent}, True),
        ("holds_none", {}, True),
    ):
        workflow = f"only_held_{name}"
        run = await _waiting_with(stack, await typed_case(stack), workflow, {"title": "Hold the funds", **payload})
        if live:
            definition = flow(typed).wire() | {"id": workflow}
            with tenant_scope(TENANT):
                definitions = DefinitionStore(EngineTransactions(rt.db))
                version, _ = await definitions.publish(
                    workflow, name="Hold", definition=definition, digest=workflow, now="n", by="a@x", team="team_ops"
                )
                await definitions.go_live(workflow, version)
        review = data(await c.get(f"/reviews/{run}", headers=BUILDER))
        assert review["task"]["type"]["id"] == "write_approval", (name, review["task"])
        told = json.dumps(review)
        assert "9999" not in told and "9,999" not in told and "CHQ-7777" not in told, (name, told)
        regions = {r["region"]: r["data"] for r in review["task"]["regions"]}
        assert regions.get("write_preview", {}).get("fields") == review.get("actionFields"), (name, regions)


HOLD: Json = {
    "tool": "place_hold",
    "input": {"accountId": "Alder account", "amount": 3250, "currency": "CAD", "until": "2027-01-17"},
}
LESS: Json = {"tool": "place_hold", "input": {"accountId": "Birch account", "amount": 500, "currency": "EUR"}}
NOTE: Json = {
    "tool": "add_customer_note",
    "input": {"customerId": "Birch customer", "text": "Birch note\nIn two lines"},
}
WIRE: Json = {
    "tool": "place_wire_hold",
    "input": {"wireId": "W-1", "action": "release", "hours": 1, "reason": "Checked"},
}
FIRST: Json = {
    "tool": "send_reply",
    "input": {
        "to": "alder@x.example",
        "subject": "Alder subject",
        "body": "Alder body\n\nIn two parts",
        "mailbox": "alder-desk@x.example",
    },
}
SECOND: Json = {
    "tool": "send_reply",
    "input": {
        "to": "birch@x.example",
        "subject": "Birch subject",
        "body": "Birch body\n\nIn two parts",
        "mailbox": "birch-desk@x.example",
    },
}
READ: Json = {
    "document": "letter.pdf",
    "read": {
        "fileId": "fil_letter",
        "schema": [{"key": "name", "label": "Debtor", "keyField": True}],
        "records": [{"values": {"name": "Marcus Bell"}}],
    },
}
# What a step asks about: its calls by the letter the table names them with, the rows a person reads for each, its
# summary, and the task type and values it has when it names one.
HOLD_ROWS = [["Account id", "Alder account"], ["Amount", "3,250.00 CAD"], ["Currency", "CAD"], ["Until", "2027-01-17"]]
LESS_ROWS = [["Account id", "Birch account"], ["Amount", "500.00 EUR"], ["Currency", "EUR"]]
NOTE_ROWS = [["Customer", "Birch customer"], ["Note", "Birch note\nIn two lines"]]
KINDS: dict[str, dict[str, Any]] = {
    "action": {
        "calls": {"a": HOLD, "b": LESS, "c": NOTE},
        "rows": {"a": HOLD_ROWS, "b": LESS_ROWS, "c": NOTE_ROWS},
        "typed": ("write_approval", {"title": "Decide it", "call": HOLD}),
    },
    "reply": {
        "calls": {"a": FIRST, "b": SECOND, "c": SECOND},
        "rows": {
            k: [
                ["To", f"{n.lower()}@x.example"],
                ["Subject", f"{n} subject"],
                ["Body", f"{n} body\n\nIn two parts"],
                ["Mailbox", f"{n.lower()}-desk@x.example"],
            ]
            for k, n in (("a", "Alder"), ("b", "Birch"), ("c", "Birch"))
        },
        "typed": (
            "acknowledgement",
            {
                "title": "Decide it",
                "received": {"from": "marcus@x.example", "subject": "A question", "body": "Why?"},
                "reply": "Alder body\n\nIn two parts",
            },
        ),
        "draft": {"cases": {"runs": [{"runId": "run_0123456789ab"}]}},
    },
    "read": {
        "calls": {"a": HOLD, "b": LESS, "c": NOTE},
        "rows": {"a": HOLD_ROWS, "b": LESS_ROWS, "c": NOTE_ROWS},
        "typed": (
            "document_check",
            {"title": "Decide it", "document": "fil_letter", "fields": cast(Json, READ["read"])["schema"]},
        ),
        "draft": READ,
    },
}
# Who sends: the step's own call, and each choice with the call it names. The third part is what each choice sends.
SENDERS: dict[str, tuple[str | None, list[tuple[str, str | None]], dict[str, str]]] = {
    "step": ("a", [], {"": "a"}),
    "step, choices listed": ("a", [("approve", None), ("reject", None)], {"approve": "a"}),
    "approve": (None, [("approve", "a"), ("keep", None), ("reject", None)], {"approve": "a"}),
    "one other choice": (None, [("approve", None), ("less", "b"), ("reject", None)], {"less": "b"}),
    "approve and reject": (None, [("approve", "a"), ("reject", "c")], {"approve": "a", "reject": "c"}),
    "two named choices": (None, [("short", "a"), ("long", "b")], {"short": "a", "long": "b"}),
    "step and a choice": ("a", [("less", "b"), ("approve", None), ("reject", None)], {"less": "b", "approve": "a"}),
    "reject only": (None, [("approve", None), ("reject", "c")], {"reject": "c"}),
    "step without reject": ("a", [("reject", "c"), ("approve", None)], {"reject": "c", "approve": "a"}),
    "step no choice sends": ("a", [("keep", None), ("reject", None)], {}),
    "none": (None, [("approve", None), ("reject", None)], {}),
}
# Words and figures only one call has, so a line that holds them says that call.
SAYS = {"a": r"[Aa]lder|\b3,?250\b|CAD", "b": r"[Bb]irch|\b[45][05]0\b|EUR", "c": r"[Bb]irch|note on"}
# What the console's tests read of a review (task-regions.test.ts).
SCREEN = (
    *("title", "status", "option", "options", "task", "read", "reply", "proposal", "consequence", "question"),
    *("actionFields", "actionLabel", "amount", "currency", "evidence", "reasoning"),
)


async def _review(s: Stack, step: Json, decision: Json | None = None) -> dict[str, Any]:
    """The review of a run that waits on `step`, decided through its route when `decision` is given."""
    c, rt = s
    run = await _waiting_with(s, await typed_case(s), f"choice_{uuid4().hex[:8]}", {"title": "Decide it", **step})
    if decision is not None:
        token = mint_step_up("maya@harborpine.example", step_up_signer(rt))
        body: Json = {"reason": "Checked with the customer", "stepUpToken": token, **decision}
        decided = await c.post(f"/reviews/{run}/decision", json=body, headers=REVIEWER)
        assert decided.status_code == 200, (step, decision, decided.text)
    return data(await c.get(f"/reviews/{run}", headers=BUILDER))


@pytest.mark.parametrize("kind", KINDS)
async def test_what_stands_under_a_choice_is_what_that_choice_sends(stack: Stack, kind: str) -> None:  # noqa: F811
    """For each kind of step, each way its choices send and each decision: a choice shows its own call whole, and a
    call stands without a choice's name only when it is the one Approve sends or the one that was sent. The
    console's tests read the same table with these answers (task-regions.test.ts)."""
    of = KINDS[kind]
    type_id, params = of["typed"]
    seen: dict[str, Any] = {}
    wrong: dict[str, list[str]] = {}
    for sender, (own, listed, sends) in SENDERS.items():
        calls: dict[str, Json] = {k: {**v, "step": f"{kind}_{k}"} for k, v in of["calls"].items()}
        step: Json = {"call": calls[own]} if own else {}
        if listed:
            amount: Json = {"inputs": [{"name": "amount", "type": "number"}]} if kind == "action" else {}
            step["options"] = [
                {"name": n, **({"call": calls[k], **(amount if k == "b" else {})} if k else {})} for n, k in listed
            ]
        if "draft" in of:
            step["draft"] = of["draft"]
        # A task type's values name a call or a reply only where the step has one.
        values = params if sends else {k: v for k, v in params.items() if k not in ("call", "reply")}
        for typed in (False, True):
            more: Json = {"taskType": {"id": type_id}, "params": values} if typed else {}
            for state in ["waiting", *([n for n, _ in listed] or ["approved", "rejected"])]:
                cell = f"{kind} | {'typed' if typed else 'untyped'} | {sender} | {state}"
                changed = state == "less" and kind == "action"
                decision: Json = {"decision": state, **({"inputs": {"amount": 450}} if changed else {})}
                if kind == "read" and state.startswith("approve"):
                    decision["inputs"] = {"confirmed": {"0": ["name"]}}
                given = json.loads(json.dumps({**step, **more}))
                review = scrubbed(await _review(stack, given, None if state == "waiting" else decision))
                rows = {k: [{"label": x, "value": v} for x, v in rs] for k, rs in of["rows"].items()}
                if changed:
                    rows["b"][1]["value"] = "450.00 EUR"
                # Taken, a choice shows what it sent; one that declines and sends nothing leaves what was proposed.
                shows = sends
                if state in sends:
                    shows = {state: sends[state]}
                elif state in ("keep", "approve", "approved") and listed:
                    shows = {}
                alone = (set(shows) | set(sends)) <= {"", "approve"} or state in sends
                plain = next(iter(shows.values()), None) if alone else None
                wrong[cell] = _faults(review, sends, rows, plain)
                covered = cast(dict[str, list[Any]], review.get("reply") or {"cases": []})["cases"]
                if kind == "reply" and shows and len(covered) != 1:
                    wrong[cell].append("the case the reply covers is not listed")
                screen = {k: review[k] for k in SCREEN if k in review}
                if "task" in screen:
                    screen["task"] = {k: v for k, v in screen["task"].items() if k in ("type", "regions")}
                seen[cell] = {
                    "sends": {n.capitalize(): rows[k] for n, k in sends.items()},
                    "shows": [n.capitalize() for n in shows],
                    "review": screen,
                }
    compare(seen, FIXTURES / f"choice-table-{kind}.json", line_per_key=True)
    assert not any(wrong.values()), {cell: w for cell, w in wrong.items() if w}


def _faults(review: dict[str, Any], sends: dict[str, str], rows: dict[str, Any], plain: str | None) -> list[str]:
    """Where the review says something else than its table cell: each choice's `rows`, and `plain`, the one call the
    review may say without a choice's name."""
    out: list[str] = []
    options: dict[str, Any] = {o["name"]: o for o in cast(list[Any], review["options"] or [])}
    for name, option in options.items():
        if option["fields"] != (rows[sends[name]] if name in sends else []):
            out.append(f"{name} shows {option['fields']}")
    if (review.get("actionFields") or []) != (rows[plain] if plain else []):
        out.append(f"the review shows {review.get('actionFields')}")
    task = cast(dict[str, list[Any]], review.get("task") or {"regions": [], "actions": []})
    skip = ("options", "resume", "task", "actionTool")
    told = json.dumps([{k: v for k, v in review.items() if k not in skip}, task["regions"]], ensure_ascii=False)
    for key in set(sends.values()) - {plain}:
        if found := re.findall(SAYS[key], told):
            out.append(f"{found} stands without a name")
    if len(sends) > 1 and any(re.search(SAYS[k], review["question"]) for k in sends.values()):
        out.append(f"the question names one call: {review['question']}")
    for name, option in options.items():
        if name != "approve" and "Approving" in (option["consequence"] or ""):
            out.append(f"{name} says {option['consequence']}")
    for action in task["actions"]:
        port, says = action["port"], action["consequence"]
        # A button's own words: "Do not send" on a Reject that sends, or "Send" on an Approve that sends nothing.
        opposite = port in options and (port in sends) != (port == "approve") and set(sends) - {"", "approve"}
        if opposite and action["label"] not in ("Approve", "Reject"):
            out.append(f"{port} is named {action['label']}")
        if port in sends and set(sends) - {"approve"} and says != options[port]["consequence"]:
            out.append(f"{port} says {says}")
        if (
            port not in sends
            and sends
            and "" not in sends
            and re.search("hold|note|reply is sent|change is made", says)
        ):
            out.append(f"{port} sends nothing and says {says}")
    return out


@pytest.mark.parametrize("type_id", [None, "write_approval", "document_check"])
async def test_an_approver_changes_only_what_the_choice_lets_them(stack: Stack, type_id: str | None) -> None:  # noqa: F811
    """A step decided by approve and reject lets the approver change the amount: the task's button offers that field and
    the changed amount is what is sent. A choice that sends its own call offers that call's fields alone, never the
    type's, which the decision refuses; and a reason it needs is asked once, as the decision's reason."""
    c, rt = stack
    amount: Json = {"name": "amount", "type": "number", "required": False, "maximum": 5000}
    noted: Json = {"tool": "add_customer_note", "input": {"customerId": "CUS-1001", "reason": None}, "step": "note"}
    step: Json = {
        "title": "Hold the funds",
        "options": [
            {"name": "approve", "call": {**HOLD, "step": "hold"}, "inputs": [amount]},
            {"name": "reject", "call": noted, "inputs": [{"name": "reason", "type": "string", "required": True}]},
        ],
    }
    if type_id:
        step |= {"taskType": {"id": type_id}, "params": {"title": "Hold the funds"}}
    run = await _waiting_with(stack, await typed_case(stack), f"change_{type_id}", step)
    task = data(await c.get(f"/reviews/{run}", headers=BUILDER))["task"]
    offered = {a["port"]: (a["inputs"], a["reason"]) for a in task["actions"]}
    assert offered["approve"][0] == [amount] and offered["reject"] == ([], "required"), offered
    token = mint_step_up("maya@harborpine.example", step_up_signer(rt))
    body: Json = {"decision": "approve", "stepUpToken": token}
    for given in ({"until": "2027-02-01"}, {"amount": 9000}):
        refused = await c.post(f"/reviews/{run}/decision", json={**body, "inputs": given}, headers=REVIEWER)
        assert refused.status_code == 400, refused.text
    answer = await c.post(f"/reviews/{run}/decision", json={**body, "inputs": {"amount": 450}}, headers=REVIEWER)
    assert answer.status_code == 200, answer.text
    with tenant_scope(TENANT):
        rows = [w["payload"] for w in await RunStore(EngineTransactions(rt.db)).work(run) if w["kind"] == "resume"]
    sent = cast(Json, cast(Json, rows[-1]["resume"])["call"])
    assert sent["input"] == {**cast(Json, HOLD["input"]), "amount": 450}, sent


@pytest.mark.parametrize("listed", ["names", "records"])
async def test_approving_sends_the_steps_call_when_the_step_lists_its_choices(stack: Stack, listed: str) -> None:  # noqa: F811
    """Approve has no call of its own beside a choice that has one: the decision records its approval for the step's
    call and carries that call, as on a step without choices. Reject records nothing. The call goes out as proposed,
    so a value for it is refused; and the first of two approvals is counted."""
    c, rt = stack
    token = mint_step_up("maya@harborpine.example", step_up_signer(rt))
    wire: Json = {
        "tool": "place_wire_hold",
        "input": {"wireId": "W-1", "action": "hold", "hours": 4, "reason": "Check"},
    }
    plain: list[Any] = ["approve", "reject"] if listed == "names" else [{"name": "approve"}, {"name": "reject"}]

    async def decided(name: str, call: Json, decision: str, **more: Any) -> tuple[Any, dict[str, list[str]], Json]:
        """The route's answer, the people recorded per call, and the decision the run goes on with."""
        run = await _waiting_with(
            stack,
            await typed_case(stack),
            f"step_call_{listed}_{name}",
            {
                "title": "Hold the funds",
                "call": {**call, "step": "the_steps"},
                "options": [{"name": "hold_less", "call": {**LESS, "step": "less"}}, *plain],
            },
        )
        answer = await c.post(f"/reviews/{run}/decision", json={"decision": decision, **more}, headers=REVIEWER)
        with tenant_scope(TENANT):
            people = await ReviewStore(rt.db).approvals_by_step(run)
            rows = [w["payload"] for w in await RunStore(EngineTransactions(rt.db)).work(run) if w["kind"] == "resume"]
        return answer, people, cast(Json, rows[-1]["resume"]) if rows else {}

    asked, people, sent = await decided("no_sign_in", HOLD, "approve")
    assert (asked.status_code, asked.json().get("error", {}).get("code")) == (422, "step_up_required"), asked.text
    assert (people, sent) == ({}, {})
    answer, people, sent = await decided("sent", HOLD, "approve", stepUpToken=token)
    assert answer.status_code == 200 and people == {"the_steps": ["maya@harborpine.example"]}, (answer.text, people)
    approval = cast(Json, sent["approval"])
    assert sent["call"] == {**HOLD, "step": "the_steps"} and approval["step"] == "the_steps", sent
    for name, more in {"amount": {"amount": 20}, "until": {"inputs": {"until": "2027-02-01"}}}.items():
        answer, people, sent = await decided(f"own_{name}", HOLD, "approve", stepUpToken=token, **more)
        assert answer.status_code == 400 and name in answer.json()["error"]["message"], answer.text
        assert (people, sent) == ({}, {}), (people, sent)
    answer, people, sent = await decided("two_people", wire, "approve", stepUpToken=token)
    assert data(answer)["status"] == "in_review" and (len(people["the_steps"]), sent) == (1, {}), (people, sent)
    assert (data(answer)["approvals"], data(answer)["approvalsNeeded"]) == (["maya@harborpine.example"], 2)
    answer, people, sent = await decided("rejected", HOLD, "reject", stepUpToken=token)
    assert data(answer)["status"] == "rejected" and people == {} and "call" not in sent, (people, sent)


async def test_a_task_list_reads_the_directory_once(
    dev_platform: AsyncClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A viewer does not decide reviews, so their write waits for an approver (builders decide since D59).
    james = person("usr_james", ["team_ops"], role="viewer")
    for _ in range(3):
        await drafted(dev_platform, james)
    transport = cast(ASGITransport, dev_platform._transport)  # pyright: ignore[reportPrivateUsage]
    runtime = cast(Any, transport.app).state.runtime
    directory = _Directory(runtime.directory())
    monkeypatch.setattr(runtime, "directory", lambda: directory)
    listed = await dev_platform.get("/reviews", headers=james)
    assert listed.status_code == 200 and len(listed.json()["data"]["data"]) >= 3, listed.text
    assert directory.reads == 1, directory.reads


def test_a_chat_widget_names_its_tool_in_words() -> None:
    """A widget's footer printed the tool's name (`lookup_customer`); the widget now carries the action in words."""
    builder = AssistantBuilder(load_catalog(SEED), MessageDraft(id="m1", role="assistant", content="", at="t"))
    view = {"title": "Marcus Bell", "fields": [{"label": "Customer", "value": "CUS-1002"}]}
    looked = {"id": "c1", "tool": "lookup_customer", "status": "ok", "input": {"customerId": "CUS-1002"}, "view": view}
    held = {"tool": "place_hold", "input": {"account_id": "CHQ-2219", "amount": 3250}, "review_id": "r1"}
    events = [*builder.apply("tool_call", looked), *builder.apply("waiting_review", {"id": "i1", "payload": held})]
    widgets = [e.widget for e in events if isinstance(e, WidgetEvent)]
    assert [w.kind for w in widgets] == ["record", "approval"], widgets
    for w in widgets:
        assert w.tool_label and w.tool_label != w.tool and "_" not in w.tool_label, w


async def _opened(store: CaseStore) -> str:  # noqa: F811
    return str((await store.open(team_id="team_ops", subject="Dispute W-1", priority="high", by="run:r1")).case.id)


async def _responded(store: CaseStore, case_id: str) -> str | None:  # noqa: F811
    return (await store.get(case_id, ["team_ops"])).responded_at


async def test_only_a_person_starts_the_first_response_clock(store: CaseStore) -> None:  # noqa: F811
    case_id = await _opened(store)
    await store.add_event(case_id, "note", ref=None, detail={"text": "auto"}, by="run:r1")
    await store.add_event(case_id, "note", ref=None, detail={"text": "auto"}, by="agent:ag_1")
    await store.change(case_id, {"status": "waiting_on_us"}, by="key:k1")
    assert await _responded(store, case_id) is None
    await store.add_event(case_id, "decision", ref="s1", detail={"decision": "approve"}, by="maya@x.example")
    assert await _responded(store, case_id)


async def test_a_customer_name_change_does_not_start_the_clock(store: CaseStore) -> None:  # noqa: F811
    case_id = await _opened(store)
    await store.change(case_id, {"customer_name": "Marcus Bell", "subject": "Dispute W-2"}, by="maya@x.example")
    assert await _responded(store, case_id) is None
    await store.change(case_id, {"assignee": "maya@x.example"}, by="maya@x.example")
    assert await _responded(store, case_id)


async def test_an_explicit_responded_at_wins(store: CaseStore) -> None:  # noqa: F811
    case_id = await _opened(store)
    imported = "2026-10-01T09:00:00.000Z"
    await store.change(case_id, {"status": "waiting_on_us", "responded_at": imported}, by="maya@x.example")
    await store.add_event(case_id, "note", ref=None, detail={"text": "later"}, by="maya@x.example")
    assert await _responded(store, case_id) == imported


async def test_the_first_response_is_set_once(store: CaseStore) -> None:  # noqa: F811
    case_id = await _opened(store)
    await store.add_event(case_id, "note", ref=None, detail={"text": "first"}, by="maya@x.example")
    first = await _responded(store, case_id)
    await store.change(case_id, {"priority": "urgent"}, by="james@x.example")
    assert first and await _responded(store, case_id) == first


async def test_a_run_outcome_reads_as_words(stack: Stack) -> None:  # noqa: F811
    """The run page printed the outcome's key ("documents_read") in its Run panel and Result section."""
    c, rt = stack
    run = await started_run(c, BUILDER, "wording_outcome")
    with tenant_scope(TENANT):
        await RunStore(EngineTransactions(rt.db)).update(run, status="succeeded", outcome="documents_read")
    detail = (await c.get(f"/v1/runs/{run}", headers=BUILDER)).json()["data"]
    listed = (await c.get("/v1/runs", params={"workflowId": "wording_outcome"}, headers=BUILDER)).json()["data"]
    said = "Finished at the Documents read end."
    assert detail["outcome"] == "documents_read" and detail["outcomeText"] == said, detail
    assert [r["outcomeText"] for r in listed["data"]] == [said], listed
    rows = [r for r in (await activity(c, BUILDER, kind="workflow_run"))["data"] if r["ref"]["id"] == run]
    # Activity reads the same sentence as the run page, so a finished run never shows a bare key there either.
    assert [r["outcomeText"] for r in rows] == [said], rows


async def test_a_finished_run_says_which_end_it_reached_by_its_name(stack: Stack) -> None:  # noqa: F811
    """A finished run's outcome read as its End's key ("Not found", "Small"), which looked like a server error. It
    names the End the run reached, as the workflow names it, on the list and the run page, read once for the page."""
    c, rt = stack
    run = await started_run(c, BUILDER, "wording_end")
    journal = SqlJournal(EngineTransactions(rt.db))
    with tenant_scope(TENANT):
        row = StepRow(run, "small", 1, 1, "running", "none", f"{run}:small:1:1", node_type="ops.flow.end")
        await journal.begin(row)
        await RunStore(EngineTransactions(rt.db)).update(run, status="failed", outcome="small")
    detail = (await c.get(f"/v1/runs/{run}", headers=BUILDER)).json()["data"]
    listed = (await c.get("/v1/runs", params={"workflowId": "wording_end"}, headers=BUILDER)).json()["data"]
    assert detail["outcomeText"] == "Failed at the Small end.", detail
    assert [r["outcomeText"] for r in listed["data"]] == ["Failed at the Small end."], listed


async def test_a_run_actor_without_a_name_is_not_its_id(stack: Stack) -> None:  # noqa: F811
    """A run was named by its workflow's id ("levy_mail_intake_a0877a1d") where people read its name: in the Run panel,
    and as the actor of what it did when its version has no name."""
    c, rt = stack
    run = await started_run(c, BUILDER, "wording_named")
    detail = (await c.get(f"/v1/runs/{run}", headers=BUILDER)).json()["data"]
    assert detail["workflowName"] == "Refund check", detail["workflowName"]
    with tenant_scope(TENANT):
        async with tenant_tx(rt.db) as conn:
            d = engine_definitions
            await conn.execute(d.update().where(d.c.workflow_id == "wording_named").values(name=""))
        named = await actors(rt, [f"run:{run}"])
    assert named[f"run:{run}"]["name"] == "a workflow run", named
    detail = (await c.get(f"/v1/runs/{run}", headers=BUILDER)).json()["data"]
    assert detail["workflowName"] == "a workflow run", detail["workflowName"]


async def test_a_call_of_another_team_is_not_read(stack: Stack) -> None:  # noqa: F811
    """Activity words a chat call by reading its event by id; that read crossed teams, so another team's call input
    could be worded on this team's page."""
    _, rt = stack
    data = {"tool": "list_accounts", "status": "ok", "input": {"customerId": "CUS-9"}}
    with tenant_scope(TENANT):
        theirs = await EventLog(rt.db).append(
            thread_id="th_other", team_id="team_other", run_id=None, type_="tool_end", node="agent", data=data
        )
        rows: list[Json] = [{"kind": "tool_call", "source_type": "chat", "row_id": theirs.id}]
        with acting_as("team_ops"):
            seen = await Activity(rt.db).calls(rows)
        with acting_as("team_other"):
            own = await Activity(rt.db).calls(rows)
    assert seen == {} and own[theirs.id]["tool"] == "list_accounts", (seen, own)


async def test_a_call_carrying_an_object_reads_without_it(stack: Stack) -> None:  # noqa: F811
    """A webhook step's story line read "payload case id case_2379…, customer id CUS-1001, account …": the object the
    call carries flattened into the sentence."""
    _, rt = stack
    payload: Json = {"caseId": "case_2379bac6ca62", "customerId": "CUS-1001", "account": "CHQ-2219", "amount": 2140.55}
    call: Json = {"tool": "notify_webhook", "input": {"hook": "holds", "event": "hold.placed", "payload": payload}}
    with tenant_scope(TENANT):
        told = await describe_call(rt, call, currency=None, money_key=None)
    assert told["sentence"] == "Notify webhook: hook holds, event hold.placed", told


async def test_a_record_change_shows_each_field_it_writes(stack: Stack) -> None:  # noqa: F811
    """An approver of a record change saw nothing of what would change: the object of changed fields was dropped from
    the card. Each field is a row, though never part of the sentence."""
    _, rt = stack
    call: Json = {
        "tool": "crm_update",
        "input": {"object": "Case", "fields": {"Status": "Escalated", "Priority": "High"}},
    }
    with tenant_scope(TENANT):
        told = await describe_call(rt, call, currency=None, money_key=None)
    rows = {f["label"]: f["value"] for f in told["fields"]}
    assert rows.get("Fields · Status") == "Escalated" and rows.get("Fields · Priority") == "High", told
    assert "Escalated" not in told["sentence"], told


def test_a_chat_approval_shows_an_object_as_rows_never_raw() -> None:
    """The chat card showed `{'Status': 'Escalated'}` for a record change: each field is now its own row."""
    builder = AssistantBuilder(load_catalog(SEED), MessageDraft(id="m1", role="assistant", content="", at="t"))
    held = {"tool": "crm_update", "input": {"object": "Case", "fields": {"Status": "Escalated"}}, "review_id": "r1"}
    events = builder.apply("waiting_review", {"id": "i1", "payload": held})
    widget = next(e.widget for e in events if isinstance(e, WidgetEvent))
    assert isinstance(widget, ApprovalWidget), widget
    rows = {f.label: f.value for f in widget.fields}
    assert rows.get("Fields · Status") == "Escalated" and rows.get("Object") == "Case", rows
    assert not any("{" in v for v in rows.values()), rows


def test_a_chat_approval_shows_a_list_of_records_as_rows() -> None:
    """Chat used to join a list of accounts into one string; the run page 500'd on the same shape. One expander."""
    builder = AssistantBuilder(load_catalog(SEED), MessageDraft(id="m1", role="assistant", content="", at="t"))
    held = {
        "tool": "compute_levy_hold",
        "input": {"accounts": [{"id": "CHQ-2219", "balance": 5000.0}]},
        "review_id": "r1",
    }
    events = builder.apply("waiting_review", {"id": "i1", "payload": held})
    widget = next(e.widget for e in events if isinstance(e, WidgetEvent))
    assert isinstance(widget, ApprovalWidget), widget
    rows = {f.label: f.value for f in widget.fields}
    assert rows.get("Accounts · 1 · Id") == "CHQ-2219", rows
    assert "5,000" in (rows.get("Accounts · 1 · Balance") or ""), rows
