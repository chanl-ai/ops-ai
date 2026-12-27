"""A case type's rate field, by failure mode: the type refused because the case field types lag the extraction field
types it shares; a rate shown as a bare number or as the text a document printed, where a person reads 21.4%."""

from __future__ import annotations

from ops_agents.case_fields import display, specs_of


def test_a_case_type_may_declare_a_rate_field_and_shows_it_as_a_percentage() -> None:
    (spec,) = specs_of([{"key": "apr", "label": "APR", "type": "rate"}])
    assert spec.type == "rate"
    assert [display(spec, v) for v in (21.4, "21.4% APR", "21,4 %", 2.0, "twelve")] == [
        "21.4%",
        "21.4%",
        "21.4%",
        "2%",
        "twelve",
    ]
