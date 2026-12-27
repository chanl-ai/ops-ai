"""The second read's doubts for a true-or-false field: a false that both readers give and the page prints as the word
"No" is in the document, so it does not go to the judge as "value not in the document"."""

from __future__ import annotations

from ops_documents.second_read import doubts
from ops_extract.shapes import FieldDefinition

SMOKER: FieldDefinition = {"key": "smoker", "type": "boolean"}


def test_a_false_that_the_page_prints_as_no_is_not_doubted_as_missing_from_the_document() -> None:
    assert doubts(SMOKER, False, False, "Applicant\nSmoker: No") == []
