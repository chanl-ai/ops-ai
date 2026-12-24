"""The refusals of a knowledge base shared with named people, and the test for its owner level, in one place so every
route that meets such a base answers the same 403 `not_shared`."""

from __future__ import annotations

from typing import NoReturn

from ops_service_kit.errors import Forbidden

OWNER_LEVEL = "owner"


def refuse_base(name: str) -> NoReturn:
    """403 `not_shared`: the base exists for the caller's team, but its member list does not let them do this."""
    raise Forbidden(f"The knowledge base {name} is shared with named people only.", code="not_shared")


def refuse_source() -> NoReturn:
    """403 `not_shared` for a source no base reads, asked for by a role that reaches only what is shared with it."""
    raise Forbidden("That source is not shared with you.", code="not_shared")


def is_owner_level(level: str | None) -> bool:
    """Whether a base's grant is at `owner`, the level that may share the base and change its member list."""
    return level == OWNER_LEVEL
