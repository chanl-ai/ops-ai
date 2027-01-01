"""A decision on a change a helper agent asked for, made in the chat that asked the helper, by failure mode: the
reviews, Overview, the review itself, the chat's card or Activity do not load or say something else than was decided,
also for a decision kept in the short form that names only the helper's thread; the same decision again records or
sends it twice, or a different one passes, or it lets the chat go on while its helper still works; a chat whose helper
ended while its own turn was cut off waits for ever, also when the helper waited more than once or was stopped, or
goes on though it was stopped itself; two people who decide at once leave two decisions; and a change two people
approve does not say in the chat, its card or its task who approved it so far, tells someone who may not open the
helper's steps why, or holds a database connection while its policy is asked. On PostgreSQL and SQL Server."""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Iterator
from contextlib import suppress
from contextvars import Context
from typing import Any, cast

import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Request, Response
from sqlalchemy.ext.asyncio import create_async_engine

from ops_agent_kernel.testing import Reply, ToolCall, last_user_text, tool_names
from ops_agents.api import hitl_facade, tool_access
from ops_agents.api.runs import config, execute, graph_store, pending, resolve
from ops_agents.api.sweeper import sweep_once
from ops_agents.api.tool_access import WritePolicy
from ops_agents.api.turn_stop import request_stop
from ops_agents.store.leases import db_now, thread_leases
from ops_agents.store.reviews import ReviewStore, review_decisions
from ops_service_kit.http import Json
from ops_store.testing import DATABASES, NO_SQL_SERVER, held_by_request, sql_server_schema
from tests import conftest
from tests.api.test_action_roles import REVIEWER
from tests.api.test_handed_on_kind import (
    HELPER,
    WRITTEN,
    Office,
    children,
    live_or_test_chat,
)
from tests.api.test_team_default_agent import ask, say
from tests.api.test_whom_a_tool_call_acts_for import ANA, CALLS, SECOND_REVIEWER, WRITE
from tests.conftest import emptied, plan_first_refused
from tests.engine.test_lifecycle_rights import ADMIN, VIEWER, person

TWO_PAPERS = "Please ask for both papers of C-1042."
WHY = "The customer sent it last week. " * 20
MAYA = "maya@harborpine.example"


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
async def office(url: str) -> AsyncIterator[Office]:
    """SQL Server is not emptied between the cases, so each reads only the threads it made."""
    engine = create_async_engine(url)
    try:
        if engine.dialect.name == "postgresql":
            await emptied(engine)
        yield Office(engine, url)
    finally:
        await engine.dispose()


async def _asked(c: AsyncClient) -> str:
    """A chat that waits on a change its helper asked for."""
    thread = await live_or_test_chat(c, "live")
    await say(c, thread, ask(HELPER, WRITE), ADMIN)
    return thread


async def _decide(
    c: AsyncClient, thread: str, who: dict[str, str], decision: str, reason: str | None = None
) -> Response:
    """Decides the step the review's page shows, named as the page names it."""
    shown = (await _data(c, f"/reviews/{thread}"))["approvalId"]
    body = {"decision": decision, "reason": reason, "approvalId": shown}
    return await c.post(f"/reviews/{thread}/decision", json=body, headers=who)


async def _data(c: AsyncClient, path: str, who: dict[str, str] = REVIEWER, **params: Any) -> Any:
    res = await c.get(path, params=params, headers=who)
    assert res.status_code == 200, f"{path}: {res.text}"
    return res.json()["data"]


async def _card(c: AsyncClient, thread: str) -> Any:
    messages: list[Any] = (await _data(c, f"/v1/chat/threads/{thread}", ADMIN))["messages"]
    widgets: list[Any] = [w for m in messages for w in cast(list[Any], m.get("widgets") or [])]
    [card] = [w for w in widgets if w["kind"] == "approval"]
    return card


async def _said_everywhere(c: AsyncClient, thread: str) -> dict[str, tuple[Any, ...]]:
    """What each page that shows the chat's one decided review says of it."""
    said: dict[str, tuple[Any, ...]] = {}
    for view in ("resolved", "all"):
        page = await _data(c, "/reviews", view=view, search=thread)
        [row] = [r for r in page["data"] if r["id"] == thread]
        assert row["title"] and row["createdAt"], row
        said[view] = (row["status"], row["decidedBy"], row["decisionReason"])
    assert [r for r in (await _data(c, "/reviews", view="open"))["data"] if r["id"] == thread] == []
    await _data(c, "/v1/overview")
    one = await _data(c, f"/reviews/{thread}")
    said["review"] = (one["status"], one["decidedBy"], one["decisionReason"])
    card = await _card(c, thread)
    said["card"] = (card["state"], card["decidedBy"], card["reason"])
    rows = (await _data(c, "/v1/activity", ADMIN, kind="decision"))["data"]
    [told] = {(r["outcome"], r["actor"]["id"]) for r in rows if r["ref"]["id"] == thread}
    said["activity"] = (*told, said["review"][2])
    return said


async def _open(app: FastAPI, thread: str) -> bool:
    _, graph = await resolve(app.state.runtime, thread)
    return bool(pending(await graph.aget_state(config(thread))))


@pytest.mark.parametrize("kept", ["whole", "short"])
@pytest.mark.parametrize("decision", ["approved", "rejected"])
async def test_a_decided_helpers_change_shows_as_decided_everywhere(
    office: Office,
    decision: str,
    kept: str,
) -> None:
    async with office.open() as (app, c):
        thread = await _asked(c)
        decided = await _decide(c, thread, REVIEWER, decision, WHY)
        assert decided.status_code == 200 and decided.json()["data"]["status"] == decision, decided.text
        assert not await _open(app, thread), "the asking turn goes on with the helper's answer"
        if kept == "short":
            [helper] = await children(app, thread)
            short = {"resume": {"decision": "approved"}, "helperThreadId": helper.id}
            row = review_decisions.update().where(review_decisions.c.thread_id == thread)
            async with office.engine.begin() as conn:
                await conn.execute(row.values(decision="approved", reason=None, review=short))
        said = await _said_everywhere(c, thread)
        assert said == dict.fromkeys(said, (decision, MAYA, WHY)), said
        # The answer was lost and the person sends it again; then somebody else sends the other one.
        sent = list(office.tools.kinds)
        assert [w for w, _ in sent].count(WRITTEN) == (decision == "approved")
        again = await _decide(c, thread, REVIEWER, decision, WHY)
        assert again.status_code == 200 and again.json()["data"]["status"] == decision, again.text
        other = "rejected" if decision == "approved" else "approved"
        late = await _decide(c, thread, SECOND_REVIEWER, other, "No.")
        assert late.status_code == 409 and late.json()["error"]["code"] == "already_decided", late.text
        refused = await _decide(c, thread, VIEWER, decision, WHY)
        assert refused.status_code == 403, refused.text
        assert office.tools.kinds == sent and await _said_everywhere(c, thread) == said


@pytest.mark.parametrize(
    "cut",
    [
        "as the helper goes on",
        "as a stopped helper goes on",
        "once the helper has ended",
        "as the chat goes on",
        "as a stopped chat goes on",
    ],
)
async def test_a_chat_cut_off_after_its_helpers_decision_goes_on(
    office: Office,
    cut: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    left: list[AsyncGenerator[Any]] = []

    async def dies_midway(*args: Any, **more: Any) -> AsyncIterator[Any]:
        """The process ends after the helper's first step: its lease and its checkpoint stay."""
        left.append(execute(*args, **more))
        async for e in left[0]:
            yield e
            if e["event"] == "node_end":
                raise ProcessLookupError

    async def not_reached(*_: Any) -> None:
        return None

    record = ReviewStore.record_decision

    async def dies_after_the_copy(self: ReviewStore, thread_id: str, *args: Any, **more: Any) -> bool:
        kept = await record(self, thread_id, *args, **more)
        if thread_id == thread:
            raise ProcessLookupError
        return kept

    async with office.open() as (app, c):
        thread = await _asked(c)
        [helper] = await children(app, thread)
        with monkeypatch.context() as dying:
            if cut in ("as the helper goes on", "as a stopped helper goes on"):
                dying.setattr(hitl_facade, "execute", dies_midway)
            elif cut != "once the helper has ended":
                dying.setattr(ReviewStore, "record_decision", dies_after_the_copy)
            else:
                dying.setattr(hitl_facade, "_carry_up", not_reached)
            with suppress(ProcessLookupError):
                await _decide(c, thread, REVIEWER, "approved")
        assert await _open(app, thread), "the asking turn was cut off"
    async with office.open() as (app, c):
        if cut.startswith("as"):
            async with office.engine.begin() as conn:
                held = thread_leases.c.released_at.is_(None), thread_leases.c.thread_id.in_([helper.id, thread])
                lease = thread_leases.update().where(*held).values(expires_at=db_now(office.engine) - 1)
                [dead] = (await conn.execute(sa.select(thread_leases.c.run_id).where(*held))).scalars()
                assert (await conn.execute(lease)).rowcount == 1, "nothing is left that says the turn was cut off"
            if cut == "as a stopped chat goes on":
                await request_stop(graph_store(app.state.runtime), thread, dead, "priya")
                await sweep_once(app.state.runtime)
                assert not await _open(app, thread), "a stopped turn waits on a card that is decided"
                messages = (await _data(c, f"/v1/chat/threads/{thread}", ADMIN))["messages"]
                assert (messages[-1]["stopped"], len(messages)) == (True, 3), messages[-1]
                assert (await _card(c, thread))["state"] == "approved"
                await say(c, thread, "Thank you.", ADMIN)
                return
            if cut == "as a stopped helper goes on":
                await request_stop(graph_store(app.state.runtime), helper.id, dead, "priya")
            await sweep_once(app.state.runtime)
        else:
            # No run was cut off, so nothing takes the chat up by itself: it still asks, and the same answer moves it.
            open_now = (await _data(c, "/reviews", view="open"))["data"]
            assert [(r["status"], r["canDecide"]) for r in open_now if r["id"] == thread] == [("pending", True)]
            assert (await _card(c, thread))["state"] == "pending"
            again = await _decide(c, thread, REVIEWER, "approved")
            assert again.status_code == 200, again.text
        assert not await _open(app, thread), "the asking turn still waits for a helper that has ended"
        sent = [w for w, _ in office.tools.kinds].count(WRITTEN)
        # A stopped helper may not have come to its change; it is never sent twice.
        assert sent == 1 or (sent == 0 and cut == "as a stopped helper goes on"), office.tools.kinds
        said = await _said_everywhere(c, thread)
        assert said == dict.fromkeys(said, ("approved", MAYA, None)), said
    for run in left:
        with suppress(Exception):
            await run.aclose()


async def test_a_chat_whose_helper_waited_twice_goes_on_with_the_last_decision_sent_again(
    office: Office, monkeypatch: pytest.MonkeyPatch
) -> None:
    papers = iter(["proof of address", "proof of income"])
    scripted = conftest.scripted

    def asks_for_two(messages: list[Json], tools: list[Json]) -> Any:
        """The helper asks for one paper, and for the next once the first is approved."""
        changes = "request_document" in tool_names(tools) and last_user_text(messages) == TWO_PAPERS
        if not changes or plan_first_refused(messages) or (paper := next(papers, None)) is None:
            return scripted(messages, tools)
        return Reply(tool_calls=[ToolCall("request_document", {"customerId": "C-1042", "document": paper})])

    async def not_reached(*_: Any) -> None:
        return None

    monkeypatch.setattr(conftest, "scripted", asks_for_two)
    async with office.open() as (app, c):
        thread = await live_or_test_chat(c, "live")
        await say(c, thread, ask(HELPER, TWO_PAPERS), ADMIN)
        assert (await _decide(c, thread, REVIEWER, "approved")).status_code == 200
        assert [w for w, _ in office.tools.kinds].count(WRITTEN) == 1 and await _open(app, thread)
        with monkeypatch.context() as dying:
            dying.setattr(hitl_facade, "_carry_up", not_reached)
            await _decide(c, thread, REVIEWER, "approved")
        assert await _open(app, thread), "the asking turn was cut off"
    async with office.open() as (app, c):
        card = await _card(c, thread)
        assert card["approvalId"] == (await _data(c, f"/reviews/{thread}"))["approvalId"]
        again = await _decide(c, thread, REVIEWER, "approved")
        assert again.status_code == 200, again.text
        assert not await _open(app, thread), "the asking turn still waits for a helper that has ended"
        assert [w for w, _ in office.tools.kinds].count(WRITTEN) == 2, office.tools.kinds


async def test_two_people_who_decide_a_helpers_change_at_once_leave_one_decision(
    office: Office,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    both, record = asyncio.Barrier(2), ReviewStore.record_decision
    first: list[str] = []

    async def together(self: ReviewStore, thread_id: str, *args: Any, **more: Any) -> bool:
        if len(first) < 2:
            first.append(thread_id)
            await asyncio.wait_for(both.wait(), 20)
        return await record(self, thread_id, *args, **more)

    async with office.open() as (app, c):
        thread = await _asked(c)
        monkeypatch.setattr(ReviewStore, "record_decision", together)
        yes, no = await asyncio.gather(
            _decide(c, thread, REVIEWER, "approved"), _decide(c, thread, SECOND_REVIEWER, "rejected", WHY)
        )
        assert sorted((yes.status_code, no.status_code)) == [200, 409], (yes.text, no.text)
        stands = ("approved", MAYA, None) if yes.status_code == 200 else ("rejected", ANA, WHY)
        said = await _said_everywhere(c, thread)
        assert said == dict.fromkeys(said, stands), said
        assert not await _open(app, thread)
        assert [w for w, _ in office.tools.kinds].count(WRITTEN) == (yes.status_code == 200)


async def test_a_decision_sent_again_while_the_helper_works_leaves_the_chat_waiting(office: Office) -> None:
    again: list[Response] = []
    waits: list[bool] = []
    chat = ""

    async with office.open() as (app, c):

        async def sent_again(request: Request) -> Response:
            """The app takes a while with the change, and the page that shows the chat as waiting sends it again."""
            if request.url.path == CALLS and not again:
                repeat = _decide(c, chat, REVIEWER, "approved")
                again.append(await asyncio.create_task(repeat, context=Context()))
                waits.append(await _open(app, chat))
            return office.tools.handler(request)

        office.held = sent_again
        chat = await _asked(c)
        decided = await _decide(c, chat, REVIEWER, "approved")
        assert (decided.status_code, [r.status_code for r in again]) == (200, [200]), decided.text
        assert waits == [True], "the chat went on before its helper had an answer"
        assert not await _open(app, chat)
        messages: list[Any] = (await _data(c, f"/v1/chat/threads/{chat}", ADMIN))["messages"]
        outputs = [t["output"] for m in messages for t in cast(list[Any], m.get("toolCalls") or [])]
        assert outputs[-1]["status"] == "answered" and outputs[-1]["answer"], outputs
        assert [w for w, _ in office.tools.kinds].count(WRITTEN) == 1


async def test_a_change_two_people_approve_says_in_the_chat_who_did(
    office: Office, monkeypatch: pytest.MonkeyPatch
) -> None:
    watch: list[Callable[[], int]] = []
    held: list[int] = []

    async def two_for_the_change(_: Any, tool: str) -> WritePolicy:
        held.extend(holds() for holds in watch)
        return WritePolicy("write", 2 if tool == WRITTEN else 1)

    monkeypatch.setattr(tool_access, "_policy_of", two_for_the_change)
    unseeing = person("noor", "team_ops", "reviewer", unticked=(("agents", "view"),))
    async with office.open() as (app, c):
        thread = await _asked(c)

        async def counts(who: dict[str, str]) -> list[Any]:
            rows = (await _data(c, "/reviews", who, view="open"))["data"]
            tasks = [await _data(c, f"/reviews/{thread}", who), *(r for r in rows if r["id"] == thread)]
            assert len(tasks) == 2
            return [(t["approvals"], t["approvalsNeeded"], t["viewerApproved"]) for t in tasks]

        with held_by_request(ASGITransport) as holding:
            watch.append(holding)
            assert await counts(SECOND_REVIEWER) == [([], 2, False)] * 2
            watch.clear()
        assert held and set(held) == {0}, held
        first = await _decide(c, thread, REVIEWER, "approved", "The branch has the original.")
        assert first.status_code == 200 and await _open(app, thread), first.text
        assert await counts(REVIEWER) == [([MAYA], 2, True)] * 2
        assert await counts(SECOND_REVIEWER) == [([MAYA], 2, False)] * 2
        card = await _card(c, thread)
        assert (card["state"], card["waitingOn"]) == ("awaiting_second", "a second approver"), card
        for who, reads_why in ((SECOND_REVIEWER, True), (unseeing, False)):
            said = str(await _data(c, f"/reviews/{thread}", who))
            assert f"{MAYA} approved." in said, said
            assert ("The branch has the original." in said) is reads_why, said
        assert (await _decide(c, thread, SECOND_REVIEWER, "approved")).status_code == 200
        assert not await _open(app, thread)
        done = await _data(c, f"/reviews/{thread}")
        assert (done["approvals"], done["approvalsNeeded"]) == ([MAYA, ANA], 2), done
        assert (await _card(c, thread))["state"] == "approved"
        assert [w for w, _ in office.tools.kinds].count(WRITTEN) == 1
