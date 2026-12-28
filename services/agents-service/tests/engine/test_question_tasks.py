"""A run waiting at an Ask step in Human Tasks, through the real routes and worker on PostgreSQL, by failure mode:
the question is listed as an approval; two questions of one run share one id, so the second hides the first; a
question that was already waiting, or already answered, keeps the run's id; its deadline is the workspace's review
deadline instead of the step's own time limit; the store returns another team's time limits; another team reads the
question; a decision sent with the question's own id is refused; a review step whose deadline is past any calendar date
fails the list; a question assigned under its run's id loses its assignee; who may finish a waiting step differs
between Reviews and its link; an answer sent again runs the workflow on twice, or a different one passes for the
first; a late answer to a step that timed out is not refused."""

from __future__ import annotations

import time
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Any, Protocol, cast
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from ops_agents.api import engine_reviews
from ops_agents.api.app import create_app
from ops_agents.api.deps import Runtime
from ops_agents.api.engine_resume import resume_link
from ops_agents.store.engine import EngineTransactions
from ops_agents.store.review_assignments import ReviewAssignments
from ops_agents.store.tenancy import LOCAL_TENANT, tenant_scope
from ops_engine.definition import WorkflowDefinition, parse
from ops_engine.store import DefinitionStore, RunStore, Transactions
from ops_engine.worker import Worker
from ops_service_kit.ids import new_id
from ops_service_kit.settings import Settings
from ops_store.team_scope import acting_as
from tests.conftest import SEED, FakeGraphModels, fixture_knowledge, scripted_model, signed_in, with_sign_in
from tests.engine.test_lifecycle import NoTools, data, drain, worker
from tests.engine.test_review_deadline import SLA_HOURS, deadline_passes
from tests.run_rows import write_run

Stack = tuple[httpx.AsyncClient, Worker, Runtime, AsyncEngine]

ACCOUNT = "Which account is this about?"
AMOUNT = "What amount should be refunded?"
TWO_HOURS = 7200


def _node(nid: str, kind: str, name: str, **parameters: Any) -> dict[str, Any]:
    return {"id": nid, "type": kind, "typeVersion": 1, "name": name, "parameters": parameters}


def _wire(source: str, port: str, target: str) -> dict[str, Any]:
    return {"from": {"node": source, "port": port}, "to": {"node": target, "port": "in"}}


def _asks(*steps: tuple[str, str, float | None]) -> WorkflowDefinition:
    """A workflow that asks each of `steps` (node id, prompt, time limit in seconds or None for the step's default) in
    turn: a reply goes on to the next question and then ends as answered, a question nobody answers ends as late."""
    nodes = [_node("start", "ops.trigger.request", "Start")]
    wires: list[dict[str, Any]] = []
    before, port = "start", "payload"
    for nid, prompt, seconds in steps:
        limit: dict[str, Any] = {} if seconds is None else {"timeoutSeconds": seconds}
        nodes.append(_node(nid, "ops.flow.ask", f"Ask {nid}", prompt=prompt, **limit))
        nodes.append(_node(f"late_{nid}", "ops.flow.end", f"Late {nid}", outcome="late"))
        wires += [_wire(before, port, nid), _wire(nid, "timedOut", f"late_{nid}")]
        before, port = nid, "replied"
    nodes.append(_node("done", "ops.flow.end", "Done", outcome="answered"))
    wires.append(_wire(before, port, "done"))
    return parse({"schemaVersion": 2, "id": f"ask_{uuid4().hex[:8]}", "nodes": nodes, "connections": wires})


def _review(hours: float | None = None) -> WorkflowDefinition:
    """A workflow with one review step, for a task that is an approval, due in `hours` or, when None, at the
    workspace's review deadline."""
    limit: dict[str, Any] = {} if hours is None else {"slaHours": hours}
    return parse(
        {
            "schemaVersion": 2,
            "id": f"check_{uuid4().hex[:8]}",
            "nodes": [
                _node("start", "ops.trigger.request", "Start"),
                _node("review", "ops.flow.humanReview", "Review", title="Check the refund", **limit),
                _node("ok", "ops.flow.end", "Approved", outcome="approved"),
                _node("no", "ops.flow.end", "Rejected", outcome="rejected"),
            ],
            "connections": [
                _wire("start", "payload", "review"),
                _wire("review", "approve", "ok"),
                _wire("review", "reject", "no"),
            ],
        }
    )


@pytest.fixture
async def engine(database_url: str) -> AsyncIterator[AsyncEngine]:
    e = create_async_engine(database_url)
    yield e
    await e.dispose()


@pytest.fixture
async def stack(engine: AsyncEngine, database_url: str) -> AsyncIterator[Stack]:
    settings = Settings(database_url=database_url, seed_dir=SEED)
    app: FastAPI = create_app(
        settings,
        model=scripted_model(),
        engine=engine,
        checkpointer=InMemorySaver(),
        graph_models=FakeGraphModels(),
        knowledge=fixture_knowledge(),
        auth=with_sign_in(settings),
    )
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://runtime") as c,
    ):
        yield c, worker(engine, NoTools()), cast(Runtime, app.state.runtime), engine


def _team() -> str:
    """A team of this test alone, so its task list holds only what the test started."""
    return f"team_{uuid4().hex[:8]}"


def _reviewer(team: str) -> dict[str, str]:
    """A reviewer of `team` who started none of its runs."""
    return signed_in(f"reviewer.{team}@harborpine.example", "approver", team)


async def _started(engine: AsyncEngine, tenant: str, team: str, flow: WorkflowDefinition) -> str:
    """A live run of `flow` in `team`, queued for a worker."""
    tx = EngineTransactions(engine)
    with tenant_scope(tenant):
        version, _ = await DefinitionStore(tx).publish(
            flow.id, name="Questions", definition=flow.wire(), digest=flow.digest(), now="n", by="a@x", stage="live",
            team=team,
        )  # fmt: skip
        run_id = new_id("wfrun")
        await write_run(
            tx,
            {"id": run_id, "team_id": team, "workflow_id": flow.id, "version": version, "digest": flow.digest()}
            | {"run_key": run_id, "mode": "live", "input": {}, "created_by": "a@x"},
        )
    return run_id


async def _stored(engine: AsyncEngine, run_id: str) -> dict[str, Any]:
    with tenant_scope(LOCAL_TENANT):
        return await RunStore(EngineTransactions(engine)).get(run_id) or {}


async def _waiting(stack: Stack, team: str, flow: WorkflowDefinition, at: str) -> str:
    """A run of `flow` in `team` that the worker ran until it waits at step `at`."""
    _, w, _, engine = stack
    run_id = await _started(engine, LOCAL_TENANT, team, flow)
    await drain(w)
    run = await _stored(engine, run_id)
    paused: dict[str, Any] = run.get("waiting") or {}
    assert (run.get("status"), paused.get("node")) == ("waiting", at), run
    return run_id


async def _tasks(c: httpx.AsyncClient, who: dict[str, str], run_id: str, view: str = "all") -> list[dict[str, Any]]:
    """The tasks of one run in a Human Tasks view, as `who` lists them."""
    rows: list[dict[str, Any]] = data(await c.get("/reviews", params={"view": view, "pageSize": 500}, headers=who))[
        "data"
    ]
    return [r for r in rows if r.get("runId") == run_id]


async def _task(c: httpx.AsyncClient, who: dict[str, str], task_id: str) -> dict[str, Any]:
    found: dict[str, Any] = data(await c.get(f"/reviews/{task_id}", headers=who))
    return found


def _seconds(at: str) -> float:
    """An ISO time as epoch seconds."""
    return datetime.fromisoformat(at.replace("Z", "+00:00")).timestamp()


async def test_a_run_waiting_at_an_ask_step_is_a_question_named_by_its_prompt(stack: Stack) -> None:
    """Failure mode: a question is listed and opened as an approval, so a person is offered Approve and Reject on
    something that asks for an answer; or every paused step becomes a question and a review step loses its kind."""
    c, _, _, _ = stack
    team = _team()
    who = _reviewer(team)
    asked = await _waiting(stack, team, _asks(("ask", ACCOUNT, None)), "ask")
    reviewed = await _waiting(stack, team, _review(), "review")

    [row] = await _tasks(c, who, asked, "open")
    opened = await _task(c, who, asked)
    [approval] = await _tasks(c, who, reviewed, "open")

    assert (row["kind"], row["title"]) == ("question", ACCOUNT), row
    assert (opened["kind"], opened["title"], opened["question"]) == ("question", ACCOUNT, ACCOUNT), opened
    assert (approval["kind"], approval["id"]) == ("approval", f"{reviewed}:review:1"), approval


async def test_two_questions_of_one_run_are_two_tasks_each_opened_by_its_own_id(stack: Stack) -> None:
    """Failure mode: both questions of a run carry the run's id, so the answered one and the open one are one row and
    a link to the first opens the second."""
    c, w, _, engine = stack
    team = _team()
    who = _reviewer(team)
    run_id = await _waiting(stack, team, _asks(("first", ACCOUNT, None), ("second", AMOUNT, None)), "first")
    data(await c.post(f"/reviews/{run_id}/decision", json={"decision": "approved"}, headers=who))
    await drain(w)
    paused: dict[str, Any] = (await _stored(engine, run_id)).get("waiting") or {}
    assert paused.get("node") == "second", paused
    first, second = f"{run_id}:first:1", f"{run_id}:second:1"

    listed = {r["id"]: (r["status"], r["title"]) for r in await _tasks(c, who, run_id)}
    closed = await _task(c, who, first)
    waiting = await _task(c, who, second)
    by_run = await _task(c, who, run_id)

    assert listed == {first: ("approved", ACCOUNT), second: ("pending", AMOUNT)}, listed
    assert (closed["id"], closed["status"], closed["title"]) == (first, "approved", ACCOUNT), closed
    assert (waiting["id"], waiting["status"], waiting["title"]) == (second, "pending", AMOUNT), waiting
    assert (by_run["id"], by_run["status"]) == (second, "pending"), "a run's id names the question it waits on now"


async def test_a_question_stored_without_its_step_id_is_listed_and_opened_by_its_full_id(stack: Stack) -> None:
    """Failure mode: the id is read from the stored pause, which names no step for a question, so a question that was
    already waiting, and one answered before, stay under the run's id until their rows are rewritten."""
    c, _, _, engine = stack
    team = _team()
    who = _reviewer(team)
    run_id = await _waiting(stack, team, _asks(("ask", ACCOUNT, None)), "ask")
    paused: dict[str, Any] = (await _stored(engine, run_id)).get("waiting") or {}
    held: dict[str, Any] = paused.get("payload") or {}
    assert held.get("kind") == "external" and "step_id" not in held, held
    full = f"{run_id}:ask:1"

    [waiting] = await _tasks(c, who, run_id, "open")
    opened = await _task(c, who, full)
    data(await c.post(f"/reviews/{run_id}/decision", json={"decision": "approved"}, headers=who))
    with tenant_scope(LOCAL_TENANT):
        work = await RunStore(EngineTransactions(engine)).work(run_id)
    [answer] = [x["payload"] for x in work if x["kind"] == "resume"]
    [answered] = await _tasks(c, who, run_id, "resolved")

    assert "step_id" not in answer["payload"], answer
    assert (waiting["id"], waiting["kind"], waiting["status"]) == (full, "question", "pending"), waiting
    assert (opened["id"], opened["kind"], opened["status"]) == (full, "question", "pending"), opened
    assert (answered["id"], answered["kind"], answered["status"]) == (full, "question", "approved"), answered


class _WorkspaceDeadline:
    """The workspace's review deadline, as the service reads it from the workspace's policies."""

    def __init__(self, hours: float) -> None:
        self._hours = hours

    async def hours(self) -> float:
        return self._hours


async def test_a_question_is_due_at_its_steps_time_limit_whatever_the_workspace_deadline(stack: Stack) -> None:
    """Failure mode: the countdown is taken from the workspace's review deadline, or left empty, so the task shows a
    deadline other than the moment the run stops waiting and takes its timed-out path."""
    c, _, rt, _ = stack
    rt.review_sla = _WorkspaceDeadline(30.0)
    team = _team()
    who = _reviewer(team)
    before = time.time()
    run_id = await _waiting(stack, team, _asks(("ask", ACCOUNT, TWO_HOURS)), "ask")
    after = time.time()

    [row] = await _tasks(c, who, run_id, "open")
    opened = await _task(c, who, run_id)

    for shown in (row, opened):
        assert isinstance(shown["dueAt"], str), shown
        assert before + TWO_HOURS - 3 <= _seconds(shown["dueAt"]) <= after + TWO_HOURS + 3, shown["dueAt"]
        assert shown["slaMinutes"] in (118, 119, 120), shown["slaMinutes"]
    policy: dict[str, Any] = opened["policy"]
    assert (policy["sla"], policy["onTimeout"]) == ("2h", engine_reviews.ON_TIMEOUT["expire"]), policy


async def test_a_question_whose_time_limit_ends_past_any_calendar_date_is_listed_without_a_deadline(
    stack: Stack,
) -> None:
    """Failure mode: a time limit that ends after the last date a calendar holds cannot be turned into a date, so the
    list of tasks fails for the whole team instead of showing that question with no deadline."""
    c, _, _, _ = stack
    team = _team()
    who = _reviewer(team)
    endless = await _waiting(stack, team, _asks(("ask", ACCOUNT, 1e12)), "ask")
    timed = await _waiting(stack, team, _asks(("ask", AMOUNT, TWO_HOURS)), "ask")

    listed = await c.get("/reviews", params={"view": "open", "pageSize": 500}, headers=who)

    assert listed.status_code == 200, listed.text
    rows: dict[str, dict[str, Any]] = {r["runId"]: r for r in listed.json()["data"]["data"]}
    assert set(rows) == {endless, timed}, sorted(rows)
    shown = rows[endless]
    assert (shown["kind"], shown["title"]) == ("question", ACCOUNT), shown
    assert (shown["dueAt"], shown["slaMinutes"]) == (None, None), shown
    assert isinstance(rows[timed]["dueAt"], str), rows[timed]
    assert rows[timed]["slaMinutes"] in (118, 119, 120), rows[timed]


async def test_a_review_whose_deadline_is_past_any_calendar_date_is_listed_without_a_deadline(stack: Stack) -> None:
    """Failure mode: a review step's hours end after the last date a calendar holds, so the list of tasks fails for
    the whole team while the review waits, and again once it is decided."""
    c, _, _, _ = stack
    team = _team()
    who = _reviewer(team)
    waiting = await _waiting(stack, team, _review(1e12), "review")
    closed = await _waiting(stack, team, _review(1e12), "review")

    before = await _tasks(c, who, waiting, "open")
    sent = await c.post(f"/reviews/{closed}:review:1/decision", json={"decision": "approved"}, headers=who)
    [still_open] = await _tasks(c, who, waiting, "open")
    [decided] = await _tasks(c, who, closed, "resolved")

    assert [r["id"] for r in before] == [f"{waiting}:review:1"], before
    assert sent.status_code == 200, sent.text
    assert (still_open["id"], still_open["status"]) == (f"{waiting}:review:1", "pending"), still_open
    assert (decided["id"], decided["status"]) == (f"{closed}:review:1", "approved"), decided
    for shown in (still_open, decided):
        assert (shown["dueAt"], shown["slaMinutes"]) == (None, None), shown


async def test_an_open_question_assigned_under_its_runs_id_keeps_its_assignee_until_reassigned(stack: Stack) -> None:
    """Failure mode: an assignment is looked up by the question's full id alone, so a question assigned while its id
    was the run's shows nobody; or the older assignment hides the one made since."""
    c, _, _, engine = stack
    team = _team()
    who = _reviewer(team)
    earlier, later = f"earlier.{team}@harborpine.example", f"later.{team}@harborpine.example"
    run_id = await _waiting(stack, team, _asks(("ask", ACCOUNT, None)), "ask")
    full = f"{run_id}:ask:1"
    with tenant_scope(LOCAL_TENANT), acting_as(team):
        await ReviewAssignments(engine).assign(run_id, earlier, by=earlier)

    [row] = await _tasks(c, who, run_id, "open")
    opened = await _task(c, who, full)
    assert (row["id"], row["assignee"], opened["assignee"]) == (full, earlier, earlier), (row, opened)

    sent = data(await c.post("/reviews/assign", json={"ids": [full], "assignee": later}, headers=who))
    [row] = await _tasks(c, who, run_id, "open")
    opened = await _task(c, who, full)
    assert sent == {"updated": [full], "skipped": []}, sent
    assert (row["assignee"], opened["assignee"]) == (later, later), (row, opened)


class _TimeLimits(Protocol):
    """The store's read of stored time limits, by `<run id>:<node id>:<iteration>`."""

    async def waits_due(self, run_ids: list[str]) -> dict[str, str]: ...


def _limits(store: RunStore) -> _TimeLimits:
    return cast(_TimeLimits, store)


def _pause(interrupt: str) -> dict[str, Any]:
    return {"node": "ask", "iteration": 1, "interruptId": interrupt, "payload": {"kind": "external"}}


async def test_the_stored_time_limits_of_runs_are_read_for_the_acting_team_only(engine: AsyncEngine) -> None:
    """Failure mode: the read returns a wait of another team, a wait that has no limit, or only the last group of a
    long list of runs; or it asks the database when no run was named."""
    tenant, due = f"t-{uuid4().hex[:8]}", time.time() + TWO_HOURS
    runs = RunStore(EngineTransactions(engine))
    timed, later, unlimited, theirs = [
        await _started(engine, tenant, team, _asks(("ask", ACCOUNT, None)))
        for team in ("team_ops", "team_ops", "team_ops", "team_fraud")
    ]
    with tenant_scope(tenant), acting_as("team_ops"):
        for run_id in (timed, later):
            wait = {"event": "ask.replied", "key": run_id, "dueAt": due}
            await runs.park(run_id, generation=None, waiting=_pause(f"int_{run_id}"), wait=wait)
        await runs.park(
            unlimited, generation=None, waiting=_pause("int_open"), wait={"event": "ask.replied", "key": unlimited}
        )
    with tenant_scope(tenant), acting_as("team_fraud"):
        wait = {"event": "ask.replied", "key": theirs, "dueAt": due}
        await runs.park(theirs, generation=None, waiting=_pause("int_theirs"), wait=wait)
    unknown = [new_id("wfrun") for _ in range(1500)]

    with tenant_scope(tenant), acting_as("team_ops"):
        found = await _limits(runs).waits_due([timed, unlimited, theirs])
        many = await _limits(runs).waits_due([timed, *unknown, later])
    with tenant_scope(tenant), acting_as("team_fraud"):
        other = await _limits(runs).waits_due([timed, later, unlimited, theirs])
    none = await _limits(RunStore(cast(Transactions, object()))).waits_due([])

    assert list(found) == [f"{timed}:ask:1"], found
    assert abs(_seconds(found[f"{timed}:ask:1"]) - due) < 1, found
    assert set(many) == {f"{timed}:ask:1", f"{later}:ask:1"}, sorted(many)
    assert list(other) == [f"{theirs}:ask:1"], other
    assert none == {}, none


async def test_another_team_neither_lists_nor_opens_a_question(stack: Stack) -> None:
    """Failure mode: a question's own id is looked up without the reader's team, so a person of another team who
    learns the id opens the question, or sees it in their list."""
    c, _, _, _ = stack
    team = _team()
    outsider = signed_in("outsider@harborpine.example", "approver", _team())
    run_id = await _waiting(stack, team, _asks(("ask", ACCOUNT, None)), "ask")
    full = f"{run_id}:ask:1"

    own = await c.get(f"/reviews/{full}", headers=_reviewer(team))
    by_full = await c.get(f"/reviews/{full}", headers=outsider)
    by_run = await c.get(f"/reviews/{run_id}", headers=outsider)
    listed = await _tasks(c, outsider, run_id)

    assert own.status_code == 200, own.text
    assert (by_full.status_code, by_run.status_code) == (404, 404), (by_full.text, by_run.text)
    assert listed == [], listed


@pytest.mark.parametrize(("decision", "status"), [("approved", "approved"), ("rejected", "rejected")])
async def test_a_decision_sent_with_a_questions_full_id_resumes_the_run(
    stack: Stack, decision: str, status: str
) -> None:
    """Failure mode: the decide route knows a question only by its run's id, so the id the list gives is refused and
    the run keeps waiting; or the decided question drops out of the list, or returns under the run's id."""
    c, w, _, engine = stack
    team = _team()
    who = _reviewer(team)
    run_id = await _waiting(stack, team, _asks(("ask", ACCOUNT, None)), "ask")
    full = f"{run_id}:ask:1"

    sent = await c.post(f"/reviews/{full}/decision", json={"decision": decision, "reason": "Checked"}, headers=who)
    await drain(w)
    run = await _stored(engine, run_id)
    still_open = await _tasks(c, who, run_id, "open")
    decided = [(r["id"], r["status"]) for r in await _tasks(c, who, run_id, "resolved")]

    assert sent.status_code == 200, sent.text
    assert (sent.json()["data"]["id"], sent.json()["data"]["status"]) == (full, status), sent.text
    assert (run.get("status"), run.get("outcome")) == ("succeeded", "answered"), run
    assert still_open == [] and decided == [(full, status)], (still_open, decided)


def _waits(kind: str, went: str, **parameters: Any) -> WorkflowDefinition:
    """A workflow of one step that waits for something other than a person, going on by its port `went`."""
    return parse(
        {
            "schemaVersion": 2,
            "id": f"wait_{uuid4().hex[:8]}",
            "nodes": [
                _node("start", "ops.trigger.request", "Start"),
                _node("wait", kind, "Core banking confirms", **parameters),
                _node("done", "ops.flow.end", "Done", outcome="answered", output="$.nodes.wait.out"),
            ],
            "connections": [_wire("start", "payload", "wait"), _wire("wait", went, "done")],
        }
    )


OUTSIDE = _waits("ops.flow.waitFor", "ok", timeoutSeconds=TWO_HOURS)
# A builder names the event freely, so the name says nothing about who may finish the step.
LIKE_A_QUESTION = _waits("ops.flow.waitFor", "ok", event="ask.replied", key="case-7", timeoutSeconds=TWO_HOURS)
LIKE_A_SIGN_IN = _waits("ops.flow.waitFor", "ok", event="app_account.connected", key="k", timeoutSeconds=TWO_HOURS)
A_TIME = _waits("ops.flow.wait", "out", seconds=TWO_HOURS)


async def _link(stack: Stack, team: str, run_id: str) -> dict[str, str]:
    """The link an outside system answers the run's waiting step with."""
    _, _, rt, engine = stack
    waiting = (await _stored(engine, run_id))["waiting"]
    key = rt.settings.session_token_key.get_secret_value()
    return resume_link(key, tenant=LOCAL_TENANT, team=team, run_id=run_id, waiting=waiting, seconds=600)


async def _answer(c: httpx.AsyncClient, link: dict[str, str], body: dict[str, Any]) -> httpx.Response:
    return await c.post(link["url"], json=body, headers={"Authorization": f"Bearer {link['token']}"})


@pytest.mark.parametrize(
    ("flow", "who_can"),
    [
        (OUTSIDE, "outside system"),
        (LIKE_A_QUESTION, "outside system"),
        (LIKE_A_SIGN_IN, "outside system"),
        (A_TIME, "its time"),
    ],
    ids=["outside", "named-like-a-question", "named-like-a-sign-in", "time"],
)
async def test_reviews_refuses_a_step_no_person_decides_and_says_who_can_finish_it(
    stack: Stack, flow: WorkflowDefinition, who_can: str
) -> None:
    """Reviews decides the steps a person decides; any other is refused, alone and in a bulk decision, naming who
    finishes it, and its task offers no decision."""
    c, w, _, engine = stack
    team = _team()
    who = _reviewer(team)
    run_id = await _waiting(stack, team, flow, "wait")

    shown = await _task(c, who, run_id)
    sent = await c.post(f"/reviews/{run_id}/decision", json={"decision": "approved", "reason": "Yes"}, headers=who)
    bulk = data(await c.post("/reviews/bulk-decision", json={"ids": [run_id], "decision": "approved"}, headers=who))
    await drain(w)
    run = await _stored(engine, run_id)

    assert sent.status_code == 409 and sent.json()["error"]["code"] == "not_decided_in_reviews", sent.text
    assert who_can in sent.json()["error"]["message"], sent.text
    assert bulk == {"updated": [], "skipped": [{"id": run_id, "reason": sent.json()["error"]["message"]}]}, bulk
    assert (shown["canDecide"], shown["finishedBy"]) == (False, sent.json()["error"]["message"]), shown
    assert (run["status"], run["waiting"]["node"]) == ("waiting", "wait"), run


async def test_after_a_restart_a_waiting_step_is_finished_by_the_same_callers(stack: Stack, database_url: str) -> None:
    """Failure mode: who may finish a step is kept in the process, so a step parked before a restart follows another
    rule after it."""
    _, _, _, engine = stack
    team = _team()
    who = _reviewer(team)
    outside = await _waiting(stack, team, OUTSIDE, "wait")
    asked = await _waiting(stack, team, _asks(("ask", ACCOUNT, None)), "ask")
    link = await _link(stack, team, outside)
    settings = Settings(database_url=database_url, seed_dir=SEED)
    restarted = create_app(
        settings, model=scripted_model(), engine=engine, checkpointer=InMemorySaver(), graph_models=FakeGraphModels(),
        knowledge=fixture_knowledge(), auth=with_sign_in(settings),
    )  # fmt: skip
    async with (
        restarted.router.lifespan_context(restarted),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=restarted), base_url="http://runtime") as after,
    ):
        refused = await after.post(f"/reviews/{outside}/decision", json={"decision": "approved"}, headers=who)
        answered = await _answer(after, link, {"approved": True})
        decided = await after.post(f"/reviews/{asked}/decision", json={"decision": "approved"}, headers=who)

    assert (refused.status_code, answered.status_code, decided.status_code) == (409, 202, 200), refused.text


async def test_an_answer_sent_again_is_the_first_one_and_a_different_one_is_refused(stack: Stack) -> None:
    """Failure mode: a caller whose reply got lost sends the same answer again and is refused, or the run goes on
    twice, or other words for a question pass for the answer it went on with."""
    c, w, _, engine = stack
    team = _team()
    who = _reviewer(team)
    outside = await _waiting(stack, team, OUTSIDE, "wait")
    asked = await _waiting(stack, team, _asks(("ask", ACCOUNT, None)), "ask")
    link = await _link(stack, team, outside)
    question = f"/reviews/{asked}:ask:1/decision"
    said = {"decision": "approved", "reason": "Account 4471"}

    first = await _answer(c, link, {"approved": True})
    queued = await _answer(c, link, {"approved": True})
    one = await c.post(question, json=said, headers=who)
    two = await c.post(question, json=said, headers=who)
    await drain(w)
    ended = await _answer(c, link, {"approved": True})
    other = await _answer(c, link, {"approved": False})
    three = await c.post(question, json=said, headers=who)
    changed = await c.post(question, json=said | {"reason": "Account 9920"}, headers=who)
    await drain(w)

    assert (first.status_code, queued.status_code, ended.status_code) == (202, 202, 202), (queued.text, ended.text)
    assert first.json()["data"] == queued.json()["data"] == ended.json()["data"], ended.text
    assert (other.status_code, other.json()["error"]["code"]) == (409, "already_resumed"), other.text
    assert (one.status_code, two.status_code, three.status_code) == (200, 200, 200), three.text
    assert three.json()["data"]["decisionReason"] == "Account 4471", three.text
    assert (changed.status_code, changed.json()["error"]["code"]) == (409, "already_decided"), changed.text
    for run_id, out in ((outside, {"approved": True}), (asked, None)):
        run = await _stored(engine, run_id)
        with tenant_scope(LOCAL_TENANT):
            work = await RunStore(EngineTransactions(engine)).work(run_id)
        assert (run["status"], run["outcome"]) == ("succeeded", "answered"), run
        assert out is None or run["output"] == out, run
        assert [x["kind"] for x in work].count("resume") == 1, work


async def test_the_same_answer_to_an_earlier_question_is_read_from_that_question(stack: Stack) -> None:
    """Failure mode: an answer sent again is compared with the run's latest answer, so repeating the first question's
    answer after the second was given is refused, or shows the second question; or the run's own id, which names no
    question, stops meaning the latest answer."""
    c, w, _, _ = stack
    team = _team()
    who = _reviewer(team)
    run_id = await _waiting(stack, team, _asks(("first", ACCOUNT, None), ("second", AMOUNT, None)), "first")
    answers = {"first": "Account 4471", "second": "250"}
    for step, reason in answers.items():
        sent = {"decision": "approved", "reason": reason}
        data(await c.post(f"/reviews/{run_id}:{step}:1/decision", json=sent, headers=who))
        await drain(w)

    again = await c.post(
        f"/reviews/{run_id}:first:1/decision", json={"decision": "approved", "reason": answers["first"]}, headers=who
    )

    by_run = await c.post(
        f"/reviews/{run_id}/decision", json={"decision": "approved", "reason": answers["second"]}, headers=who
    )

    assert again.status_code == 200, again.text
    assert (again.json()["data"]["title"], again.json()["data"]["decisionReason"]) == (ACCOUNT, "Account 4471")
    assert by_run.status_code == 200, by_run.text
    assert (by_run.json()["data"]["title"], by_run.json()["data"]["decisionReason"]) == (AMOUNT, "250")


def _second_after_first_times_out(kind: str, went: str, late: str, **parameters: Any) -> WorkflowDefinition:
    """A workflow of two steps a person decides: the second opens when the first times out, by its port `late`, and
    ends the run by its port `went`."""
    return parse(
        {
            "schemaVersion": 2,
            "id": f"late_{uuid4().hex[:8]}",
            "nodes": [
                _node("start", "ops.trigger.request", "Start"),
                _node("first", kind, "First", **parameters),
                _node("second", kind, "Second", **parameters),
                _node("done", "ops.flow.end", "Done", outcome="answered"),
                _node("other", "ops.flow.end", "Other", outcome="other"),
            ],
            "connections": [
                _wire("start", "payload", "first"),
                _wire("first", late, "second"),
                _wire("first", went, "other"),
                _wire("second", went, "done"),
                _wire("second", late, "other"),
            ],
        }
    )


@pytest.mark.parametrize(
    ("flow", "late_reason"),
    [
        (
            _second_after_first_times_out(
                "ops.flow.ask", "replied", "timedOut", prompt=ACCOUNT, timeoutSeconds=SLA_HOURS * 3600
            ),
            "Account 4471",
        ),
        (
            _second_after_first_times_out(
                "ops.flow.humanReview", "approve", "timeout", title="Check", slaHours=SLA_HOURS, onTimeout="expire"
            ),
            None,
        ),
    ],
    ids=["question", "review"],
)
async def test_a_late_decision_on_a_step_that_timed_out_is_refused_as_not_waiting(
    stack: Stack, flow: WorkflowDefinition, late_reason: str | None
) -> None:
    """Failure mode: a late decision sent with the id of a step that timed out is not refused as a run that no longer
    waits there."""
    c, w, _, engine = stack
    team = _team()
    who = _reviewer(team)
    run_id = await _waiting(stack, team, flow, "first")
    await deadline_passes(engine, LOCAL_TENANT, run_id)
    await drain(w)
    second = {"decision": "approved", "reason": "250"}
    data(await c.post(f"/reviews/{run_id}:second:1/decision", json=second, headers=who))
    await drain(w)
    run = await _stored(engine, run_id)
    assert (run["status"], run["outcome"]) == ("succeeded", "answered"), run

    late = await c.post(
        f"/reviews/{run_id}:first:1/decision", json={"decision": "approved", "reason": late_reason}, headers=who
    )

    assert late.status_code == 409, late.text
    assert late.json()["error"]["code"] == "run_not_waiting", late.text
