"""A v2 review is keyed by its step, so two review steps of one run are two reviews, and an option named reject
shows as rejected."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from ops_agents.api import engine_reviews
from ops_service_kit.errors import ValidationFailed
from ops_service_kit.http import Json, JsonList

RUN: dict[str, Any] = {"id": "wfrun_1", "workflow_id": "w", "updated_at": "now", "waiting": None}
# Named, so the view reads no definition.
TITLES: engine_reviews.Titles = {"workflow": "w", "steps": {}, "types": {}}


def decided(node: str, option: str) -> dict[str, Any]:
    payload = {"node": node, "step_id": f"wfrun_1:{node}:1", "options": [{"name": "hold"}, {"name": "reject"}]}
    return {"payload": payload, "resume": {"decision": "approved", "option": option}, "at": "now"}


async def test_two_review_steps_are_two_reviews_and_reject_is_rejected() -> None:
    rt: Any = SimpleNamespace()
    # The case is named, so the view reads no database.
    first = await engine_reviews.view(rt, RUN, decided("check", "hold"), case_id="case_1", titles=TITLES, approvals={})
    second = await engine_reviews.view(
        rt, RUN, decided("confirm", "reject"), case_id="case_1", titles=TITLES, approvals={}
    )
    assert (first["id"], second["id"]) == ("wfrun_1:check:1", "wfrun_1:confirm:1")
    assert (first["status"], second["status"]) == ("approved", "rejected")
    assert engine_reviews.run_of(second["id"]) == "wfrun_1"
    assert (first["caseId"], second["caseId"]) == ("case_1", "case_1")


async def test_a_step_no_model_scored_has_no_confidence() -> None:
    rt: Any = SimpleNamespace()
    review = await engine_reviews.view(rt, RUN, decided("check", "hold"), case_id="case_1", titles=TITLES, approvals={})
    assert review["confidence"] is None


LEVY_DRAFT: dict[str, Any] = {
    "record": {"name": "Marcus Bell", "amount": 3250.0, "case_no": "NS-2026-GN-01187"},
    "customer": {"id": "CUS-1001", "name": "Marcus Bell"},
    "accounts": [
        {"id": "CHQ-2219", "currency": "CAD", "balance": 2140.55},
        {"id": "SAV-4410", "currency": "CAD", "balance": 18250.0},
    ],
}
LEVY_CALLS: list[engine_reviews.ProposedCall] = [
    {"tool": "place_hold", "input": {"account_id": "CHQ-2219", "amount": 3250.0, "reason": "NS-2026-GN-01187"}},
    {"tool": "add_customer_note", "input": {"customer_id": "CUS-1001", "text": "Levy notice received."}},
]


def test_a_levy_review_row_names_the_customer_the_amount_and_the_accounts_currency() -> None:
    # The row showed an empty customer, no amount, USD for a CAD account and the draft as a Python dict string.
    typed = engine_reviews.typed_fields(LEVY_DRAFT, LEVY_CALLS)
    assert (typed["customer"], typed["amount"], typed["currency"]) == ("Marcus Bell", 3250.0, "CAD")
    assert typed["proposal"] == "place_hold: account_id CHQ-2219, amount 3250.0, reason NS-2026-GN-01187"


def test_a_review_with_no_customer_or_amount_leaves_them_empty_and_shows_a_text_draft_as_it_is() -> None:
    typed = engine_reviews.typed_fields("Check the debtors read from the document.", [])
    text = "Check the debtors read from the document."
    assert typed == {"customer": "", "amount": None, "currency": None, "proposal": text}


PAUSED: engine_reviews.ReviewPayload = {
    "editable": {"path": "$.nodes.read.out.records", "value": [{"values": {"name": "A", "amount": 1.0}}]}
}


def test_a_correction_keeps_to_the_reads_fields() -> None:
    fixed: JsonList = [{"values": {"name": "A", "amount": 2.0}}]
    assert engine_reviews.correction(PAUSED, {"edited": fixed, "amount": 5}) == (fixed, {"amount": 5})
    assert engine_reviews.correction(PAUSED, None)[0] is engine_reviews.NOTHING
    with pytest.raises(ValidationFailed, match="ssn"):
        engine_reviews.correction(PAUSED, {"edited": [{"values": {"name": "A", "ssn": "1"}}]})
    with pytest.raises(ValidationFailed, match="nothing to correct"):
        engine_reviews.correction({}, {"edited": []})
    # A text in a money field is kept as its amount, so a sum counts it; what was there before goes back untouched.
    schema: JsonList = [
        {"key": "name", "label": "Name", "type": "text"},
        {"key": "amount", "label": "Amount", "type": "money"},
    ]
    was: JsonList = [{"values": {"name": "A", "amount": "see note"}}, {"values": {"name": "B", "amount": 1.0}}]
    typed: engine_reviews.ReviewPayload = {
        "draft": {"read": {"fileId": "file_1", "schema": schema, "records": was}},
        "editable": {"path": "$.nodes.read.out.records", "value": was},
    }
    kept: JsonList = [{"values": {"name": "Ana", "amount": "see note"}}, {"values": {"name": "B", "amount": 2.0}}]
    sent: JsonList = [kept[0], {"values": {"name": "B", "amount": "USD 2.00"}}]
    assert engine_reviews.correction(typed, {"edited": sent})[0] == kept
    with pytest.raises(ValidationFailed, match="Amount is not an amount that can be read"):
        engine_reviews.correction(typed, {"edited": [was[0], {"values": {"name": "B", "amount": "1,284.10 DR"}}]})
    # Under a list and a group as well: a row's cell and a group's field are money when the type says so.
    money: Json = {"key": "amount", "label": "Amount", "type": "money"}
    nested: JsonList = [
        {"key": "lines", "type": "list", "fields": [money]},
        {"key": "fee", "type": "group", "fields": [money]},
    ]
    read: Json = {"lines": [{"amount": 1.0}, {"amount": 2.0}], "fee": {"amount": 3.0}}
    deep: engine_reviews.ReviewPayload = {
        "draft": {"read": {"fileId": "file_1", "schema": nested, "records": [{"values": read}]}},
        "editable": {"path": "$.nodes.read.out.records", "value": [{"values": read}]},
    }
    one: engine_reviews.ReviewPayload = {
        "draft": {"read": {"fileId": "file_1", "schema": nested, "fields": {k: {"value": v} for k, v in read.items()}}},
        "editable": {"path": "$.nodes.read.out.fields", "value": {k: {"value": v} for k, v in read.items()}},
    }
    texts: Json = {"lines": [{"amount": "1,250.50"}, {"amount": 2.0}], "fee": {"amount": "USD 3"}}
    amounts: Json = {"lines": [{"amount": 1250.5}, {"amount": 2.0}], "fee": {"amount": 3.0}}
    assert engine_reviews.correction(deep, {"edited": [{"values": texts}]})[0] == [{"values": amounts}]
    scored: Json = {k: {"value": v} for k, v in amounts.items()}
    assert engine_reviews.correction(one, {"edited": [{"values": texts}]})[0] == scored
    assert engine_reviews.correction(one, {"edited": {k: {"value": v} for k, v in texts.items()}})[0] == scored
    refused: JsonList = [
        {"values": {"lines": [{"amount": "12 months"}]}},
        {"values": {"fee": {"amount": "1,250.50 DR"}}},
    ]
    for bad in refused:
        with pytest.raises(ValidationFailed, match="Amount is not an amount that can be read"):
            engine_reviews.correction(deep, {"edited": [bad]})


# A one-record read (a type that reads one record): `fields`, each a scored field, and no `records`. Its step is
# editable on those fields, while the console shows the read as one record and sends its correction as `[{values}]`.
ONE_RECORD_READ: dict[str, Any] = {
    "fileId": "file_notice",
    "schema": [
        {"key": "case_no", "label": "Case number", "type": "text", "required": True},
        {"key": "debtor_name", "label": "Debtor", "type": "text", "required": True},
        {"key": "notice_kind", "label": "Notice kind", "type": "text", "required": False},
        {"key": "amount", "label": "Amount", "type": "money", "required": False},
    ],
    "fields": {
        "amount": {"value": 3250.0, "extractedValue": "3,250.00", "confidence": 0.9, "needsReview": False},
        "case_no": {"value": None, "extractedValue": None, "confidence": 0.0, "needsReview": True},
        "debtor_name": {
            "value": "Harbor Pine",
            "extractedValue": "Harbor Pine",
            "confidence": 0.4,
            "needsReview": True,
        },
        "notice_kind": {"value": "restraint", "extractedValue": "restraint", "confidence": 0.9, "needsReview": False},
    },
}
PAUSED_ONE_RECORD: engine_reviews.ReviewPayload = {
    "draft": {"document": "TEST001.pdf", "read": ONE_RECORD_READ},
    "editable": {"path": "$.nodes.read.out.fields", "value": ONE_RECORD_READ["fields"]},
}


def test_the_one_record_list_the_console_sends_is_put_back_on_the_reads_fields() -> None:
    was = ONE_RECORD_READ["fields"]
    typed: JsonList = [{"values": {"case_no": "NS-2026-01187", "debtor_name": "Harbor Pine Ltd"}}]
    edited, rest = engine_reviews.correction(PAUSED_ONE_RECORD, {"edited": typed, "note": "typed"})
    # The next step reads fields.<key>.value as it does with no correction: each typed field keeps its score, a field
    # nothing was typed in stays as the read had it.
    assert edited == {
        "case_no": {**was["case_no"], "value": "NS-2026-01187"},
        "debtor_name": {**was["debtor_name"], "value": "Harbor Pine Ltd"},
        "notice_kind": was["notice_kind"],
        "amount": was["amount"],
    }
    assert rest == {"note": "typed"}


@pytest.mark.parametrize(
    ("typed", "says"),
    [
        ([{"values": {"case_no": "NS-1", "ssn": "1"}}], "ssn"),
        ([{"values": {"case_no": "NS-1"}}, {"values": {"case_no": "NS-2"}}], "one record"),
        ([{"values": {"amount": "12 months"}}], "Amount is not an amount"),
    ],
    ids=["a field the read does not have", "two records", "no amount in a money field"],
)
def test_a_one_record_correction_with_an_unknown_field_a_second_record_or_no_amount_is_refused(
    typed: JsonList, says: str
) -> None:
    with pytest.raises(ValidationFailed, match=says):
        engine_reviews.correction(PAUSED_ONE_RECORD, {"edited": typed})


def test_a_review_counts_down_to_its_own_deadline_or_the_workspaces() -> None:
    now = datetime(2026, 10, 18, 12, 0, tzinfo=UTC)
    own = engine_reviews.review_deadline(
        {"openedAt": "2026-10-18T11:00:00.000Z", "slaHours": 2, "onTimeout": "expire"}, 8.0, now
    )
    assert own == {
        "sla": "2h",
        "onTimeout": "Expires: takes the timeout path",
        "dueAt": "2026-10-18T13:00:00.000Z",
        "minutes": 60,
    }
    workspace = engine_reviews.review_deadline({"openedAt": "2026-10-18T03:00:00.000Z"}, 8.0, now)
    assert (workspace["sla"], workspace["minutes"], workspace["onTimeout"]) == (
        "8h (workspace)",
        -60,
        "Stays open, shows overdue",
    )
    # Paused before deadlines were recorded: no countdown rather than a made-up one.
    assert engine_reviews.review_deadline({}, 8.0, now)["minutes"] is None


def test_hours_just_under_a_million_are_written_in_digits() -> None:
    """Failure mode: hours that round up to a million at six digits read as `1e+06h` in the task's policy."""
    now = datetime(2026, 10, 18, 12, 0, tzinfo=UTC)

    assert engine_reviews.review_deadline({"slaHours": 999_999.6}, 8.0, now)["sla"] == "999999h"
