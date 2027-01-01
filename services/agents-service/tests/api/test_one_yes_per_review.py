"""A review that two people approve, through the decision route: each person has one answer, their newest; the same
answer counts together, and the page shows that count and what was answered so far; what was sent stays as it was
approved; an answer that was not sent can be given again or changed; each asking starts with no approvals; typed
values go on with the call."""

from __future__ import annotations

import json
from typing import Any, cast
from uuid import uuid4

import pytest

from ops_agents.api import engine_reviews, hitl_facade
from ops_agents.api.engine_host import rounds
from ops_agents.api.routers import reviews as review_routes
from ops_agents.api.tool_access import WritePolicy
from ops_agents.store.engine import EngineTransactions
from ops_agents.store.reviews import ReviewStore
from ops_agents.store.tenancy import tenant_scope
from ops_engine.store import RunStore
from ops_policy import input_hash
from ops_service_kit.errors import Forbidden, ServiceUnavailable
from ops_service_kit.http import Json
from tests.api.test_case_page import _waiting_with, data, typed_case  # pyright: ignore[reportPrivateUsage]
from tests.api.test_levy import Stack as Levy
from tests.api.test_levy import stack as levy  # noqa: F401  # pyright: ignore[reportUnusedImport]
from tests.api.test_team_default_agent import Stack, stack  # noqa: F401  # pyright: ignore[reportUnusedImport]
from tests.engine.test_lifecycle_rights import BUILDER, TENANT, person

LENA, PRIYA = "lena@harborpine.example", "priya@harborpine.example"
INTERNAL = "answersSoFar"


def hold(step: str, amount: float) -> Json:
    return {"tool": "place_hold", "step": step, "input": {"account_id": "CHQ-2219", "amount": amount}}


A, B = hold("hold_a", 3250), hold("hold_b", 500)
AMOUNT: Json = {"name": "amount", "type": "number"}
TWO_CALLS: Json = {"options": [{"name": "a", "call": A}, {"name": "b", "call": B, "inputs": [AMOUNT]}]}


async def two_people(*_: Any) -> WritePolicy:
    """Every write needs two people, and no second sign-in."""
    return WritePolicy("write", 2)


class Review:
    """A case's run that waits on one step, answered by two people who may both decide it."""

    def __init__(self, s: Stack, case: str, run: str) -> None:
        self.client, self.db, self.case, self.run = s[0], s[1].db, case, run

    async def answer(self, who: str, decision: str, **more: Any) -> Any:
        body = {"decision": decision, "reason": "Checked", **more}
        return await self.client.post(f"/reviews/{self.run}/decision", json=body, headers=_as(who))

    async def counted(self, who: str, decision: str, **more: Any) -> tuple[str, list[str]]:
        review = data(await self.answer(who, decision, **more))
        assert INTERNAL not in review, review
        return review["status"], review["approvals"]

    async def refused(self, who: str, decision: str, **more: Any) -> None:
        late = await self.answer(who, decision, **more)
        assert (late.status_code, late.json()["error"]["code"]) == (409, "already_decided"), late.text

    async def seen(self, who: str, role: str = "approver") -> dict[str, Any]:
        review = data(await self.client.get(f"/reviews/{self.run}", headers=_as(who, role)))
        assert INTERNAL not in review, review
        return review

    async def sent(self) -> list[Json]:
        """What the run goes on with: nothing while the review waits."""
        with tenant_scope(TENANT):
            work = await RunStore(EngineTransactions(self.db)).work(self.run)
        return [cast(Json, w["payload"]["resume"]) for w in work if w["kind"] == "resume"]


def _as(who: str, role: str = "approver") -> dict[str, str]:
    return person(who.partition("@")[0], "team_ops", role)


async def _asked(s: Stack, step: Json) -> Review:
    case = await typed_case(s)
    return Review(s, case, await _waiting_with(s, case, f"one_yes_{uuid4().hex[:8]}", {"title": "Decide it", **step}))


@pytest.fixture(autouse=True)
def every_write_needs_two(monkeypatch: pytest.MonkeyPatch) -> None:
    for module in (engine_reviews, hitl_facade, review_routes):
        monkeypatch.setattr(module, "policy_of", two_people)


async def test_a_person_who_takes_another_choice_no_longer_counts_for_the_first(stack: Stack) -> None:  # noqa: F811
    review = await _asked(stack, TWO_CALLS)
    assert await review.counted(LENA, "a") == ("in_review", [LENA])
    assert await review.counted(LENA, "b") == ("in_review", [LENA])
    assert await review.counted(PRIYA, "a") == ("in_review", [LENA])
    assert await review.sent() == []
    page = data(await review.client.get(f"/v1/cases/{review.case}", headers=_as(PRIYA)))
    assert [(a["approvalsGiven"], a["approvalsNeeded"]) for a in page["actions"]] == [(1, 2)], page["actions"]
    assert INTERNAL not in json.dumps(page)
    assert await review.counted(LENA, "a") == ("approved", [PRIYA, LENA])
    [sent] = await review.sent()
    assert (sent["option"], sent["call"]) == ("a", A), sent
    assert cast(Json, sent["approval"])["approvers"] == [PRIYA, LENA], sent


SAME = hold("the_hold", 3250)
NAMED: list[Any] = [{"key": "account_number", "label": "Paid from"}]
READ: Json = {
    "call": SAME,
    "draft": {"read": {"fileId": "fil_1", "schema": NAMED, "records": [{"values": {"account_number": "CHQ-1"}}]}},
    "editable": {"field": "records", "value": [{"values": {"account_number": "CHQ-1"}}]},
}
RECORDS: dict[str, Any] = {"edited": [{"values": {"account_number": "CHQ-7777"}}]}
# A step, what Lena answers, what Priya answers first, and what the page says of that answer.
DIFFERENT: dict[str, tuple[Json, tuple[str, Any], tuple[str, Any], str]] = {
    "choices that send the same call": (
        {"options": [{"name": "close", "call": SAME}, {"name": "escalate", "call": SAME}]},
        ("close", {}),
        ("escalate", {}),
        "Close",
    ),
    "amounts": (TWO_CALLS, ("b", {"inputs": {"amount": 30}}), ("b", {"inputs": {"amount": 40}}), "Amount 30"),
    "corrections": (READ, ("approved", {"inputs": RECORDS}), ("approved", {}), "Paid from CHQ-7777"),
}


@pytest.mark.parametrize("differ", DIFFERENT)
async def test_two_people_count_together_only_for_the_same_answer(stack: Stack, differ: str) -> None:  # noqa: F811
    """The second person reads what the first one answered, and an answer that comes after the decision is refused
    unless it is the one that was sent."""
    step, (first, more), (second, other), told = DIFFERENT[differ]
    review = await _asked(stack, step)
    assert await review.counted(LENA, first, **{"reason": "Seen the letter", **more}) == (
        "in_review",
        [LENA],
    )
    shown = await review.seen(PRIYA)
    # A step that only lists choices has no task to say it in; its reasons are on the page too.
    regions: list[Any] = shown["task"]["regions"] if "task" in shown else []
    [why] = [r["data"]["why"] for r in regions if r["region"] == "why_source"] or [" ".join(shown["reasoning"])]
    assert LENA in why and told in why and "Seen the letter" in why, why
    masked = json.dumps(await review.seen("sam@harborpine.example", role="viewer"))
    assert "Seen the letter" in masked and "CHQ-7777" not in masked, masked
    assert await review.counted(PRIYA, second, **other) == ("in_review", [LENA])
    assert await review.sent() == []
    shown = await review.seen(PRIYA)
    # The page keeps Approve open for her, so she can still give Lena's answer.
    assert (shown["approvals"], shown["approvalsNeeded"], shown["viewerApproved"]) == ([LENA], 2, False), shown
    # The console sends one amount by its short name too.
    same = {"amount": 30} if differ == "amounts" else more
    assert await review.counted(PRIYA, first, **same) == ("approved", [LENA, PRIYA])
    [sent] = await review.sent()
    assert sent.get("edited") == (RECORDS["edited"] if differ == "corrections" else None), sent
    await review.refused(LENA, second, **other)
    assert await review.counted(LENA, first, **more) == ("approved", [LENA, PRIYA])


NOTE: Json = {"name": "note", "type": "string"}
# A step, and an answer that says what the answer with nothing typed says.
SAME_ANSWER: dict[str, tuple[Json, str, Json]] = {
    "a correction that changes nothing": (READ, "approved", {"edited": [{"values": {"account_number": "CHQ-1"}}]}),
    "an optional text left empty": ({"options": [{"name": "b", "call": B, "inputs": [NOTE]}]}, "b", {"note": ""}),
}


@pytest.mark.parametrize("typed", SAME_ANSWER)
async def test_an_answer_that_changes_nothing_counts_with_one_that_leaves_it_out(stack: Stack, typed: str) -> None:  # noqa: F811
    step, decision, inputs = SAME_ANSWER[typed]
    review = await _asked(stack, step)
    assert await review.counted(LENA, decision) == ("in_review", [LENA])
    if "edited" in inputs:
        # A record with more than its values says something the first answer does not.
        more = {"edited": [{"values": {"account_number": "CHQ-1"}, "page": 9}]}
        assert await review.counted(PRIYA, decision, inputs=more) == ("in_review", [LENA])
    assert await review.counted(PRIYA, decision, inputs=inputs) == ("approved", [LENA, PRIYA])


def _reads_as_not_sent(shown: dict[str, Any], given: dict[str, str]) -> None:
    """The page names what each person in `given` chose, and that it waits to be sent and not for another person."""
    why = " ".join(shown["reasoning"])
    assert all(f"{who} chose {choice}" in why for who, choice in given.items()), why
    assert "has not been sent" in why and "not saved" not in why and "Another person" not in why, why
    assert shown["approvals"] == list(given), shown


@pytest.mark.parametrize("needed", [1, 2])
async def test_an_answer_that_was_not_queued_can_be_changed(
    stack: Stack,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    needed: int,
) -> None:
    async def people(*_: Any) -> WritePolicy:
        return WritePolicy("write", needed)

    async def away(*_: Any) -> Any:
        raise ServiceUnavailable("The database did not answer.")

    for module in (engine_reviews, hitl_facade, review_routes):
        monkeypatch.setattr(module, "policy_of", people)
    review = await _asked(stack, TWO_CALLS)
    if needed == 2:
        await review.counted(LENA, "a")
    with monkeypatch.context() as m:
        m.setattr(engine_reviews, "enqueue_resume", away)
        lost = await review.answer(PRIYA, "a")
    assert lost.status_code == 503, lost.text
    _reads_as_not_sent(await review.seen(PRIYA), dict.fromkeys([LENA, PRIYA][-needed:], "A"))
    if needed == 2:
        assert await review.counted(PRIYA, "b") == ("in_review", [LENA])
        assert await review.counted(LENA, "b") == ("approved", [PRIYA, LENA])
    else:
        assert await review.counted(PRIYA, "b") == ("approved", [PRIYA])
    [sent] = await review.sent()
    assert sent["call"] == B, sent


async def test_an_answer_given_while_the_last_one_is_recorded_leaves_what_was_sent(
    stack: Stack,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Lena changes the amount after reading the review as open, while Priya's answer completes it."""
    review = await _asked(stack, TWO_CALLS)
    await review.counted(LENA, "b", amount=30)
    completed: list[Any] = []

    async def completed_first(*_: Any) -> WritePolicy:
        if not completed:
            completed.append(None)
            completed[0] = await review.answer(PRIYA, "b", amount=30)
        return WritePolicy("write", 2)

    monkeypatch.setattr(engine_reviews, "policy_of", completed_first)
    late = await review.answer(LENA, "b", amount=40)
    assert data(completed[0])["status"] == "approved", completed[0].text
    [sent] = await review.sent()
    call = cast(Json, sent["call"])
    with tenant_scope(TENANT):
        kept = await ReviewStore(review.db).approvals_of_input(review.run, str(call["step"]), input_hash(call["input"]))
    assert {who for who, _ in kept} == {LENA, PRIYA}, kept
    assert (late.status_code, late.json()["error"]["code"]) == (409, "already_decided"), late.text


async def test_a_review_asked_again_starts_with_no_approvals_on_any_choice(stack: Stack) -> None:  # noqa: F811
    """A step with a call of its own beside a choice that has another: both start over."""
    step: Json = {"call": A, "options": [{"name": "b", "call": B}, {"name": "approve"}, {"name": "reject"}]}
    for taken in ("approve", "b"):
        review = await _asked(stack, step)
        await review.counted(LENA, taken)
        with tenant_scope(TENANT):
            row = await RunStore(EngineTransactions(review.db)).row(review.run)
            assert row is not None
            await rounds(review.db)(row, cast(Json, cast(Json, row.waiting)["payload"]), "2099-01-01T00:00:00+00:00")
            assert await ReviewStore(review.db).approvals_by_step(review.run) == {}, taken
        assert (await review.seen(LENA))["approvals"] == [], taken


async def test_values_typed_beside_a_steps_own_call_go_on_with_it(stack: Stack) -> None:  # noqa: F811
    """A task type may ask for values of its own: they go to the workflow with the call the step sends, and two people
    who typed different ones do not agree."""
    c, kind = stack[0], f"sent_on_{uuid4().hex[:8]}"
    asks: Json = {"name": "assignee", "label": "Send to", "type": "string", "format": "person", "required": False}
    action: Json = {"label": "Approve", "consequence": "It goes on.", "reason": "optional", "tone": "primary"}
    approve: Json = {"name": "approve", "port": "approve", **action, "inputs": [asks]}
    copy: Json = {"id": kind, "copyOf": {"id": "generic_decision"}, "actions": [approve]}
    data(await c.post("/v1/task-types", json=copy, headers=BUILDER), 201)
    data(await c.post(f"/v1/task-types/{kind}/publish", json={"version": 1}, headers=BUILDER))
    review = await _asked(stack, {"call": SAME, "taskType": {"id": kind}, "params": {"title": "Decide it"}})
    first, other = ({"inputs": {"assignee": who}} for who in (LENA, PRIYA))
    assert await review.counted(LENA, "approved", **first) == ("in_review", [LENA])
    assert await review.counted(PRIYA, "approved", **other) == ("in_review", [LENA])
    assert await review.counted(PRIYA, "approved", **first) == ("approved", [LENA, PRIYA])
    [sent] = await review.sent()
    assert sent["inputs"] == first["inputs"] and sent["call"] == SAME, sent
    # Nobody named and an empty name are one answer.
    review = await _asked(stack, {"call": SAME, "taskType": {"id": kind}, "params": {"title": "Decide it"}})
    assert await review.counted(LENA, "approved") == ("in_review", [LENA])
    assert await review.counted(PRIYA, "approved", inputs={"assignee": ""}) == ("approved", [LENA, PRIYA])


ANA, BEN = "ana@harborpine.example", "ben@harborpine.example"


async def _levy_case(levy: Levy) -> str:  # noqa: F811
    parent, _ = await levy.notice()
    case = next(c for c in await levy.children(parent) if c["meta"]["customerId"] == "CUS-1001")["id"]
    levy.gateway_like()
    return str(case)


async def _levy_answer(levy: Levy, case: str, who: str, decision: str, **more: Any) -> Any:  # noqa: F811
    body = {"decision": decision, **more}
    return await levy.client.post(f"/reviews/{case}/decision", json=body, headers={"X-Dev-User": who})


async def test_an_older_workflows_answer_the_gateway_refused_can_be_changed(
    levy: Levy,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def refused(*_: Any) -> Any:
        raise Forbidden("The gateway does not run this call.")

    case = await _levy_case(levy)
    assert data(await _levy_answer(levy, case, ANA, "hold"))["status"] == "in_review"
    with monkeypatch.context() as m:
        m.setattr(type(levy.rt.approvals), "approval", refused)
        lost = await _levy_answer(levy, case, BEN, "hold")
    assert lost.status_code == 403, lost.text
    _reads_as_not_sent(await levy.review(case), {ANA: "Hold", BEN: "Hold"})
    assert data(await _levy_answer(levy, case, BEN, "flag"))["status"] == "in_review"
    assert data(await _levy_answer(levy, case, ANA, "flag"))["status"] == "approved"


async def test_an_older_workflows_review_counts_one_answer_per_person(levy: Levy) -> None:  # noqa: F811
    case = await _levy_case(levy)
    for who, decision in ((ANA, "hold"), (ANA, "flag"), (BEN, "hold")):
        review = data(await _levy_answer(levy, case, who, decision))
        assert (review["status"], len(review["approvals"]), review["approvalsNeeded"]) == ("in_review", 1, 2), review
    assert (await levy.state(case))["interrupt"] is not None
    shown = await levy.review(case)
    assert (shown["approvals"], shown["approvalsNeeded"]) == ([ANA], 2), shown
    assert any(ANA in line and "Flag" in line for line in shown["reasoning"]), shown["reasoning"]
    assert data(await _levy_answer(levy, case, ANA, "hold"))["status"] == "approved"
    values = (await levy.state(case))["values"]
    assert values["status"] == "held" and values["hold"]["status"] == "completed", values
    late = await _levy_answer(levy, case, BEN, "hold", amount=40)
    assert (late.status_code, late.json()["error"]["code"]) == (409, "already_decided"), late.text
