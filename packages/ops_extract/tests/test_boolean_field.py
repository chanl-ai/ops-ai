"""The true-or-false field type, by failure mode: a boolean field read as the text "true"; a required checkbox that
reads false counted as empty, so Confirm refuses it; "yes" or "checked" kept as words instead of true;
a JSON Schema boolean imported as a two-option enum that a document type then cannot save as a boolean;
a quote that only looks like a yes or a no ("Policy No.", "not checked") backing an invented value at full confidence;
a required-if check fired by a box that reads unticked; a quote that holds both a yes word and a no word, or a negated
true, backing a value at full confidence; a plainly ticked box or signature mark of a scanned page backing nothing, or a
faint one backing a value."""

from __future__ import annotations

from typing import Any, cast

from ops_contracts.field_values import FIELD_TYPES, normalise, required_empty
from ops_extract import rules
from ops_extract.checks import score
from ops_extract.shapes import Check, FieldDefinition, from_json_schema, shape_problems

PAGES = {
    1: (
        "Applicant\nConsent given: true\nSmoker: No\nPolicy No. 4471\nBox not checked\n"
        "Yes, no changes\nChecked: no\nNot true"
    )
}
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


def test_a_boolean_needs_a_quote_that_says_it_not_an_abbreviated_no_or_a_negated_checked() -> None:
    """ "Policy No. 4471" says nothing about smoking, and "Box not checked" says the box is not ticked."""
    invented_false = scored(SMOKER, {"value": False, "quote": "Policy No. 4471", "page": 1})
    invented_true = scored(CONSENT, {"value": True, "quote": "Box not checked", "page": 1})
    assert (invented_false["confidence"], invented_true["confidence"]) == (0.0, 0.0)


def test_required_if_is_not_fired_by_an_unticked_box_and_a_false_answer_still_fills_its_field() -> None:
    """requiredIf asks for a field when its `when` field has a value. A box that reads false says nothing was ordered,
    so as the trigger it counts as empty; as the field that is asked for, false is an answer and counts as filled."""
    po: Check = {"id": "po_when_ordered", "kind": "required_if", "field": "po_reference", "when": "ordered"}
    signed: Check = {"id": "signed_when_dated", "kind": "required_if", "field": "signed", "when": "order_date"}

    def read(**values: Any) -> dict[str, Any]:
        return {k: {"value": v, "needsReview": False} for k, v in values.items()}

    assert rules.apply(read(ordered=False, po_reference=None), [po]) == []
    assert rules.apply(read(ordered=True, po_reference=None), [po]) == [po]
    assert rules.apply(read(order_date="2026-10-17", signed=False), [signed]) == []


def test_a_quote_with_a_yes_word_and_a_no_word_backs_neither_value_at_full_confidence() -> None:
    """ "Yes, no changes" and "Checked: no" each say both meanings, so whichever value the model answers from them is a
    guess, and a guess must not skip review. "Smoker: No" says one meaning and still backs false in full."""
    full = [
        (quote, value)
        for quote in ("Yes, no changes", "Checked: no")
        for value in (True, False)
        if scored(SMOKER, {"value": value, "quote": quote, "page": 1})["confidence"] == 1.0
    ]
    assert full == []
    assert scored(SMOKER, {"value": False, "quote": "Smoker: No", "page": 1})["confidence"] == 1.0


def test_a_negated_true_does_not_back_true() -> None:
    """Negation before a tick word already flips it ("Box not checked"); "Not true" says the opposite of true too."""
    assert scored(CONSENT, {"value": True, "quote": "Not true", "page": 1})["confidence"] == 0.0
    assert scored(CONSENT, {"value": True, "quote": "Consent given: true", "page": 1})["confidence"] == 1.0


def test_a_box_or_signature_mark_backs_what_it_shows_and_a_faint_one_backs_nothing() -> None:
    """A transcribed page prints a box as [x], [ ] or [?] and a signature line as [signed], [not signed] or [?]. Beside
    yes and no, the ticked option answers. A label that is itself a negation leaves open what its tick means."""
    says: dict[str, bool | None] = {
        "[x] Smoker": True,
        "[ ] Smoker": False,
        "☒ Smoker": True,
        "☐ Smoker": False,
        "Do you smoke? [x] Yes [ ] No": True,
        "Do you smoke? [ ] Yes [x] No": False,
        "Signature of applicant: [signed]": True,
        "Signature of applicant: [not signed]": False,
        "[?] Smoker": None,
        "Signature of applicant: [?]": None,
        "Do you smoke? [ ] Yes [ ] No": None,
        "[x] I do not smoke": None,
        "[x] No changes to my address": None,
    }
    for quote, want in says.items():
        for value in (True, False):
            read = score(
                SMOKER, {"value": value, "quote": quote, "page": 1}, {1: quote}, set(), file_id="fil_1",
                schema_below=None, floor=0.8,
            )  # fmt: skip
            assert (read["confidence"] == 1.0) is (value is want), (quote, value, read["confidence"])
