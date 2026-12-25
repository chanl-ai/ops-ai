"""A macro-enabled Office file is named by what it is in the Documents table's Type column and filter."""

from __future__ import annotations

import pytest

from ops_kb.store.document_list import doc_type


@pytest.mark.parametrize(
    ("mime", "kind"),
    [
        ("application/vnd.ms-word.document.macroEnabled.12", "word"),
        ("application/vnd.ms-excel.sheet.macroEnabled.12", "spreadsheet"),
        ("application/vnd.ms-powerpoint.presentation.macroEnabled.12", "slides"),
    ],
)
def test_a_macro_enabled_office_file_has_its_office_type(mime: str, kind: str) -> None:
    assert doc_type(mime, "file", False) == kind
