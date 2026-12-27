# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""Values that differ between the documents of one file: fields with the same key in two or more of its finished reads
whose values do not agree, each with its document and page. The values are compared as their type reads them (an amount,
a rate and a date by value, text without case and extra spaces), so one value written two ways is no difference. No
model is asked. A list's rows are left out: a row's place in one document says nothing about its place in another."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import cast

from ops_contracts.field_values import as_date, as_number
from ops_documents.store.extractions import ExtractionRow
from ops_documents.store.splits import SegmentRow
from ops_extract import result
from ops_extract.checks import fold
from ops_pii import masked as mask_json
from ops_service_kit.http import Json, JsonList, JsonValue
from ops_service_kit.narrow import entries, json_object

TEXT = ("text", "enum")
NUMBERS = ("number", "money", "rate")


@dataclass(frozen=True)
class Found:
    """One document's value of a field."""

    segment: SegmentRow
    label: str
    kind: str
    page: int | None
    value: JsonValue


def _asked(fields: JsonValue, path: str = "", under: str = "") -> dict[str, tuple[str, str]]:
    """{field path: its label and type} of the fields a read was asked for, a group's under the group's own label."""
    out: dict[str, tuple[str, str]] = {}
    for f in map(json_object, entries(fields)):
        key, label = f"{path}{f['key']}", f"{under}{f.get('label') or f['key']}"
        out[key] = (label, str(f.get("type") or "text"))
        out |= _asked(f.get("fields"), f"{key}.", f"{label} / ")
    return out


def _values(segment: SegmentRow, read: ExtractionRow) -> dict[str, Found]:
    answer = read.result or {}
    asked = _asked(answer.get("schema"))
    out: dict[str, Found] = {}
    for path, leaf in result.walked(json_object(answer.get("fields"))):
        value = leaf.get("value")
        if path not in asked or value is None or (isinstance(value, str) and not value.strip()):
            continue
        cited = leaf.get("citation")
        page = cited.get("page") if isinstance(cited, dict) else None
        label, kind = asked[path]
        # A model may cite a page of a neighbouring document; that page does not show this value.
        shown_on = page if isinstance(page, int) and page in segment.pages else None
        out[path] = Found(segment, label, kind, shown_on, value)
    return out


def _comparable(value: JsonValue, kinds: set[str]) -> object:
    """The value as the documents' shared type reads it, or as plain text when they share none or it is not one."""
    typed = kinds - set(TEXT)
    if typed and typed <= set(NUMBERS):
        number = as_number(value)[0]
        if number is not None:
            return round(number, 6)
    if typed == {"date"} and (day := as_date(value)[0]) is not None:
        return day
    return fold(str(value))


def _shown(path: str, found: Sequence[Found], *, masked: bool) -> tuple[bool, JsonList]:
    """Whether the values are withheld, and each with its document and page. One value a person sees masked withholds
    them all: the ones beside it would narrow down what it is."""
    name = path.rsplit(".", 1)[-1]
    hidden = masked and any(cast(JsonValue, mask_json({name: f.value})[name]) != f.value for f in found)
    return hidden, [
        {
            "segmentId": f.segment.id,
            "typeId": f.segment.type_id,
            "page": f.page,
            "value": None if hidden else f.value,
        }
        for f in found
    ]


def differences(segments: Sequence[SegmentRow], reads: Mapping[str, ExtractionRow], *, masked: bool) -> Json:
    """`documentsRead` and `differences`, in the order the fields are first met, for a caller who sees personal data
    `masked` or not."""
    read = [(s, reads[s.shown]) for s in segments if s.shown is not None and s.shown in reads]
    by_field: dict[str, list[Found]] = {}
    for segment, row in read:
        for path, value in _values(segment, row).items():
            by_field.setdefault(path, []).append(value)
    out: JsonList = []
    for path, found in by_field.items():
        kinds = {f.kind for f in found}
        if len({_comparable(f.value, kinds) for f in found}) < 2:
            continue
        hidden, values = _shown(path, found, masked=masked)
        out.append({"field": path, "label": found[0].label, "masked": hidden, "values": values})
    return {"documentsRead": len(read), "differences": out}
