# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""How a chart's numbers are written, the same in a Word file and in PowerPoint."""

from __future__ import annotations

from collections.abc import Sequence


def number_format(values: Sequence[float]) -> str:
    """Thousands separated, with as many decimal places as the values need, four at most."""
    places = max((len(f"{v:.4f}".rstrip("0").split(".")[1]) for v in values), default=0)
    return "#,##0" + ("." + "0" * places if places else "")
