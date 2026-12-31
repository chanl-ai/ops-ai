# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""A reply about a chosen part may write only that part. The result of its save is judged against the revision it was
applied to, not its operations, so no way of writing an edit gets around the limit and nothing a person typed counts."""

from __future__ import annotations

import json
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher

from ops_contracts import pieces as p
from ops_files.store.written import TurnVersion
from ops_files.written_edits import Edited
from ops_service_kit.errors import Unprocessable
from ops_service_kit.http import JsonValue

# The most ids a refusal names.
SAID = 20
# What holds other parts: columns name theirs as `parent`, and a slide lists its elements.
type Listing = dict[str, list[str]]


@dataclass(frozen=True)
class _Laid:
    # Each part's own content, without the parts it holds.
    content: dict[str, str]
    # The list each part stands in ('' for the item's own), and each list's ids in order.
    held_in: dict[str, str]
    lists: Listing


def _laid(pieces: Sequence[p.Piece]) -> _Laid:
    content: dict[str, str] = {}
    held_in: dict[str, str] = {}
    lists: Listing = {}

    def put(piece: p.Piece, holder: str) -> None:
        uid = str(piece.id)
        own = piece.wire()
        own.pop("elements", None)
        content[uid] = json.dumps(own, sort_keys=True)
        held_in[uid] = holder
        lists.setdefault(holder, []).append(uid)
        if isinstance(piece, p.Slide):
            for element in piece.elements:
                put(element, uid)

    for piece in pieces:
        put(piece, f"{piece.parent}/{piece.column}" if piece.parent is not None else "")
    return _Laid(content, held_in, lists)


def _under(laid: _Laid, chosen: Collection[str]) -> set[str]:
    """`chosen` with the parts they hold: those in chosen columns, those on a chosen slide."""
    inside = {uid for uid, holder in laid.held_in.items() if holder.split("/")[0] in chosen}
    return set(chosen) | inside


def _moved(before: Sequence[str], after: Sequence[str]) -> set[str]:
    """The ids of two orders of the same parts that are not in the longest run they keep."""
    same = SequenceMatcher(a=before, b=after, autojunk=False).get_matching_blocks()
    kept = {before[i] for block in same for i in range(block.a, block.a + block.size)}
    return set(before) - kept


type Sides = list[tuple[str | None, str | None]]


def _sides(order: Sequence[str], old: Collection[str]) -> Sides:
    """For each place of `order`, the nearest part of `old` to its left and to its right."""

    def nearest(run: Sequence[str]) -> list[str | None]:
        out: list[str | None] = []
        last: str | None = None
        for uid in run:
            out.append(last)
            if uid in old:
                last = uid
        return out

    return list(zip(nearest(order), nearest(order[::-1])[::-1], strict=True))


def _taken(before: Sequence[str], after: Sequence[str], gone: Collection[str]) -> list[bool]:
    """For each place of `after`, whether a part there stands where this save removed one of `gone`."""
    kept = set(after)
    # Whether, reading `before` from here, one of `gone` comes before a part that is still in the list.
    from_here = [False] * (len(before) + 1)
    for i in range(len(before) - 1, -1, -1):
        from_here[i] = before[i] in gone or (before[i] not in kept and from_here[i + 1])
    at = {uid: i for i, uid in enumerate(before)}
    out: list[bool] = []
    start = 0
    for uid in after:
        out.append(from_here[start])
        if uid in at:
            start = at[uid] + 1
    return out


def _parts_outside(before: _Laid, after: _Laid, chosen: Collection[str], added: Collection[str]) -> set[str]:
    free = _under(before, chosen) | _under(before, added)
    old, new = set(before.content), set(after.content) - set(before.content)
    stay = old - free
    out = {uid for uid in stay if uid not in after.content}
    out |= {
        uid
        for uid in stay & set(after.content)
        if (before.content[uid], before.held_in[uid]) != (after.content[uid], after.held_in[uid])
    }
    # The order of what may not be written, list by list, leaving out what is already named.
    for holder, order in before.lists.items():
        was = [uid for uid in order if uid in stay and uid not in out]
        kept = set(was)
        out |= _moved(was, [uid for uid in after.lists.get(holder, []) if uid in kept])
    gone = free - set(after.content)
    # A part already named does not make its chosen neighbour look moved.
    still = stay - out
    stood, stands = _standing(before, still), _standing(after, still)
    for holder, order in after.lists.items():
        # Inside chosen columns or a chosen slide, anywhere is beside.
        inside = holder.split("/")[0] in chosen or holder.split("/")[0] in new
        if inside:
            continue
        sides = _sides(order, old)
        taken = _taken(before.lists.get(holder, []), order, gone)
        for n, uid in enumerate(order):
            left, right = sides[n]
            if uid in new:
                if not (left in free or right in free or taken[n]):
                    out.add(uid)
            # A chosen part is not its own neighbour.
            elif uid in free and stood[uid] != stands[uid] and not (left in free or right in free):
                out.add(uid)
    return out


def _standing(laid: _Laid, stay: Collection[str]) -> dict[str, tuple[str, str | None]]:
    """Where each part stands, told by its list and the last part before it that may not be written."""
    out: dict[str, tuple[str, str | None]] = {}
    for holder, order in laid.lists.items():
        last: str | None = None
        for uid in order:
            out[uid] = (holder, last)
            if uid in stay:
                last = uid
    return out


def _outside_after(before: _Laid, after: _Laid, anchor: str, added: Collection[str]) -> set[str]:
    """For "add after this part": only new parts, each directly after it or after one this reply added."""
    free = _under(before, added)
    old = set(before.content)
    out = _parts_outside(before, after, set[str](), added) & old
    for order in after.lists.values():
        left: str | None = None
        for uid in order:
            if uid in old:
                left = uid
                continue
            if left is None or (left != anchor and left not in free):
                out.add(uid)
    return out


def _sources_by_part(sources: Sequence[Mapping[str, JsonValue]]) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for entry in sources:
        source = json.dumps({k: v for k, v in entry.items() if k != "pieces"}, sort_keys=True)
        named = entry["pieces"] if isinstance(entry["pieces"], list) else []
        for uid in named:
            out.setdefault(str(uid), set()).add(source)
    return out


def outside(
    before: Edited,
    after: Edited,
    *,
    only_pieces: Sequence[str] | None,
    only_after: str | None,
    added: Collection[str],
    sources: tuple[Sequence[Mapping[str, JsonValue]], Sequence[Mapping[str, JsonValue]]],
) -> list[str]:
    """The ids the save wrote that the limit does not allow, parts in their order, then the page, facts and look.
    `before` is the newest revision as an Edited, and `added` the parts this reply added in earlier saves."""
    was, now = _laid(before.pieces), _laid(after.pieces)
    found: set[str] = set()
    free = _under(was, added)
    if only_pieces is not None:
        free |= _under(was, only_pieces)
        found |= _parts_outside(was, now, only_pieces, added)
    if only_after is not None:
        found |= _outside_after(was, now, only_after, added)
    held, sent = (_sources_by_part(x) for x in sources)
    found |= {uid for uid in was.content if uid not in free and held.get(uid) != sent.get(uid)}
    ordered = [uid for uid in [*was.content, *now.content] if uid in found]
    settings: list[str] = []
    if before.page != after.page:
        settings.append("page")
    settings += sorted(f"field.{n}" for n in {*before.facts, *after.facts} if before.facts.get(n) != after.facts.get(n))
    if before.theme != after.theme:
        settings.append("theme")
    return [*dict.fromkeys(ordered), *settings]


def added_by(versions: Sequence[TurnVersion]) -> set[str]:
    """The parts a reply added in the saves it has made. Its Undo brings parts back, which adds none."""
    own = (v for v in versions if v.author_kind != "undo")
    return {uid for v in own for uid, change in v.changes.items() if change["before"] is None}


def refusal(found: Sequence[str], only_pieces: Sequence[str] | None, only_after: str | None) -> Unprocessable:
    """What the assistant is told, so that it neither widens its change nor gives the whole of it up."""
    named = ", ".join(found[:SAID]) + (f" and {len(found) - SAID} more" if len(found) > SAID else "")
    if only_after is not None:
        chose = (
            f"The person asked for something new right after {only_after}, so only parts added directly there may "
            "change in this document."
        )
        again = "You may send those parts again on their own."
    else:
        ids = ", ".join((only_pieces or [])[:SAID])
        chose = f"The person chose {ids} for this message, so only that may change in this document."
        again = f"You may send the change to {ids} again on its own."
    said = (
        f"{chose} These are outside it: {named}. Nothing was saved. {again} Do not change anything else. If what "
        "they asked needs more, say which part it needs and ask them to send the message without a chosen part."
    )
    # The shape every refusal of an edit answers in: the ids stand in `piece`.
    details = {"piece": ", ".join(found[:SAID]), "reason": "outside the chosen part", "field": None}
    return Unprocessable(said, code="outside_choice", details=details)
