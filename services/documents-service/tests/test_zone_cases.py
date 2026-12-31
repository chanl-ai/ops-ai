# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""The widths of a header's three places and of the picture in one, as the cases the screen also runs say."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any, cast

import pytest
from docx import Document
from docx.shared import Mm
from PIL import Image

from ops_contracts import pieces as p
from ops_documents import word

_CASES = json.loads((Path(__file__).parents[3] / "packages/contracts/zone-cases.json").read_text())["cases"]
_EMU = int(Mm(1))


@pytest.mark.parametrize("case", _CASES, ids=[x["name"] for x in _CASES])
def test_a_pictured_header_is_laid_out_as_the_shared_cases_say(case: dict[str, Any]) -> None:
    drawing = io.BytesIO()
    Image.new("RGB", (300, round(300 * case["shape"])), "green").save(drawing, "PNG")
    side = (210 - case["textMm"]) // 2
    page = p.PageSettings.model_validate(
        {"header": case["zone"], "margins": {"top": 50, "bottom": 25, "left": side, "right": side}}
    )
    pieces = p.PIECES.validate_python([{"kind": "text", "text": "Dear Ana,"}])
    data = word.build(word.Drawn("Offer", 1, pieces, page, {"fil_art": drawing.getvalue()}))
    section = Document(io.BytesIO(data)).sections[0]

    cells = section.header.tables[0].rows[0].cells
    assert [cast(int, x.width) / _EMU for x in cells] == pytest.approx(case["columnsMm"], abs=0.3)
    drawn = cast(Any, section.header)._element.xpath(".//wp:extent")[0]
    wide, high = (int(drawn.get(x)) / _EMU for x in ("cx", "cy"))
    assert [wide, high] == pytest.approx(case["pictureMm"], abs=0.3)
    # The header starts as far from the paper's edge as the height it is drawn at leaves room for.
    lines = sum(1 for side in case["zone"].values() for _ in side[:-1])
    tall = high + lines * 3.873 + 0.353
    assert cast(int, section.header_distance) / _EMU == pytest.approx(max(5, min(12.7, 50 - 3.2 - tall)), abs=0.3)
