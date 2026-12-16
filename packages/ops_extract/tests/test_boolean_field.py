"""The true-or-false field type, by failure mode: a boolean field read as the text "true"; a required checkbox that
reads false counted as empty, so Confirm refuses it; "yes" or "checked" kept as words instead of true;
a JSON Schema boolean imported as a two-option enum that a document type then cannot save as a boolean."""

from __future__ import annotations

from typing import Any, cast

from ops_contracts.field_values import FIELD_TYPES, normalise, required_empty
from ops_extract import rules
from ops_extract.checks import score
from ops_extract.shapes import FieldDefinition, from_json_schema, shape_problems

PAGES = {1: "Applicant\nConsent given: true\nSmoker: No"}
CONSENT: FieldDefinition = {"key": "consent", "type": "boolean", "required": True}
SMOKER: FieldDefinition = {"key": "smoker", "type": "boolean", "required": True}


def scored(field: FieldDefinition, answer: dict[str, Any]) -> dict[str, Any]:
    return score(field, answer, PAGES, set(), file_id="fil_1", schema_below=None, floor=0.8)


def test_a_boolean_field_reads_as_true_not_as_the_text_true() -> None:
    read = scored(CONSENT, {"value": "true", "quote": "Consent given: true", "page": 1})
    assert read["value"] is True


def test_a_required_checkbox_that_reads_false_does_not_block_confirm() -> None:
    """Confirm of a read asks `required_empty` of the scored values (documents-service extraction.py)."""
    read = scored(SMOKER, {"value": False, "quote": "Smoker: No", "page": 1})
    assert required_empty([SMOKER], rules.plain({"smoker": read})) == []
    assert read["value"] is False


def test_yes_checked_and_no_are_normalised_and_other_words_are_refused() -> None:
    for raw, want in (("yes", True), ("checked", True), ("no", False)):
        value, confidence = normalise(SMOKER, raw)
        assert value is want and confidence == 0.9, raw
    assert normalise(SMOKER, "maybe") == (None, 0.0)


def test_a_json_schema_boolean_becomes_a_boolean_field_a_type_can_save() -> None:
    fields, problems = from_json_schema({"type": "object", "properties": {"smoker": {"type": "boolean"}}})
    assert problems == []
    imported = cast(dict[str, Any], fields[0])
    assert imported["type"] == "boolean" and "options" not in imported
    assert shape_problems(fields, many=False, leaf_types=FIELD_TYPES) == []
