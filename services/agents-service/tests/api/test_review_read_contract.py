"""What a reviewer's document read carries per field, through GET /reviews/{id}, by failure mode: a field's status,
reason, location and citation kind dropped so a form field or a drawn box reads as a quote; both readers' values lost
on a field the judge settled; lists and groups flattened so a 40-row table prints as an object and a correction has no
cell to land on; a read stored before the contract failing instead of reading with the new keys empty; a Viewer shown
through the new keys what the old keys masked.

The new keys mirror documents-service's own names (no second shape): `status`, `reason`, `source`, `located`, `path`,
`reads` {first, second, judge, doubts} on a leaf or cell, `fields` on a group, `rows` [{page, quote, cells}] on a
list, citation `kind` and `name`, and `extractionId` on the read. Each test is red today only because those keys are
absent, which is the failure the card names; the Viewer test asserts the keys are there first, so it cannot pass by
the keys not existing."""

from __future__ import annotations

import json
from typing import Any

from tests.api.test_case_page import _waiting_with, data, typed_case  # pyright: ignore[reportPrivateUsage]
from tests.api.test_team_default_agent import Stack, stack  # noqa: F401  # pyright: ignore[reportUnusedImport]
from tests.engine.test_lifecycle_rights import BUILDER, VIEWER

FILE = "file_scan"


def leaf(value: Any, status: str = "found", **more: Any) -> dict[str, Any]:
    """One scored leaf as documents-service writes it into an extraction (ops_extract.result.marked)."""
    return {
        "value": value,
        "extractedValue": value,
        "confidence": 0.9,
        "needsReview": status not in ("found", "confirmed", "corrected"),
        "status": status,
        "located": "box",
        "citation": {"fileId": FILE, "page": 1, "quote": str(value)},
        **more,
    }


async def read_of(s: Stack, read: dict[str, Any], who: dict[str, str] = BUILDER) -> dict[str, Any]:
    """The `read` of a waiting review whose draft holds `read`, as `who` opens it."""
    c, _ = s
    run = await _waiting_with(
        s,
        await typed_case(s),
        "read_contract",
        {"title": "Check the read", "draft": {"document": "scan.pdf", "read": read}},
    )
    return data(await c.get(f"/reviews/{run}", headers=who))["read"]


def one_record(fields: dict[str, Any], schema: list[dict[str, Any]], **more: Any) -> dict[str, Any]:
    return {"fileId": FILE, "floor": 0.8, "schema": schema, "fields": fields, **more}


def flat(*keys: str) -> list[dict[str, Any]]:
    return [{"key": k, "label": k.title(), "type": "text", "required": False} for k in keys]


async def test_each_field_carries_its_status_reason_location_and_where_its_value_came_from(stack: Stack) -> None:  # noqa: F811
    fields = {
        "name": leaf("Priya Natarajan"),
        "case_no": leaf("NS-2026-9", "disagreed", reason="the readers disagree", needsReview=True),
        "ssn": leaf("123-45-6789", "judged", source="judge"),
        "total": leaf(None, "rejected", reason="check:rows_sum", rejected="check:rows_sum"),
        "phone": leaf(None, "not_on_page", located="text"),
        "owner": leaf("Ana", "confirmed"),
        "note": leaf("paid", "corrected", corrected=True),
        "full_name": leaf(
            "Ana Ruiz", citation={"fileId": FILE, "page": 1, "quote": None, "kind": "form_field", "name": "Full name"}
        ),
        "amount": leaf(
            "1,240.00", citation={"fileId": FILE, "page": 3, "quote": "1,240.00", "kind": "drawn", "box": {"x": 0.1}}
        ),
        "stamp": leaf("received", located="page"),
    }
    read = await read_of(stack, one_record(fields, flat(*fields), extractionId="ext_77", reads={}))
    got = read["records"][0]["fields"]
    # Status is an open string: every value ops_extract writes passes through, none is mapped to a closed list.
    want: dict[str, dict[str, Any]] = {
        "name": {"status": "found", "located": "box"},
        "case_no": {"status": "disagreed", "reason": "the readers disagree"},
        "ssn": {"status": "judged", "source": "judge"},
        "total": {"status": "rejected", "reason": "check:rows_sum"},
        "phone": {"status": "not_on_page", "located": "text"},
        "owner": {"status": "confirmed"},
        "note": {"status": "corrected"},
        "stamp": {"located": "page"},
    }
    misses: dict[str, Any] = {
        key: {k: got[key].get(k) for k in expected}
        for key, expected in want.items()
        if any(got[key].get(k) != v for k, v in expected.items())
    }
    kinds = {"full_name": ("form_field", "Full name"), "amount": ("drawn", None)}
    for key, (kind, name) in kinds.items():
        cited: dict[str, Any] = got[key]["citation"] or {}
        if (cited.get("kind"), cited.get("name")) != (kind, name):
            misses[f"{key} citation"] = cited
    if read.get("extractionId") != "ext_77":
        misses["extractionId"] = read.get("extractionId")
    assert not misses, misses


async def test_a_field_the_judge_settled_carries_both_readers_values_and_the_value_it_chose(stack: Stack) -> None:  # noqa: F811
    fields = {
        "offered": leaf("04.03.2026", "judged", source="judge"),
        "rate": leaf("3.9%", "disagreed", needsReview=True, reason="the readers disagree"),
        "name": leaf("Priya Natarajan"),
    }
    reads = {
        "offered": {
            "first": "2026-03-04",
            "second": "2026-04-03",
            "judge": "04.03.2026",
            "doubts": ["readers disagree"],
        },
        "rate": {"first": "3.9%", "second": "3.8%", "judge": None, "doubts": ["readers disagree"]},
    }
    read = await read_of(stack, one_record(fields, flat(*fields), reads=reads, extractionId="ext_1"))
    got = read["records"][0]["fields"]
    misses: dict[str, Any] = {}
    judged: dict[str, Any] = got["offered"].get("reads") or {}
    if (judged.get("first"), judged.get("second"), judged.get("judge")) != ("2026-03-04", "2026-04-03", "04.03.2026"):
        misses["judged reads"] = judged
    if (got["offered"]["value"], got["offered"].get("source")) != ("04.03.2026", "judge"):
        misses["chosen value"] = (got["offered"]["value"], got["offered"].get("source"))
    unsettled: dict[str, Any] = got["rate"].get("reads") or {}
    if (unsettled.get("first"), unsettled.get("second")) != ("3.9%", "3.8%"):
        misses["disagreed reads"] = unsettled
    # A found field has no second opinion to show: reads are never made up for it.
    if got["name"].get("reads"):
        misses["found field carries reads"] = got["name"]["reads"]
    assert not misses, misses


async def test_a_list_keeps_all_its_rows_and_a_group_its_fields_each_cell_scored_at_its_own_path(stack: Stack) -> None:  # noqa: F811
    cols = [
        {"key": "desc", "label": "Description", "type": "text", "required": False},
        {"key": "amount", "label": "Amount", "type": "money", "required": False},
    ]
    rows = [
        {
            "page": 1 + i // 20,
            "quote": f"Item {i}",
            "cells": {
                "desc": leaf(f"Item {i}"),
                "amount": leaf(
                    9.5 if i == 37 else 4.5,
                    "disagreed" if i == 37 else "found",
                    **({"reason": "readers differ"} if i == 37 else {}),
                ),
            },
        }
        for i in range(40)
    ]
    fields = {
        "bill_to": {
            "value": {"name": "Acme", "state": None},
            "needsReview": False,
            "fields": {"name": leaf("Acme"), "state": leaf(None, "not_on_page")},
        },
        "lines": {"value": [{"desc": f"Item {i}"} for i in range(40)], "needsReview": True, "rows": rows},
    }
    schema = [
        {"key": "bill_to", "label": "Bill to", "type": "group", "required": False, "fields": flat("name", "state")},
        {"key": "lines", "label": "Lines", "type": "list", "required": False, "fields": cols},
    ]
    read = await read_of(stack, one_record(fields, schema))
    record = read["records"][0]["fields"]
    misses: dict[str, Any] = {}
    shown: list[dict[str, Any]] = record["lines"].get("rows") or []
    if len(shown) != 40:
        misses["rows kept"] = len(shown)
    else:
        amount = shown[37]["cells"]["amount"]
        if (amount.get("path"), amount.get("status"), amount.get("needsReview")) != (
            "lines[37].amount",
            "disagreed",
            True,
        ):
            misses["the doubtful cell"] = {k: amount.get(k) for k in ("path", "status", "needsReview")}
        if (shown[0]["cells"]["amount"].get("path"), shown[0]["cells"]["amount"].get("status")) != (
            "lines[0].amount",
            "found",
        ):
            misses["a found cell"] = shown[0]["cells"]["amount"]
        if (shown[39].get("page"), shown[39].get("quote")) != (2, "Item 39"):
            misses["a row's page and quote"] = (shown[39].get("page"), shown[39].get("quote"))
    group: dict[str, dict[str, Any]] = record["bill_to"].get("fields") or {}
    if (group.get("name", {}).get("path"), group.get("state", {}).get("status")) != ("bill_to.name", "not_on_page"):
        misses["group fields"] = group
    schema_read: list[dict[str, Any]] = read["schema"]
    nested: dict[str, list[str]] = {}
    for f in schema_read:
        children: list[dict[str, Any]] = f.get("fields") or []
        if f["key"] in ("bill_to", "lines"):
            nested[f["key"]] = [c["key"] for c in children]
    if nested != {"bill_to": ["name", "state"], "lines": ["desc", "amount"]}:
        misses["schema children"] = nested
    assert not misses, misses


async def test_a_read_stored_before_these_keys_still_reads_with_them_empty(stack: Stack) -> None:  # noqa: F811
    # A multi-record read is never marked (only a one-record read is), so it holds no status, reads or extraction id.
    old = {
        "fileId": FILE,
        "floor": 0.8,
        "count": 1,
        "needsReview": [0],
        "schema": flat("name"),
        "records": [
            {
                "values": {"name": "Priya Natarajan"},
                "fields": {
                    "name": {
                        "value": "Priya Natarajan",
                        "extractedValue": "Priya Natarajan",
                        "confidence": 0.42,
                        "needsReview": True,
                        "citation": {"fileId": FILE, "page": 1, "quote": "Priya Natarajan"},
                    }
                },
                "needsReview": ["name"],
            }
        ],
    }
    read = await read_of(stack, old)
    field = read["records"][0]["fields"]["name"]
    # The screen falls back to needsReview when there is no status, so the old keys keep their meaning too.
    assert (field["needsReview"], field["confidence"]) == (True, 0.42), field
    assert "extractionId" in read and read["extractionId"] is None, read.keys()
    assert not field.get("status") and not field.get("reads"), field


async def test_a_viewer_sees_both_reads_cell_values_and_reasons_masked_like_the_value(stack: Stack) -> None:  # noqa: F811
    cols = [{"key": "accountId", "label": "Account", "type": "text", "required": False}]
    ssn = leaf(
        123456789,
        "judged",
        source="judge",
        reason="readers differ: SSN 123-45-6789 against 123-45-6780",
        citation={"fileId": FILE, "page": 1, "quote": "SSN 123456789"},
    )
    fields = {
        "ssn": ssn,
        "accounts": {
            "value": [{"accountId": "BUS-7781"}],
            "needsReview": True,
            "rows": [
                {
                    "page": 1,
                    "quote": "BUS-7781",
                    "cells": {"accountId": leaf("BUS-7781", "disagreed", reason="BUS-7781 or BUS-7718")},
                }
            ],
        },
    }
    schema = [
        {"key": "ssn", "label": "SSN", "type": "number", "required": False},
        {"key": "accounts", "label": "Accounts", "type": "list", "required": False, "fields": cols},
    ]
    reads = {
        "ssn": {"first": 123456789, "second": 123456780, "judge": 123456789, "doubts": ["readers disagree"]},
        "accounts[0].accountId": {
            "first": "BUS-7781",
            "second": "BUS-7718",
            "judge": None,
            "doubts": ["readers disagree"],
        },
    }
    read = await read_of(stack, one_record(fields, schema, reads=reads), who=VIEWER)
    shown = read["records"][0]["fields"]
    # The keys must be there for the masking to be what is tested.
    ssn_shown = shown["ssn"]
    both: dict[str, Any] = ssn_shown.get("reads") or {}
    assert both.get("first") is not None and ssn_shown.get("status") == "judged", ssn_shown
    assert len(shown["accounts"].get("rows") or []) == 1, shown["accounts"]
    text = json.dumps(read)
    leaks = [v for v in ("123456789", "123456780", "123-45-6789", "123-45-6780", "BUS-7781", "BUS-7718") if v in text]
    assert not leaks, leaks
