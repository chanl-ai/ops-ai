"""Form fields mapped onto a document type's fields, by failure mode: a choice whose value is not one of the field's
options saved as found; a checkbox kept as the text "checked" instead of true or false, or an unticked box dropped as
empty; an empty form field saved as a found value; a signature saved as the value of a field.

Every call also holds a field that does map, so a function that maps nothing cannot pass a check that something was
left out."""

from __future__ import annotations

import importlib
from collections.abc import Sequence
from typing import Any, cast

from ops_extract.shapes import FieldDefinition
from ops_ingest.reading import FormField
from ops_ingest.reading.models import FieldKind

TIER: FieldDefinition = {"key": "tier", "type": "enum", "options": ["Silver", "Gold"]}
PLAN: FieldDefinition = {"key": "plan", "type": "enum", "options": ["Silver", "Gold"]}
FULL_NAME: FieldDefinition = {"key": "full_name", "type": "text"}
EMAIL: FieldDefinition = {"key": "email", "type": "text"}
SIGNATURE: FieldDefinition = {"key": "signature", "type": "text"}
CONSENT: FieldDefinition = {"key": "consent", "type": "boolean"}
SMOKER: FieldDefinition = {"key": "smoker", "type": "boolean"}


def form(name: str, value: str, kind: FieldKind = "text") -> FormField:
    return FormField(name=name, value=value, kind=kind, page=1)


def run(fields: Sequence[FieldDefinition], form_fields: Sequence[FormField]) -> dict[str, Any]:
    # Resolved by name inside the call, so a missing module fails one test at a time instead of the whole file.
    mapped = importlib.import_module("ops_extract.forms_map").mapped
    return cast(dict[str, Any], mapped([*fields], [*form_fields], file_id="fil_1"))


def test_a_choice_outside_the_options_is_left_for_the_model_and_one_inside_them_is_filled() -> None:
    got = run([TIER, PLAN], [form("tier", "Gold", "choice"), form("plan", "Platinum", "choice")])
    assert got["tier"]["value"] == "Gold"
    assert "plan" not in got, got.get("plan")


def test_a_checkbox_fills_a_true_or_false_field_and_an_unticked_box_is_a_value() -> None:
    got = run([CONSENT, SMOKER], [form("consent", "checked", "checkbox"), form("smoker", "unchecked", "checkbox")])
    assert got["consent"]["value"] is True
    assert got["smoker"]["value"] is False and got["smoker"]["confidence"] == 1.0


def test_an_empty_form_field_is_not_a_found_value() -> None:
    got = run([FULL_NAME, EMAIL], [form("full_name", "Ada Lovelace"), form("email", "")])
    assert got["full_name"]["value"] == "Ada Lovelace"
    assert "email" not in got, got.get("email")


def test_a_signature_is_never_mapped() -> None:
    got = run([FULL_NAME, SIGNATURE], [form("full_name", "Ada Lovelace"), form("signature", "signed", "signature")])
    assert got["full_name"]["value"] == "Ada Lovelace"
    assert "signature" not in got, got.get("signature")
