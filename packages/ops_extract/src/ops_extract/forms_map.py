# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""A fillable PDF form's values put into a document type's fields with no model call. Values typed into a form sit in
the form dictionary, not in the page text, so a model that reads the text finds the labels and none of the answers.

A form field fills a document field when their names match: the key first, then the label, ignoring case, spacing and
punctuation, so "Full name" fills `full_name`. Each pass runs over every field before the next starts, so one field's
label never takes the form field another field's key names. A form field fills one document field.

A value fills a field only when it is a value of the field's type: text, number, money and date go through
`field_values.normalise`; a choice must be one of an enum's options; a ticked or unticked checkbox fills a true-or-false
field, or an enum whose options are yes and no. An empty value and a signature never fill anything, and a field left
unfilled stays for the model. Each filled field is a scored leaf the way `checks.score` writes one, with confidence 1.0:
the value was typed into the form, not read from a page.
"""

from __future__ import annotations

import re

from ops_contracts.field_values import UNCLEAR, VALID, normalise
from ops_extract.boxes import BOX, PAGE
from ops_extract.checks import broken_rule, fold
from ops_extract.result import asked
from ops_extract.shapes import CONTAINERS, FieldDefinition, kind_of
from ops_ingest.reading import FormField
from ops_service_kit.http import Json, JsonValue
from ops_service_kit.narrow import json_object

# The `kind` a leaf's citation carries when its value came from the form.
FORM_FIELD = "form_field"
_CHECKED, _UNCHECKED = "checked", "unchecked"
# A name compared without its case, spacing or punctuation.
_NOT_ALNUM = re.compile(r"[\W_]+")


def _squashed(text: JsonValue) -> str:
    return _NOT_ALNUM.sub("", fold(text)) if isinstance(text, str) else ""


def _yes_no(field: FieldDefinition) -> dict[bool, str] | None:
    """An enum's option for yes and for no as the team spelled them, or None when its options are anything else."""
    options = field.get("options")
    if not isinstance(options, list):
        return None
    spelled = {str(o).strip().casefold(): str(o) for o in options}
    if set(spelled) != {"yes", "no"}:
        return None
    return {True: spelled["yes"], False: spelled["no"]}


def _value_of(field: FieldDefinition, form: FormField) -> tuple[JsonValue, float]:
    """What the form field says for the field, or None when it is no value of the field's type, and how sure it is:
    typed text is certain unless its letter may be a unit or a scale ("12m" in a number field)."""
    kind = kind_of(field)
    if form.kind == "checkbox":
        if form.value not in (_CHECKED, _UNCHECKED):
            return None, 0.0
        ticked = form.value == _CHECKED
        if kind == "boolean":
            return ticked, VALID
        spelled = _yes_no(field) if kind == "enum" else None
        return (None, 0.0) if spelled is None else (spelled[ticked], VALID)
    # A true-or-false field is filled by a checkbox alone: a typed word in a text box ("N/A") is the model's to read.
    if kind == "boolean":
        return None, 0.0
    value, signal = normalise(field, form.value)
    return value, (UNCLEAR if signal == UNCLEAR else VALID)


def _leaf(field: FieldDefinition, form: FormField, *, file_id: str) -> Json | None:
    value, sure = _value_of(field, form)
    if value is None:
        return None
    # A checkbox's "checked" is no text to hold to a pattern; a typed value is held to the field's rules as typed.
    if form.kind != "checkbox" and broken_rule(field, form.value) is not None:
        return None
    leaf: Json = {
        "value": value,
        "extractedValue": form.value,
        "confidence": sure,
        "needsReview": bool(field.get("alwaysReview")) or sure == UNCLEAR,
        "citation": {"fileId": file_id, "page": form.page, "kind": FORM_FIELD, "name": form.name},
    }
    if form.box is not None:
        x0, top, x1, bottom = form.box
        leaf["boxes"] = [{"page": form.page, "x": x0, "y": top, "w": x1 - x0, "h": bottom - top}]
        leaf["blocks"] = []
        leaf["located"] = BOX
    else:
        leaf["located"] = PAGE
    return leaf


def mapped(fields: list[FieldDefinition], form_fields: list[FormField], *, file_id: str) -> Json:
    """The leaves the form fills, by field key in the fields' order; a field it does not fill is not in the result."""
    usable = [f for f in form_fields if f.kind != "signature" and f.value.strip()]
    taken: set[int] = set()
    found: Json = {}
    for by in ("key", "label"):
        for field in fields:
            wanted = _squashed(field.get(by))
            if not wanted or field["key"] in found or kind_of(field) in CONTAINERS:
                continue
            for i, form in enumerate(usable):
                if i in taken or _squashed(form.name) != wanted:
                    continue
                if (leaf := _leaf(field, form, file_id=file_id)) is not None:
                    found[field["key"]] = leaf
                    taken.add(i)
                    break
    return {f["key"]: found[f["key"]] for f in fields if f["key"] in found}


def merged(fields: list[FieldDefinition], out: Json, found: Json) -> Json:
    """`out`, the scored read of the fields the form did not fill, with the form's leaves put in at their place in the
    fields' order and the schema listing every field again. The caller marks the read after, so the paths that need a
    person include the form's own."""
    held = json_object(out["fields"])
    out["fields"] = {f["key"]: found[f["key"]] if f["key"] in found else held[f["key"]] for f in fields}
    out["schema"] = [*asked(fields)]
    return out
