# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""The fine lines on a cover or an opening slide without a picture, in the item's own colours. The screen draws the
same lines (apps/console lib/written/cover-lines.ts); a test on each side holds both to the same points."""

from __future__ import annotations

import io
import math

from PIL import Image, ImageDraw

_WIDE, _HIGH, _LINES = 2550, 2280, 30
# The one line in the accent.
_ACCENT = 11
# The picture's width in pixels, 200 to an inch of a page. It is drawn at twice that and brought down, for smooth edges.
_PIXELS, _FINER = 1700, 2


def line_at(n: int, x: float) -> float:
    """How far down line `n` runs at `x`, on a drawing 2550 by 2280."""
    t, q = n / (_LINES - 1), x / _WIDE
    swell = (
        math.sin(q * 5.1 + n * 0.21) * (52 + 40 * t)
        + math.sin(q * 11.3 - n * 0.33) * 20 * (1 - t * 0.5)
        - q**2 * 560 * (1 - t)
    )
    return _HIGH * (0.62 + 0.46 * t**1.2) + swell


def picture(brand: str, accent: str, on_brand: str, *, shape: float = _WIDE / _HIGH) -> bytes:
    """The lines on the brand colour as a PNG, `shape` times as wide as high, cut evenly from the top and the foot."""
    scale = _PIXELS * _FINER / _WIDE
    high = round(_PIXELS / shape)
    over = (_HIGH * _PIXELS / _WIDE - high) / 2 * _FINER
    ground, light = bytes.fromhex(brand), bytes.fromhex(on_brand)
    drawn = Image.new("RGB", (_PIXELS * _FINER, high * _FINER), f"#{brand}")
    pen = ImageDraw.Draw(drawn)
    for n in range(_LINES):
        points = [(x * scale, line_at(n, x) * scale - over) for x in range(0, _WIDE + 1, 10)]
        share = 0.10 + 0.16 * (1 - abs(n / (_LINES - 1) - 0.45))
        tone = tuple(int(c + (to - c) * share) for c, to in zip(ground, light, strict=True))
        wide = round((3.5 if n == _ACCENT else 2) * scale)
        pen.line(points, fill=f"#{accent}" if n == _ACCENT else tone, width=wide, joint="curve")
    out = io.BytesIO()
    small = drawn.resize((_PIXELS, high), Image.Resampling.LANCZOS)  # pyright: ignore[reportUnknownMemberType]
    small.quantize(64, dither=Image.Dither.NONE).save(out, "PNG", optimize=True)
    return out.getvalue()
