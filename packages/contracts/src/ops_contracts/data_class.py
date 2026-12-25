"""The data classes a record may carry and their order, lowest first: the one place that says which class is higher.
A tool module declares one, an agent's class is the highest among its tools, and a class nobody declared is never
read as the lowest."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Final, Literal, TypeGuard

DataClass = Literal["public", "internal", "confidential", "restricted"]

# Lowest first: a later class covers every earlier one.
DATA_CLASSES: Final[tuple[DataClass, ...]] = ("public", "internal", "confidential", "restricted")


def is_data_class(value: object) -> TypeGuard[DataClass]:
    return value in DATA_CLASSES


def rank(value: DataClass) -> int:
    """Where `value` stands in the order; a higher number is a higher class."""
    return DATA_CLASSES.index(value)


def highest(values: Iterable[object]) -> DataClass | None:
    """The highest class among `values`; None when none of them is a class, so nothing declared is not public."""
    return max((v for v in values if is_data_class(v)), key=rank, default=None)


def below(value: DataClass, floor: DataClass) -> bool:
    """Whether `value` is a lower class than `floor`."""
    return rank(value) < rank(floor)
