"""Approve of a read is checked on the values the next step receives, on PostgreSQL with the real worker, by failure
mode: a call that skips the console approves a read no model reply answered while its required fields are empty; a typed
value that filled them not counted, or a blank one counted; a review step that takes no values approving an unfinished
read; Reject held by a rule that is not its own; a read the model answered held without the team choosing so; a
one-record read (its `fields`, no `records`) whose typed values are refused, counted as empty or lost on the way to the
next step. The step names no task type, so the rule holds whatever workflow picks the step; a type whose Approve names
`requires: required_fields_filled` holds a read the model answered too."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from ops_agents import task_types as tt
from ops_agents.api import engine_reviews
from ops_agents.api.engine_documents import DocumentsExtractions
from ops_agents.api.task_type_seeds import seeded_store
from ops_agents.api.worker import DOCUMENTS_SCOPES
from ops_agents.store.engine import EngineTransactions
from ops_agents.store.tenancy import tenant_scope
from ops_documents_client.testing import FakeDocumentsService
from ops_engine.definition import parse
from ops_engine.store import RunStore
from ops_service_kit import narrow
from ops_service_kit.errors import ValidationFailed
from tests.engine.review_flows import flow, paused
from tests.engine.test_worker import M, drain

SCHEMA = [
    {"key": "invoice", "label": "Invoice number", "type": "text", "required": True},
    {"key": "total", "label": "Total", "type": "money", "required": True},
    {"key": "po", "label": "PO number", "type": "text", "required": False},
]
NOT_READ = {"value": None, "extractedValue": None, "confidence": 0.0, "needsReview": True}
REASON = {
    "code": "incomplete_reply",
    "message": "The model's reply was cut off twice.",
    "cause": "reply_cut_off",
    "tries": 2,
    "details": None,
}


class Policies:
    """confirmNeedsRequired as platform-service answers it, `{team: choice}`; nothing for a team that never chose."""

    def __init__(self, chose: str | None) -> None:
        self.chose = chose

    async def value(self, key: str) -> Any:
        return {"team_a": self.chose} if key == "confirmNeedsRequired" and self.chose else None


def read(*, unfinished: bool) -> dict[str, Any]:
    """An Extract from file result with no value in any field; `reason` is there only when no reply answered."""
    keys = [f["key"] for f in SCHEMA]
    records = [{"values": dict.fromkeys(keys), "fields": dict.fromkeys(keys, NOT_READ)}]
    return {
        "fileId": "fil_88213",
        "schema": SCHEMA,
        "records": records,
        "count": 1,
        "needsReview": ["invoice", "total"],
        **({"reason": REASON} if unfinished else {}),
    }


def review(result: dict[str, Any], *, editable: bool) -> Any:
    params: dict[str, Any] = {
        "title": "Type what was not read",
        "summary": {"document": "NWF-88213.pdf", "read": result},
    }
    return flow(params | ({"editable": result["records"]} if editable else {}))


@pytest.fixture
async def engine(database_url: str) -> AsyncIterator[AsyncEngine]:
    e = create_async_engine(database_url)
    yield e
    await e.dispose()


async def outcome(engine: AsyncEngine, tenant: str, run_id: str) -> Any:
    with tenant_scope(tenant):
        run = await RunStore(EngineTransactions(engine)).get(run_id)
    return (run or {}).get("outcome")


async def decided(
    engine: AsyncEngine, result: dict[str, Any], *, editable: bool, decision: str = "approve", chose: str | None = None
) -> Any:
    """A run paused at a review of `result` and decided once with nothing typed: the refusal's code or the outcome."""
    tenant, run_id, rt, w = await paused(engine, review(result, editable=editable))
    rt.policies = Policies(chose)
    with tenant_scope(tenant):
        try:
            await engine_reviews.decide(rt, M, run_id, decision=decision, reason="No" if decision == "reject" else None)
        except ValidationFailed as refused:
            return refused.code
    await drain(w)
    return await outcome(engine, tenant, run_id)


async def test_approve_of_an_unfinished_read_waits_for_every_required_value_the_next_step_would_receive(
    engine: AsyncEngine,
) -> None:
    tenant, run_id, rt, w = await paused(engine, review(read(unfinished=True), editable=True))
    rt.policies = Policies(None)
    half: Any = [{"values": {"invoice": "NWF-88213", "total": " "}}]
    typed: Any = [{"values": {"invoice": "NWF-88213", "total": "1,940.00"}}]
    with tenant_scope(tenant):
        with pytest.raises(ValidationFailed) as empty:
            await engine_reviews.decide(rt, M, run_id, decision="approve", reason=None)
        with pytest.raises(ValidationFailed) as partly:
            await engine_reviews.decide(rt, M, run_id, decision="approve", reason=None, inputs={"edited": half})
        await engine_reviews.decide(rt, M, run_id, decision="approve", reason=None, inputs={"edited": typed})
        taken = await engine_reviews._decisions(rt, run_id)  # pyright: ignore[reportPrivateUsage]
    # 400, not 409: the console reads any 409 as "decided elsewhere". Each refusal names the keys still empty.
    assert (empty.value.status, empty.value.code) == (400, "required_fields_empty"), empty.value
    assert (empty.value.details or {}).get("fields") == ["invoice", "total"], empty.value.details
    assert (partly.value.code, (partly.value.details or {}).get("fields")) == ("required_fields_empty", ["total"])
    # The optional PO number stays empty, and the typed values travel on the decision, the total as an amount.
    amount: Any = [{"values": {"invoice": "NWF-88213", "total": 1940.0}}]
    assert narrow.an_object(taken[-1]["resume"], "the resume")["edited"] == amount
    await drain(w)
    assert await outcome(engine, tenant, run_id) == "approved"


async def test_the_rule_holds_an_unfinished_read_on_any_step_and_an_answered_read_only_when_the_team_chose_every(
    engine: AsyncEngine,
) -> None:
    got = {
        "unfinished, step takes no values, approved": await decided(engine, read(unfinished=True), editable=False),
        "unfinished, step takes no values, rejected": await decided(
            engine, read(unfinished=True), editable=False, decision="reject"
        ),
        "answered, approved": await decided(engine, read(unfinished=False), editable=False),
        "answered, approved by a team that chose every": await decided(
            engine, read(unfinished=False), editable=False, chose="every"
        ),
    }
    assert got == {
        "unfinished, step takes no values, approved": "required_fields_empty",
        "unfinished, step takes no values, rejected": "rejected",
        "answered, approved": "approved",
        "answered, approved by a team that chose every": "required_fields_empty",
    }, got


def one_record_review() -> Any:
    """The Check the read step of a type that reads one record (a read with `fields` and no `records`), editable on
    those fields as the seeded levy_read_one is."""
    keys = [f["key"] for f in SCHEMA]
    result = {
        "fileId": "fil_88213",
        "schema": SCHEMA,
        "fields": {k: dict(NOT_READ) for k in keys},
        "needsReview": ["invoice", "total"],
        "reason": REASON,
    }
    return flow(
        {
            "title": "Type what was not read",
            "summary": {"document": "NWF-88213.pdf", "read": result},
            "editable": result["fields"],
        }
    )


async def review_output(engine: AsyncEngine, tenant: str, run_id: str) -> dict[str, Any]:
    """What the review step handed on: the next step reads `$.nodes.review.out.edited` from it."""
    with tenant_scope(tenant):
        steps = await RunStore(EngineTransactions(engine)).steps(run_id)
    return next(s["output"] for s in steps if s["node_id"] == "review" and s["status"] == "ok")


def saved_review() -> Any:
    """A one-record review whose Approve goes to Save typed values, wired as the seeded levy_read_one is."""
    keys = [f["key"] for f in SCHEMA]
    result = {
        "extractionId": "ext_88213",
        "fileId": "fil_88213",
        "schema": SCHEMA,
        "fields": {k: dict(NOT_READ) for k in keys},
    }
    review = {
        "title": "Type what was not read",
        "summary": {"document": "NWF-88213.pdf", "read": result},
        "editable": result["fields"],
    }
    return parse(
        {
            "schemaVersion": 2,
            "id": "case_save",
            "nodes": [
                {"id": "start", "type": "ops.trigger.request", "typeVersion": 1, "parameters": {}},
                {"id": "review", "type": "ops.flow.humanReview", "typeVersion": 1, "parameters": review},
                {
                    "id": "save",
                    "type": "ops.documents.correct",
                    "typeVersion": 1,
                    "parameters": {
                        "read": result,
                        "edited": "$.nodes.review.out.edited",
                        "by": "$.nodes.review.out.by",
                    },
                },
                {"id": "ok", "type": "ops.flow.end", "typeVersion": 1, "parameters": {"outcome": "approved"}},
                {"id": "no", "type": "ops.flow.end", "typeVersion": 1, "parameters": {"outcome": "rejected"}},
            ],
            "connections": [
                {"from": {"node": "start", "port": "payload"}, "to": {"node": "review", "port": "in"}},
                {"from": {"node": "review", "port": "approve"}, "to": {"node": "save", "port": "in"}},
                {"from": {"node": "review", "port": "reject"}, "to": {"node": "no", "port": "in"}},
                {"from": {"node": "save", "port": "ok"}, "to": {"node": "ok", "port": "in"}},
                {"from": {"node": "save", "port": "error"}, "to": {"node": "no", "port": "in"}},
            ],
        }
    )


async def test_values_typed_on_approve_reach_the_read_as_corrections_by_the_decider(engine: AsyncEngine) -> None:
    tenant, run_id, rt, w = await paused(engine, saved_review())
    rt.policies = Policies(None)
    documents = FakeDocumentsService()
    # The worker's own scopes: the corrections route refuses a token without documents:edit.
    client = documents.client(scopes=list(DOCUMENTS_SCOPES))
    w.host.ports.documents = DocumentsExtractions(client, EngineTransactions(engine))
    typed: Any = [{"values": {"invoice": "NWF-88213", "total": "1,940.00"}}]
    with tenant_scope(tenant):
        await engine_reviews.decide(rt, M, run_id, decision="approve", reason=None, inputs={"edited": typed})
    await drain(w)
    made: list[Any] = documents.corrections.get("ext_88213") or [{}]
    [sent] = made
    assert (sent.get("enteredBy"), sent.get("checked")) == (M.email, True), sent
    assert sorted((c["field"], c["value"]) for c in sent["corrections"]) == [
        ("invoice", "NWF-88213"),
        ("total", 1940.0),
    ], sent
    assert await outcome(engine, tenant, run_id) == "approved"


async def test_approve_of_a_one_record_read_waits_for_the_required_fields_typed_for_it(engine: AsyncEngine) -> None:
    tenant, run_id, rt, w = await paused(engine, one_record_review())
    rt.policies = Policies(None)
    as_read: Any = {k: dict(NOT_READ) for k in ("invoice", "total", "po")}
    one_blank: Any = [{"values": {"invoice": "NWF-88213", "total": " "}}]
    filled: Any = {
        "invoice": {**NOT_READ, "value": "NWF-88213"},
        "total": {**NOT_READ, "value": 1940.0},
        "po": dict(NOT_READ),
    }
    with tenant_scope(tenant):
        with pytest.raises(ValidationFailed) as nothing_typed:
            await engine_reviews.decide(rt, M, run_id, decision="approve", reason=None, inputs={"edited": as_read})
        with pytest.raises(ValidationFailed) as blank:
            await engine_reviews.decide(rt, M, run_id, decision="approve", reason=None, inputs={"edited": one_blank})
        # The control: fields with values in them are approved, so the refusals above are about the values.
        await engine_reviews.decide(rt, M, run_id, decision="approve", reason=None, inputs={"edited": filled})
    assert (nothing_typed.value.code, (nothing_typed.value.details or {}).get("fields")) == (
        "required_fields_empty",
        ["invoice", "total"],
    ), nothing_typed.value
    assert (blank.value.code, (blank.value.details or {}).get("fields")) == ("required_fields_empty", ["total"]), (
        blank.value
    )
    await drain(w)
    assert await outcome(engine, tenant, run_id) == "approved"


async def test_the_next_step_receives_the_values_typed_into_a_one_record_reads_fields(engine: AsyncEngine) -> None:
    tenant, run_id, rt, w = await paused(engine, one_record_review())
    rt.policies = Policies(None)
    typed: Any = [{"values": {"invoice": "NWF-88213", "total": "1,940.00"}}]
    with tenant_scope(tenant):
        await engine_reviews.decide(rt, M, run_id, decision="approve", reason=None, inputs={"edited": typed})
    await drain(w)
    edited = (await review_output(engine, tenant, run_id))["edited"]
    assert (edited["invoice"]["value"], edited["total"]["value"]) == ("NWF-88213", 1940.0)
    # The optional field nothing was typed in reaches the next step as the read had it.
    assert edited["po"] == NOT_READ
    assert await outcome(engine, tenant, run_id) == "approved"


async def test_a_typed_approve_that_requires_required_fields_filled_holds_a_read_the_model_answered(
    engine: AsyncEngine,
) -> None:
    """A type's `requires: required_fields_filled` holds every read whatever the team chose. The read here was answered
    and the team chose nothing, so only the type's own requirement can refuse the empty Approve."""
    seed: Any = next(s for s in tt.seeds() if s["id"] == "document_check")
    actions = [{**a, "requires": "required_fields_filled"} if a["name"] == "approve" else a for a in seed["actions"]]
    court = {**seed, "name": "Court check", "actions": actions}
    tenant = f"t-{uuid4().hex[:8]}"
    with tenant_scope(tenant):
        types = await seeded_store(engine, "team_a")
        await types.create("court_check", court, team_id="team_a", by="b@x", copied_from=None)
        await types.publish("court_check", 1, by="b@x")
    result = read(unfinished=False)
    step = flow(
        {
            "title": "Check the read",
            "taskType": {"id": "court_check"},
            "params": {"title": "Check the read", "document": "fil_88213", "fields": []},
            "summary": {"document": "NWF-88213.pdf", "read": result},
            "editable": result["records"],
        }
    )
    tenant, run_id, rt, w = await paused(engine, step, tenant=tenant)
    rt.policies = Policies(None)
    typed: Any = [{"values": {"invoice": "NWF-88213", "total": "1,940.00"}}]
    with tenant_scope(tenant):
        with pytest.raises(ValidationFailed) as empty:
            await engine_reviews.decide(rt, M, run_id, decision="approve", reason=None)
        await engine_reviews.decide(rt, M, run_id, decision="approve", reason=None, inputs={"edited": typed})
    assert (empty.value.status, empty.value.code) == (400, "required_fields_empty"), empty.value
    assert (empty.value.details or {}).get("fields") == ["invoice", "total"], empty.value.details
    await drain(w)
    assert await outcome(engine, tenant, run_id) == "approved"
