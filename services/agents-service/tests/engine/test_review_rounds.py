"""The approvals of a held write across the rounds of its review, through the worker on both databases, by failure mode:
each round is approved on its own; a round found again by a retry keeps its approvals; the last approver can send
a decision again that was not queued; the run and its case say who approved first; and no approval is kept that
came after the review's time limit, whoever finds it."""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator, Iterator
from dataclasses import replace
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

from ops_agents.activities.catalog import load_catalog
from ops_agents.api import engine_reviews, run_story
from ops_agents.api.case_story import feed
from ops_agents.api.deps import Runtime
from ops_agents.api.engine_host import rounds
from ops_agents.api.engine_resume import enqueue_resume
from ops_agents.api.tool_access import WritePolicy
from ops_agents.api.worker import serve
from ops_agents.store.cases import CaseStore
from ops_agents.store.engine import EngineTransactions
from ops_agents.store.reviews import ReviewStore
from ops_agents.store.tenancy import tenant_scope
from ops_engine.definition import parse
from ops_engine.store import DefinitionStore, RunStore, WorkQueue, work
from ops_engine.store.clock import db_now
from ops_engine.store.tables import engine_runs, engine_work
from ops_engine.worker import Worker
from ops_policy import input_hash
from ops_service_kit.errors import Conflict, ServiceUnavailable
from ops_service_kit.ids import new_id
from ops_service_kit.settings import Settings
from ops_store.testing import DATABASES, NO_SQL_SERVER, sql_server_schema
from tests.conftest import SEED
from tests.engine.test_worker import CountingTools, M, drain, worker
from tests.run_rows import write_run

ANA, BEN = "ana@bank.test", "ben@bank.test"

# A held write whose review goes back to its start on every answer but `write`, its time limit included.
FLOW = parse(
    {
        "schemaVersion": 2,
        "id": "held_note",
        "nodes": [
            {"id": "start", "type": "ops.trigger.request", "typeVersion": 1, "parameters": {}},
            {"id": "again", "type": "ops.data.set", "typeVersion": 1, "parameters": {"values": {"asked": "yes"}}},
            {
                "id": "review",
                "type": "ops.flow.humanReview",
                "typeVersion": 1,
                "parameters": {
                    "title": "Write the note",
                    "options": [{"name": "write", "call": {"node": "note"}}, "changes", "reject"],
                    "onTimeout": "expire",
                    "slaHours": 8,
                },
            },
            {
                "id": "note",
                "type": "ops.action.tool",
                "typeVersion": 1,
                "parameters": {
                    "operation": "add_customer_note",
                    "input": {"customerId": "$.input.customerId", "text": "Called back"},
                    "approvedBy": "review",
                },
            },
            {"id": "noted", "type": "ops.flow.end", "typeVersion": 1, "parameters": {"outcome": "noted"}},
        ],
        "connections": [
            {"from": {"node": "start", "port": "payload"}, "to": {"node": "again", "port": "in"}},
            {"from": {"node": "again", "port": "out"}, "to": {"node": "review", "port": "in"}},
            *(
                {"from": {"node": "review", "port": port}, "to": {"node": "again", "port": "in"}}
                for port in ("changes", "reject", "timeout")
            ),
            {"from": {"node": "review", "port": "write"}, "to": {"node": "note", "port": "in"}},
            *(
                {"from": {"node": "note", "port": port}, "to": {"node": "noted", "port": "in"}}
                for port in ("ok", "refused", "error")
            ),
        ],
    }
)


@pytest.fixture(scope="module", params=DATABASES)
def url(request: pytest.FixtureRequest) -> Iterator[str]:
    if request.param == "postgresql":
        yield request.getfixturevalue("database_url")
        return
    with sql_server_schema("agents", os.environ.get("OPS_MSSQL_SERVER"), os.environ.get("MSSQL_SA_PASSWORD")) as u:
        if u is None:
            pytest.skip(NO_SQL_SERVER)
        yield u


@pytest.fixture
async def engine(url: str) -> AsyncIterator[AsyncEngine]:
    e = create_async_engine(url)
    yield e
    await e.dispose()


async def two_people(*_: Any) -> WritePolicy:
    return WritePolicy("write", 2)


def person(email: str) -> Any:
    return replace(M, name=email.partition("@")[0], email=email)


class Case:
    """One run of FLOW in a tenant of its own, worked as the service's worker works it."""

    def __init__(self, db: AsyncEngine) -> None:
        self.db, self.id, self.tenant = db, new_id("wfrun"), f"t-{uuid4().hex[:8]}"
        self.rt = Runtime(settings=Settings(seed_dir=SEED), catalog=load_catalog(SEED), db=db, ports=None)
        self.runs = RunStore(EngineTransactions(db))
        self.worker = Worker(replace(worker(db, CountingTools(), InMemorySaver()).host, review_opened=rounds(db)))

    async def start(self) -> dict[str, Any]:
        await self.queue()
        return await self.go_on()

    async def queue(self) -> None:
        tx = EngineTransactions(self.db)
        with tenant_scope(self.tenant):
            version, _ = await DefinitionStore(tx).publish(
                FLOW.id, name="Note", definition=FLOW.wire(), digest=FLOW.digest(), now="now", by="a@x", stage="live"
            )
            row: dict[str, Any] = {"id": self.id, "team_id": "team_a", "workflow_id": FLOW.id, "version": version}
            row |= {"digest": FLOW.digest(), "run_key": self.id, "mode": "live", "created_by": "a@x"}
            await write_run(tx, row | {"input": {"customerId": "C-1"}})

    async def asked(self, serving: asyncio.Task[None], *, after: dict[str, Any] | None) -> dict[str, Any]:
        """The review as the served worker asks it, once it is not the one in `after`."""
        for _ in range(300):
            if serving.done():
                serving.result()
            with tenant_scope(self.tenant):
                waiting = (await self.runs.get(self.id) or {}).get("waiting")
            if waiting and (after is None or waiting["interruptId"] != after["interruptId"]):
                return waiting
            await asyncio.sleep(0.1)
        raise AssertionError("the worker did not ask within 30 seconds")

    async def go_on(self) -> dict[str, Any]:
        await drain(self.worker)
        with tenant_scope(self.tenant):
            run = await self.runs.get(self.id) or {}
        assert run["status"] == "waiting" and run["waiting"]["node"] == "review", run
        return run["waiting"]

    async def told(self) -> tuple[list[str], list[str]]:
        """What the run's page and the page of a case it belongs to say happened, oldest first."""
        with tenant_scope(self.tenant):
            row = await self.runs.row(self.id)
            assert row is not None
            run, steps = row.model_dump(), run_story.steps_view(await self.runs.step_rows(self.id))
            page = await run_story.story(self.rt, run, steps, scope=None, masking=False)
            opened = await CaseStore(self.db).open(team_id="team_a", priority="high", by="a@x", subject="Note")
            case = await feed(self.rt, opened.case, [run], scope=None)
        return [str(x["text"]) for x in page["lines"]], [str(x["text"]) for x in case["lines"]][::-1]

    async def answered(self, waiting: dict[str, Any]) -> list[str]:
        """Who has answered this round of the review."""
        review = engine_reviews.step_id({"id": self.id}, waiting["payload"])
        with tenant_scope(self.tenant):
            given = await ReviewStore(self.db).answers_of([self.id])
        return [who for who, _ in given.get((self.id, review), [])]

    async def set_limit(self, waiting: dict[str, Any], **values: Any) -> None:
        """Writes `values` on the queued time limit of this round."""
        w = engine_work
        queued = (w.c.run_id == self.id, w.c.kind == "timeout", w.c.status == "queued")
        with tenant_scope(self.tenant):
            async with EngineTransactions(self.db).tenant_tx() as c:
                found = (await c.execute(sa.select(w.c.id, w.c.payload).where(*queued))).all()
                (row,) = [r.id for r in found if r.payload["interruptId"] == waiting["interruptId"]]
                await c.execute(w.update().where(w.c.id == row).values(**values))

    async def approve(self, waiting: dict[str, Any], person: str) -> list[str] | None:
        call = next(o["call"] for o in waiting["payload"]["options"] if o.get("call"))
        with tenant_scope(self.tenant):
            return await ReviewStore(self.db).approve(
                self.id,
                call["step"],
                person,
                input_hash(call["input"]),
                needed=2,
                team_id="team_a",
                review=engine_reviews.step_id({"id": self.id}, waiting["payload"]),
            )


@pytest.mark.parametrize("answer", ["reject", "changes", "timeout"])
async def test_each_round_of_a_review_counts_its_own_approvals(engine: AsyncEngine, answer: str) -> None:
    case = Case(engine)
    first = await case.start()
    assert await case.approve(first, ANA) == [ANA]
    assert await case.approve(first, BEN) == [ANA, BEN]
    decision = "timeout" if answer == "timeout" else "rejected" if answer == "reject" else "approved"
    with tenant_scope(case.tenant):
        await enqueue_resume(engine, case.id, first, {"decision": decision, "option": answer, "by": "m@x"})
    second = await case.go_on()
    assert second["interruptId"] != first["interruptId"], "the review was not asked again"
    assert await case.approve(second, BEN) == [BEN]
    assert await case.approve(second, ANA) == [BEN, ANA]


@pytest.mark.parametrize("opened", ["with-its-time", "without-its-time"])
async def test_a_decision_counts_the_approvals_of_its_own_round(
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch, opened: str
) -> None:
    monkeypatch.setattr(engine_reviews, "policy_of", two_people)
    case = Case(engine)
    case.worker = Worker(replace(case.worker.host, review_opened=None))
    first = await case.start()
    assert await case.approve(first, ANA) == [ANA]
    assert await case.approve(first, BEN) == [ANA, BEN]
    with tenant_scope(case.tenant):
        await enqueue_resume(engine, case.id, first, {"decision": "rejected", "option": "reject", "by": "m@x"})
    second = await case.go_on()
    if opened == "without-its-time":
        payload = {k: v for k, v in second["payload"].items() if k != "openedAt"}
        with tenant_scope(case.tenant):
            await case.runs.update(case.id, waiting=second | {"payload": payload})
    with tenant_scope(case.tenant):
        one = await engine_reviews.decide(case.rt, person(ANA), case.id, decision="write", reason=None)
        assert one["status"] == "in_review", one
        both = await engine_reviews.decide(case.rt, person(BEN), case.id, decision="write", reason=None)
    assert both["status"] == "approved", both


async def test_the_services_worker_opens_each_round_with_no_approvals_and_keeps_none_given_too_late(
    engine: AsyncEngine, url: str
) -> None:
    case, stop = Case(engine), asyncio.Event()
    serving = asyncio.create_task(serve(Settings(database_url=url, seed_dir=SEED), stop))
    try:
        await case.queue()
        first = await case.asked(serving, after=None)
        assert await case.approve(first, ANA) == [ANA]
        with tenant_scope(case.tenant):
            await enqueue_resume(engine, case.id, first, {"decision": "rejected", "option": "reject", "by": "m@x"})
        second = await case.asked(serving, after=first)
        step = next(o["call"]["step"] for o in second["payload"]["options"] if o.get("call"))
        with tenant_scope(case.tenant):
            assert await ReviewStore(engine).approvers(case.id, step) == []
        # Two approve, and the second's decision is queued after the limit by a process that stops right there.
        assert await case.approve(second, ANA) == [ANA]
        assert await case.approve(second, BEN) == [ANA, BEN]
        limit = {"interruptId": second["interruptId"], "resume": {"decision": "timeout"}, "due": 0.0}
        await case.set_limit(second, payload=limit)
        call = next(o["call"] for o in second["payload"]["options"] if o.get("call"))
        late = {"decision": "approved", "option": "write", "by": BEN, "call": call}
        row = {"resume": late, "payload": second["payload"], "interruptId": second["interruptId"]}
        with tenant_scope(case.tenant):
            queue = WorkQueue(EngineTransactions(engine), owner="api", ttl=60)
            await queue.enqueue(case.id, "resume", f"late:{case.id}", row)
        await case.set_limit(second, available_at=0)
        await case.asked(serving, after=second)
        assert await case.answered(second) == [ANA]
    finally:
        stop.set()
        await asyncio.wait_for(serving, 30)


async def test_a_round_found_again_by_a_retry_keeps_its_approvals(engine: AsyncEngine) -> None:
    case = Case(engine)
    first = await case.start()
    assert await case.approve(first, ANA) == [ANA]
    with tenant_scope(case.tenant):
        async with EngineTransactions(engine).tenant_tx() as c:
            await c.execute(engine_runs.update().where(engine_runs.c.id == case.id).values(status="stuck"))
            await c.execute(engine_work.update().where(engine_work.c.run_id == case.id).values(status="done"))
        await WorkQueue(EngineTransactions(engine), owner="retry", ttl=0).enqueue(case.id, "retry", f"again:{case.id}")
    again = await case.go_on()
    assert again["interruptId"] == first["interruptId"], again
    assert await case.approve(again, BEN) == [ANA, BEN]


async def test_the_last_approver_can_approve_again_when_the_decision_was_not_queued(
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def away(*_: Any) -> Any:
        raise ServiceUnavailable("The database did not answer.")

    case = Case(engine)
    await case.start()
    rt, other = case.rt, person(ANA)
    monkeypatch.setattr(engine_reviews, "policy_of", two_people)
    queue = engine_reviews.enqueue_resume
    with tenant_scope(case.tenant):
        await engine_reviews.decide(rt, M, case.id, decision="write", reason=None)
    for page in await case.told():
        assert f"{M.email} chose Write, another approval needed: Write the note" in page, page
    with tenant_scope(case.tenant):
        monkeypatch.setattr(engine_reviews, "enqueue_resume", away)
        with pytest.raises(ServiceUnavailable):
            await engine_reviews.decide(rt, other, case.id, decision="write", reason=None)
    for page in await case.told():
        assert f"{ANA} chose Write, but it was not sent: Write the note" in page, page
    with tenant_scope(case.tenant):
        monkeypatch.setattr(engine_reviews, "enqueue_resume", queue)
        review = await engine_reviews.decide(rt, other, case.id, decision="write", reason=None)
    assert review["status"] == "approved", review


async def test_an_approval_after_the_time_limit_is_refused_and_not_kept(
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(engine_reviews, "policy_of", two_people)
    case = Case(engine)
    waiting = await case.start()
    step = next(o["call"]["step"] for o in waiting["payload"]["options"] if o.get("call"))
    limit = {"interruptId": waiting["interruptId"], "resume": {"decision": "timeout"}, "due": 0.0}
    await case.set_limit(waiting, available_at=0, payload=limit)
    with tenant_scope(case.tenant):
        with pytest.raises(Conflict) as refused:
            await engine_reviews.decide(case.rt, person(ANA), case.id, decision="write", reason=None)
        assert refused.value.code == "run_not_waiting"
        assert await ReviewStore(engine).approvers(case.id, step) == []


async def test_an_approval_queued_as_the_time_limit_falls_due_is_taken_back(
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(engine_reviews, "policy_of", two_people)
    case = Case(engine)
    waiting = await case.start()
    enqueue = WorkQueue.enqueue

    def past_the_limit(conn: AsyncConnection) -> Any:
        return db_now(conn) + 9 * 3600  # the review's limit is eight hours

    async def enqueue_late(*args: Any, **more: Any) -> tuple[dict[str, Any], bool]:
        with monkeypatch.context() as clock:
            clock.setattr(work, "db_now", past_the_limit)
            return await enqueue(*args, **more)

    with tenant_scope(case.tenant):
        one = await engine_reviews.decide(case.rt, person(ANA), case.id, decision="write", reason=None)
        assert one["status"] == "in_review", one
        # The same decision sent again finds the row the first one left taken back.
        for writes in (enqueue_late, enqueue):
            monkeypatch.setattr(WorkQueue, "enqueue", writes)
            with pytest.raises(Conflict) as refused:
                await engine_reviews.decide(case.rt, person(BEN), case.id, decision="write", reason=None)
            assert refused.value.code == "run_not_waiting"
        assert not [w for w in await case.runs.work(case.id) if w["kind"] == "resume"]
    assert await case.answered(waiting) == [ANA]
