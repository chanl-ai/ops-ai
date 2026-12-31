# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
from ops_contracts.theme import look
from ops_document_model.brand import Brand


def test_a_team_without_a_brand_has_the_look_a_document_has_by_default() -> None:
    standard = Brand()
    held = {"headingFont": standard.heading_font, "textFont": standard.text_font, "textSize": standard.text_size}
    assert look({**held, "colors": standard.colors.wire(), "chart": list(standard.chart)}) == look({})
