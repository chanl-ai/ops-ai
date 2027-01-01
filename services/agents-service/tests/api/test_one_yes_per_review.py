"""A review that two people approve, through the decision route: each person has one answer, their newest; the same
answer counts together, and the page shows that count and what was answered so far; what was sent stays as it was
approved; each asking starts with no approvals; typed values go on with the call."""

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
from ops_service_kit.http import Json
from tests.api.test_case_page import _waiting_with, data, typed_case  # pyright: ignore[reportPrivateUsage]
from tests.api.test_levy import Stack as Levy
from tests.api.test_levy import stack as levy  # noqa: F401  # pyright: ignore[reportUnusedImport]
from tests.api.test_team_default_agent import Stack, stack  # noqa: F401  # pyright: ignore[reportUnusedImport]
from tests.conftest import step_up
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


async def test_an_older_workflows_review_counts_one_answer_per_person(levy: Levy) -> None:  # noqa: F811
    parent, _ = await levy.notice()
    case = next(c for c in await levy.children(parent) if c["meta"]["customerId"] == "CUS-1001")["id"]
    levy.gateway_like()
    ana, ben = "ana@harborpine.example", "ben@harborpine.example"

    async def answer(who: str, decision: str, **more: Any) -> Any:
        body = {"decision": decision, "stepUpToken": await step_up(levy.client, who), **more}
        return await levy.client.post(f"/reviews/{case}/decision", json=body, headers={"X-Dev-User": who})

    for who, decision in ((ana, "hold"), (ana, "flag"), (ben, "hold")):
        review = data(await answer(who, decision))
        assert (review["status"], len(review["approvals"]), review["approvalsNeeded"]) == ("in_review", 1, 2), review
    assert (await levy.state(case))["interrupt"] is not None
    shown = await levy.review(case)
    assert (shown["approvals"], shown["approvalsNeeded"]) == ([ana], 2), shown
    assert any(ana in line and "Flag" in line for line in shown["reasoning"]), shown["reasoning"]
    assert data(await answer(ana, "hold"))["status"] == "approved"
    values = (await levy.state(case))["values"]
    assert values["status"] == "held" and values["hold"]["status"] == "completed", values
    late = await answer(ben, "hold", amount=40)
    assert (late.status_code, late.json()["error"]["code"]) == (409, "already_decided"), late.text
