# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
import io
from typing import cast

from PIL import Image

from ops_office.cover_lines import line_at, picture


def test_the_lines_run_where_the_screen_draws_them_in_the_colours_given() -> None:
    # The screen draws the same lines from apps/console/src/lib/written/cover-lines.ts.
    assert [round(line_at(n, x)) for n, x in ((0, 0), (11, 1250), (29, 2550))] == [1414, 1606, 2382]
    drawn = Image.open(io.BytesIO(picture("102030", "AA5500", "FAFAFA", shape=16 / 9))).convert("RGB")
    assert abs(drawn.width / drawn.height - 16 / 9) < 0.01
    assert drawn.getpixel((5, 5)) == (0x10, 0x20, 0x30)
    middle = [cast(tuple[int, int, int], drawn.getpixel((drawn.width // 2, y))) for y in range(drawn.height)]
    # The accent line crosses the middle once: warm there, and nowhere else.
    warm = [y for y, (red, _, blue) in enumerate(middle) if red > blue + 60]
    assert warm and warm[-1] - warm[0] <= 4, warm
