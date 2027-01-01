# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""Stored parts as this version reads them. A newer version may have stored a field that `pieces` does not name; it is
left out here, so that the item still opens. What a person or an assistant sends is read by `pieces` alone, which
refuses such a field."""

from __future__ import annotations

from collections.abc import Sequence
from copy import deepcopy
from typing import Any, NamedTuple

from pydantic import ValidationError

from ops_contracts import pieces as p


class Stored(NamedTuple):
    pieces: list[p.Piece]
    # False when something was left out: a save of `pieces` would lose it.
    whole: bool


def _drop(held: Any, loc: tuple[int | str, ...]) -> None:
    """Takes the field at `loc` out of `held`. A part's kind stands in `loc` after its place in a list, and is no step
    of its own."""
    listed = False
    for step in loc[:-1]:
        if not (listed and "kind" in held and step == held["kind"]):
            held = held[step]
        listed = isinstance(step, int)
    del held[loc[-1]]


def read(parts: Sequence[Any]) -> Stored:
    try:
        return Stored(p.PIECES.validate_python(parts), True)
    except ValidationError as error:
        unknown = [x["loc"] for x in error.errors() if x["type"] == "extra_forbidden"]
        if not unknown:
            raise
    left = deepcopy(list(parts))
    for loc in unknown:
        _drop(left, loc)
    return Stored(p.PIECES.validate_python(left), False)
