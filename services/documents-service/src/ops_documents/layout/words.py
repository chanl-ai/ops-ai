# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""What the layout pipeline reads a page into: words with ids and page boxes, tables as grids of word ids, and the
regions (chart, handwriting, struck text) that only a vision model may look at. Every value the pipeline returns
names the word ids it came from, so a value with no word behind it can be refused instead of believed."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

RegionKind = Literal["chart", "handwriting", "struck"]


@dataclass(frozen=True)
class Box:
    """Page coordinates from the top left, in the units the reader gives (points for Docling)."""

    x0: float
    y0: float
    x1: float
    y1: float


@dataclass
class Word:
    id: str
    page: int
    text: str
    box: Box
    confidence: float = 1.0
    struck: bool = False
    handwritten: bool = False
    # A legend entry's swatch colour, so a chart series read from one colour cannot carry another entry's name.
    colour: str | None = None


@dataclass
class Table:
    """Rows of cells, each cell the ids of the words in it. Row 0 holds the column headers; column 0 the row labels."""

    id: str
    page: int
    grid: list[list[list[str]]]


@dataclass
class Region:
    id: str
    page: int
    kind: RegionKind
    box: Box


@dataclass
class Page:
    number: int
    words: list[Word]
    tables: list[Table]
    regions: list[Region]
    # False when neither the text layer nor OCR gave any words: every field on it is unread, never guessed.
    readable: bool = True
    seconds: float = 0.0
    # Tables as Docling read them, before stacked statements were split apart.
    source_tables: int = 0
    # The page's size in the boxes' units, so a region can be cut out of a drawn page by fractions; 0 when unknown.
    width: float = 0.0
    height: float = 0.0
    problems: list[dict[str, str]] = field(default_factory=list[dict[str, str]])
