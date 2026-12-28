"""The amounts a reviewer types into a read: a text in a money field is kept as the amount it prints, under a group and
in a list's rows as at the top, and one that is no amount is refused. A value sent back as it was read is not typed, and
is kept whatever it is."""

from __future__ import annotations

from ops_contracts.field_values import NotAnAmountError, typed_value
from ops_service_kit.errors import ValidationFailed
from ops_service_kit.http import Json, JsonValue
from ops_service_kit.narrow import json_list, json_object


def plain_amounts(schema: JsonValue, sent: Json, was: Json) -> Json:
    """`sent`, plain values by field key, with its typed amounts read; `was` is the same as the read had it."""
    out = dict(sent)
    for field in map(json_object, json_list(schema)):
        key = str(field.get("key"))
        if key in sent:
            out[key] = _plain(field, sent[key], was.get(key))
    return out


def scored_amounts(schema: JsonValue, sent: Json, was: Json) -> Json:
    """`sent`, scored fields by key (each an object with its `value`, a group's `fields` and a list's `rows` beside it),
    with its typed amounts read."""
    out = dict(sent)
    for field in map(json_object, json_list(schema)):
        key = str(field.get("key"))
        if key not in sent:
            continue
        value, before = sent[key], json_object(was.get(key))
        if not isinstance(value, dict):
            out[key] = _plain(field, value, before.get("value"))
            continue
        kept = dict(value)
        if "value" in value:
            kept["value"] = _plain(field, value["value"], before.get("value"))
        if isinstance(fields := value.get("fields"), dict):
            kept["fields"] = scored_amounts(field.get("fields"), fields, json_object(before.get("fields")))
        if isinstance(rows := value.get("rows"), list):
            had = [json_object(json_object(row).get("cells")) for row in json_list(before.get("rows"))]
            kept["rows"] = [
                {**row, "cells": scored_amounts(field.get("fields"), json_object(row["cells"]), _at(had, i))}
                if isinstance(row, dict) and "cells" in row
                else row
                for i, row in enumerate(rows)
            ]
        out[key] = kept
    return out


def _at(rows: list[Json], index: int) -> Json:
    return rows[index] if index < len(rows) else {}


def _plain(field: Json, value: JsonValue, was: JsonValue) -> JsonValue:
    if value == was:
        return value
    under = field.get("fields")
    if under and isinstance(value, dict):
        return plain_amounts(under, value, json_object(was))
    if under and isinstance(value, list):
        # A row that stands anywhere in the read is not typed: a removed or added row moves the ones after it.
        had = json_list(was)
        return [
            row
            if row in had or not isinstance(row, dict)
            else plain_amounts(under, row, _at([*map(json_object, had)], i))
            for i, row in enumerate(value)
        ]
    try:
        return typed_value(field, value)
    except NotAnAmountError as e:
        raise ValidationFailed(str(e)) from e
