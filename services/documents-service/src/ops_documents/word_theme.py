# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""The look of the Word file being made: its faces, size and colours, as the screen draws the document."""

from __future__ import annotations

from collections.abc import Mapping
from contextvars import ContextVar
from dataclasses import dataclass

from pydantic import JsonValue

from ops_contracts import pieces as p
from ops_contracts.theme import DEFAULT_LOOK


@dataclass(frozen=True)
class Theme:
    """Faces by name, colours as six hex digits."""

    heading_font: str
    text_font: str
    text_size: float
    brand: str
    text: str
    accent: str
    muted: str
    line: str
    tint: str
    on_brand: str
    # The series colours of a chart, in order.
    chart: tuple[str, ...]


def _of(look: p.ThemeLook) -> Theme:
    return Theme(
        heading_font=look.heading_font,
        text_font=look.text_font,
        text_size=look.text_size,
        chart=tuple(look.chart),
        **look.colors.model_dump(),
    )


DEFAULT = _of(DEFAULT_LOOK)
_CHOSEN: ContextVar[Theme] = ContextVar("theme")


def choose(look: Mapping[str, JsonValue] | None) -> None:
    """Sets the look of the file about to be made; none is the default one."""
    _CHOSEN.set(DEFAULT if look is None else _of(p.ThemeLook.model_validate(look)))


def chosen() -> Theme:
    return _CHOSEN.get(DEFAULT)
