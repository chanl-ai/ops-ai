# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""The layouts a slide may have: every slot's place in percent of the slide, the kinds it takes and how much. The screen
and the PowerPoint file draw from the same numbers.

`slide-layouts.json` in this package's folder holds the same layouts for the console's tests, and a test here keeps the
two equal."""

from __future__ import annotations

from collections.abc import Mapping
from functools import cache

from pydantic import Field

from ops_contracts.wire import ReplyShape


class Slot(ReplyShape):
    """A place on a slide, in percent of it, and what may stand there."""

    id: str
    x: float
    y: float
    w: float
    h: float
    # Its text in points, on a slide 7.5 inches high.
    size: float = 18
    kinds: list[str]
    # Characters past which a text is reported as long. Never refused.
    length: int | None = None
    # The most a part here may hold; a slide over one of these is refused.
    items: int | None = None
    rows: int | None = None
    columns: int | None = None
    categories: int | None = None
    series: int | None = None
    # The slot takes the whole width while this other one is empty.
    wide_without: str | None = None


class Layout(ReplyShape):
    id: str
    name: str
    # Drawn on the brand colour.
    dark: bool = False
    slots: list[Slot] = Field(min_length=1)

    def slot(self, name: str) -> Slot | None:
        return next((s for s in self.slots if s.id == name), None)


@cache
def layouts() -> Mapping[str, Layout]:
    return {one.id: one for one in _LAYOUTS}


_LAYOUTS = (
    Layout(
        id="title",
        name="Title",
        dark=True,
        slots=[
            Slot(id="title", x=5.63, y=35.33, w=88.75, h=13.33, size=50, kinds=["heading"], length=70),
            Slot(id="label", x=5.63, y=29.33, w=88.75, h=5.33, size=20, kinds=["text"], length=40),
            Slot(id="subtitle", x=5.63, y=54.0, w=88.75, h=6.67, size=26, kinds=["text"], length=120),
            Slot(id="details", x=5.63, y=88.0, w=88.75, h=4.67, size=16, kinds=["text"], length=120),
            Slot(id="picture", x=0.0, y=0.0, w=100.0, h=100.0, kinds=["image"]),
        ],
    ),
    Layout(
        id="section",
        name="Section",
        dark=True,
        slots=[
            Slot(id="title", x=5.63, y=35.33, w=88.75, h=13.33, size=44, kinds=["heading"], length=60),
            Slot(id="subtitle", x=5.63, y=54.0, w=88.75, h=13.33, size=24, kinds=["text"], length=120),
        ],
    ),
    Layout(
        id="message",
        name="Points",
        slots=[
            Slot(id="title", x=5.63, y=7.33, w=88.75, h=12.67, size=30, kinds=["heading"], length=70),
            Slot(
                id="points",
                x=5.63,
                y=26.0,
                w=54.75,
                h=58.67,
                size=22,
                kinds=["list"],
                items=6,
                length=90,
                wide_without="side",
            ),
            Slot(id="side", x=64.5, y=26.0, w=29.87, h=32.0, kinds=["text"], length=240),
        ],
    ),
    Layout(
        id="twoColumns",
        name="Two columns",
        slots=[
            Slot(id="title", x=5.63, y=7.33, w=88.75, h=12.67, size=30, kinds=["heading"], length=70),
            Slot(
                id="left",
                x=5.63,
                y=23.33,
                w=42.12,
                h=58.67,
                kinds=["text", "list", "table", "chart", "image", "figures", "facts"],
                length=240,
                items=6,
                rows=8,
                columns=3,
                categories=12,
                series=4,
            ),
            Slot(
                id="right",
                x=52.25,
                y=23.33,
                w=42.12,
                h=58.67,
                kinds=["text", "list", "table", "chart", "image", "figures", "facts"],
                length=240,
                items=6,
                rows=8,
                columns=3,
                categories=12,
                series=4,
            ),
            Slot(id="source", x=5.63, y=84.0, w=88.75, h=4.0, size=14, kinds=["text"]),
        ],
    ),
    Layout(
        id="bigFigures",
        name="Big figures",
        slots=[
            Slot(id="title", x=5.63, y=7.33, w=88.75, h=12.67, size=30, kinds=["heading"], length=70),
            Slot(id="figures", x=5.63, y=26.67, w=88.75, h=30.67, kinds=["figures"], items=4),
            Slot(id="message", x=5.63, y=63.33, w=85.5, h=20.0, size=24, kinds=["text"], length=200),
        ],
    ),
    Layout(
        id="chartMessage",
        name="Chart",
        slots=[
            Slot(id="title", x=5.63, y=7.33, w=88.75, h=12.67, size=30, kinds=["heading"], length=70),
            Slot(
                id="chart",
                x=5.63,
                y=23.33,
                w=59.25,
                h=58.67,
                kinds=["chart"],
                categories=12,
                series=4,
                wide_without="side",
            ),
            Slot(id="side", x=68.63, y=23.33, w=25.75, h=64.0, kinds=["text", "list", "figures"], items=3, length=240),
            Slot(id="source", x=5.63, y=84.0, w=88.75, h=4.0, size=14, kinds=["text"]),
        ],
    ),
    Layout(
        id="table",
        name="Table",
        slots=[
            Slot(id="title", x=5.63, y=7.33, w=88.75, h=12.67, size=30, kinds=["heading"], length=70),
            Slot(
                id="table", x=5.63, y=23.33, w=88.75, h=59.33, kinds=["table", "facts"], rows=10, columns=6, length=60
            ),
            Slot(id="source", x=5.63, y=84.0, w=88.75, h=4.0, size=14, kinds=["text"]),
        ],
    ),
    Layout(
        id="picture",
        name="Picture",
        slots=[
            Slot(id="title", x=5.63, y=7.33, w=88.75, h=12.67, size=30, kinds=["heading"], length=70),
            Slot(id="picture", x=5.63, y=23.33, w=88.75, h=58.67, kinds=["image"]),
            Slot(id="caption", x=5.63, y=84.0, w=88.75, h=4.0, size=14, kinds=["text"], length=160),
        ],
    ),
    Layout(
        id="timeline",
        name="Timeline",
        slots=[
            Slot(id="title", x=5.63, y=7.33, w=88.75, h=12.67, size=30, kinds=["heading"], length=70),
            Slot(
                id="steps",
                x=5.63,
                y=32.0,
                w=88.75,
                h=48.0,
                size=17,
                kinds=["table", "list"],
                items=8,
                rows=8,
                columns=3,
                length=60,
            ),
            Slot(id="source", x=5.63, y=84.0, w=88.75, h=4.0, size=14, kinds=["text"]),
        ],
    ),
    Layout(
        id="closing",
        name="Closing",
        dark=True,
        slots=[
            Slot(id="title", x=5.63, y=25.33, w=88.75, h=13.33, size=40, kinds=["heading"], length=70),
            Slot(id="message", x=5.63, y=44.67, w=69.0, h=12.0, size=22, kinds=["text"], length=200),
            Slot(id="points", x=5.63, y=57.33, w=69.0, h=18.67, size=20, kinds=["list"], items=4, length=90),
            Slot(id="contact", x=5.63, y=77.33, w=69.0, h=12.0, kinds=["text"], length=160),
        ],
    ),
)
