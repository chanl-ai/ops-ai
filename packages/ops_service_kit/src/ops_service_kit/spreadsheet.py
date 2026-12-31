"""Text a spreadsheet opens as text."""

from __future__ import annotations


def csv_cell(value: object) -> str:
    """A CSV cell that a spreadsheet shows as text: one opening with =, +, -, @, a tab or a return would run as a
    formula, so it gains a leading quote."""
    text = "" if value is None else str(value)
    return f"'{text}" if text.startswith(("=", "+", "-", "@", "\t", "\r")) else text
