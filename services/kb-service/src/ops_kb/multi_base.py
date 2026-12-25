"""One search over several knowledge bases: each keeps its own lanes, floors, weight and piece limit, and its own
rewrite instruction; the pieces are ranked in one list."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from pydantic import JsonValue

from ops_service_kit.errors import ValidationFailed
from ops_service_kit.settings import Settings

from .retrieval import Passage, Search
from .store.knowledge import BaseRow

# At most this many rewrites in one search: each is a model call inside the caller's wait.
REWRITES_PER_CALL = 3


def check_count(kb_ids: Sequence[str]) -> None:
    most = Settings().kb_bases_per_call
    if len(set(kb_ids)) > most:
        raise ValidationFailed(f"Search at most {most} knowledge bases in one call.", code="too_many_bases")


def rewrite_groups(
    bases: Sequence[tuple[BaseRow, Mapping[str, JsonValue]]], default_alias: str
) -> list[tuple[str, str, list[str]]]:
    """(model alias, instruction, base ids) for each distinct rewrite the bases ask for, in the caller's order."""
    groups: dict[tuple[str, str], list[str]] = {}
    for base, settings in bases:
        if settings.get("rewrite") != "rewrite":
            continue
        key = (str(settings.get("queryModel") or default_alias), str(settings.get("rewriteInstructions") or ""))
        groups.setdefault(key, []).append(base.id)
    return [(alias, instruction, ids) for (alias, instruction), ids in groups.items()]


def within_caps(passages: Sequence[Passage], how: Search) -> list[Passage]:
    """The best pieces up to the call's limit, none of the bases giving more than its own."""
    taken: dict[str, int] = {}
    out: list[Passage] = []
    for p in passages:
        if len(out) == how.limit:
            break
        if taken.get(p.kb_id, 0) < how.rule(p.kb_id).limit:
            taken[p.kb_id] = taken.get(p.kb_id, 0) + 1
            out.append(p)
    return out
