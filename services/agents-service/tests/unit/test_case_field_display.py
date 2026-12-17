"""A case's fields as the case page lists them (`fields_view`), by failure mode: a true-or-false field shown to the
reader as the Python words True and False, or a false shown as blank."""

from __future__ import annotations

from ops_agents.case_fields import fields_view, specs_of


def test_a_case_shows_a_true_or_false_field_as_yes_or_no_never_as_python_true_or_false() -> None:
    specs = specs_of(
        [
            {"key": "consent", "label": "Consent given", "type": "boolean"},
            {"key": "smoker", "label": "Smoker", "type": "boolean"},
        ]
    )
    shown = {f["key"]: f["display"] for f in fields_view(specs, {"consent": True, "smoker": False}, set())}
    assert shown == {"consent": "Yes", "smoker": "No"}
