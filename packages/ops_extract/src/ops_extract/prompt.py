"""What the model is asked and how its answer is checked against the schema, the same for every caller."""

from __future__ import annotations

import copy
import json
from collections.abc import Sequence
from typing import Any, cast

import jsonschema

from ops_contracts.field_values import FIELD_TYPES
from ops_extract.checks import Place, answer_schema, records_schema, unread_amounts
from ops_extract.shapes import CONTAINERS, LIST, FieldDefinition, children, kind_of
from ops_service_kit.http import Json, JsonValue

# Readers on page images and the judge kept the printed label with the value (a phone with its "Tel", a receipt
# number with its "Receipt") where the Markdown reader did not; every reader and the judge get this line.
LABEL_RULE = (
    "A value is given without its printed label or caption: for 'Phone: 020 7946 0321' the value is '020 7946 0321' "
    "and for 'Order No. A-1042' it is 'A-1042'; the quote keeps the label."
)
SYSTEM = (
    "You read a document and fill the fields asked for. For each field give its value as the document writes it, "
    "the exact words from the page that contain it (copied, not paraphrased), and the page number. When the document "
    f"does not give a field, answer null for its value, quote and page. {LABEL_RULE} Answer only with JSON for the "
    "schema."
)


PROPOSE_SYSTEM = (
    "You read the first pages of a document of a kind nobody has described yet and propose the fields worth reading "
    "from documents like it: the ones a person would type into a system, each with a short key in snake_case, a label, "
    "its type and a one-line description, and a short name for the kind of document. Propose fields, not values. "
    "Answer only with JSON for the schema."
)
# A proposal in the shape a document type's fields take, so it can be saved as one with no change.
PROPOSAL_SCHEMA: Json = {
    "type": "object",
    "required": ["name", "fields"],
    "properties": {
        "name": {"type": "string"},
        "fields": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["key", "label", "type"],
                "properties": {
                    "key": {"type": "string"},
                    "label": {"type": "string"},
                    "type": {"type": "string", "enum": [*FIELD_TYPES]},
                    "description": {"type": "string"},
                    "options": {"type": "array", "items": {"type": "string"}},
                },
            },
        },
    },
}


def propose_prompt(texts: list[str], *, hint: str | None = None) -> str:
    """The first pages of the document, with what the person said it is when they said."""
    said = f"The person reading it says it is {hint}.\n\n" if hint else ""
    document = "\n\n".join(f"Page {i}:\n{t}" for i, t in enumerate(texts, start=1))
    return f"{said}Document:\n{document}"


def schema_for(fields: list[FieldDefinition], *, many: bool) -> Json:
    return records_schema(fields) if many else answer_schema(fields)


def wanted(fields: list[FieldDefinition], indent: str = "") -> str:
    """One line per field with its type and description; a group's or list's fields indented under it."""
    lines: list[str] = []
    for f in fields:
        kind = kind_of(f)
        how = " (each row: one quote and page for the row, then its cells' values)" if kind == LIST else ""
        lines.append(
            f"{indent}- {f['key']} ({kind}{', required' if f.get('required') else ''}){how}"
            f"{': ' + str(f.get('description')) if f.get('description') else ''}"
        )
        if kind in CONTAINERS:
            lines.append(wanted(children(f), indent + "  "))
    return "\n".join(lines)


def told(instructions: str | None) -> str:
    """What the document type tells every reader of its kind; nothing when it says nothing."""
    return f"\n\nInstructions for this kind of document:\n{instructions}" if instructions else ""


def user_prompt(
    fields: list[FieldDefinition],
    texts: dict[int, str],
    *,
    many: bool,
    examples: list[Json] | None = None,
    instructions: str | None = None,
) -> str:
    """The fields wanted, each with its type and description, the type's instructions, the corrections people made on
    earlier documents of the kind, then the document page by page."""
    document = "\n\n".join(f"Page {n}:\n{t}" for n, t in sorted(texts.items()))
    each = "\n\nThe document may name several; answer one record per one it names, in its order." if many else ""
    return f"Fields:\n{wanted(fields)}{each}{told(instructions)}{taught(examples)}\n\nDocument:\n{document}"


def taught(examples: list[Json] | None) -> str:
    """Corrections people made on earlier documents of this kind, each the field, the line it was printed on and the
    value it should have been, so the model reads the same kind of line the same way; nothing when there are none."""
    if not examples:
        return ""
    lines: list[str] = []
    for e in examples:
        printed = f'printed "{e["line"]}" ' if e.get("line") else ""
        lines.append(f"- {e['field']}: {printed}is {json.dumps(e['value'], ensure_ascii=False)}")
    return (
        "\n\nPeople corrected these fields on earlier documents of this kind; read the same kind of line the same "
        "way:\n" + "\n".join(lines)
    )


def reread(
    fields: list[FieldDefinition],
    texts: dict[int, str],
    failures: dict[str, tuple[JsonValue, str]],
    examples: list[Json] | None = None,
    instructions: str | None = None,
) -> str:
    """The one targeted re-read: only the fields that failed a rule, each with what was read and why it
    failed, then the document again."""
    why = "\n".join(f"- {key}: {said!r} {reason}" for key, (said, reason) in failures.items())
    asked = user_prompt(fields, texts, many=False, examples=examples, instructions=instructions)
    again = "These values were read before and failed a check. Read each again from the page, exactly as printed"
    return f"{asked}\n\n{again}:\n{why}"


def reask(user: str, errors: list[str], held: JsonValue = None, bad: dict[Place, list[int]] | None = None) -> str:
    """The one re-ask after an answer that did not match the schema (Instructor's pattern). When only rows of a list
    were wrong (`bad_rows`), it also shows those rows as they were given and asks for just them, so a long list's good
    rows are not written out again; `repaired` puts the new rows back."""
    asked = f"{user}\n\nYour last answer did not match the schema:\n" + "\n".join(errors)
    if not bad:
        return asked
    shown: list[str] = []
    for where, indexes in bad.items():
        rows = _rows(held, where) or []
        shown += [
            f"- {_label(where)} row {i + 1}: {json.dumps(rows[i], ensure_ascii=False)}"
            for i in indexes
            if i < len(rows)
        ]
    return (
        f"{asked}\n\nAnswer again with every field as before, except that each list holds only the rows below, "
        "corrected, in this order. The rows as you gave them:\n" + "\n".join(shown)
    )


def _in_rows(path: Sequence[str | int]) -> tuple[Place, int, Place] | None:
    """A failure path that runs through a list's rows: the path to the list, the row's index from 0 and the rest of the
    path (`cells`, then a column key). None for anything else. A field named rows is a key, so only the word `rows` with
    an index after it counts."""
    for i in range(len(path) - 1):
        at = path[i + 1]
        if path[i] == "rows" and isinstance(at, int):
            return tuple(path[:i]), at, tuple(path[i + 2 :])
    return None


def _label(where: Place) -> str:
    return "/".join(str(p) for p in where) or "list"


def _said(e: jsonschema.ValidationError) -> str:
    """One failure as the model and a person read it. A failure inside a list names the list, the row counted from 1 as
    a person counts and the column key, so the row can be found on the page; anything else keeps its path."""
    path = list(e.path)
    found = _in_rows(path)
    if found is None:
        return f"{'/'.join(str(p) for p in path) or '(root)'}: {e.message}"
    where, row, rest = found
    column = f", column {rest[1]}" if len(rest) > 1 and rest[0] == "cells" else ""
    return f"{_label(where)} row {row + 1}{column}: {e.message}"


def _failures(answer: JsonValue, schema: Json) -> list[jsonschema.ValidationError]:
    """What the schema refuses, then each number or money cell of a row that holds a note (`checks.unread_amounts`)."""
    refused = list(cast(Any, jsonschema.Draft202012Validator(schema)).iter_errors(answer))
    notes = [
        jsonschema.ValidationError(
            f"{text!r} is not an amount: copy it as printed, or null when the page gives none", path=at
        )
        for at, text in unread_amounts(answer, schema)
    ]
    return [*refused, *notes]


def mended(fields: list[FieldDefinition], answer: JsonValue) -> JsonValue:
    """The answer with two slips in list rows undone, so a reply that gives every cell is not failed for its wrapping:
    a key that is blank beside a row's quote, page and cells, and a row's cells given as a one-item list. Measured on
    the structured set, where each failed a whole document as schema_error. Anything else is left for the schema."""
    if not isinstance(answer, dict):
        return answer
    out = dict(answer)
    for f in fields:
        got = out.get(f["key"])
        if kind_of(f) == LIST and isinstance(got, dict) and isinstance(got.get("rows"), list):
            rows: list[JsonValue] = []
            for given in cast(list[JsonValue], got["rows"]):
                if not isinstance(given, dict):
                    rows.append(given)
                    continue
                kept: Json = {k: v for k, v in given.items() if k.strip()}
                cells = kept.get("cells")
                if isinstance(cells, list) and len(cells) == 1 and isinstance(cells[0], dict):
                    kept["cells"] = cells[0]
                rows.append(kept)
            out[f["key"]] = {**got, "rows": rows}
        elif kind_of(f) in CONTAINERS and kind_of(f) != LIST:
            out[f["key"]] = mended(children(f), got)
    return out


def schema_errors(answer: JsonValue, schema: Json) -> list[str]:
    """Why the answer does not fit the schema. An empty object counts as unfit when the schema names any property:
    the model client turns a reply that is not JSON into {}, which would otherwise pass as a read that found nothing."""
    empty = ["(root): the reply is empty"] if answer == {} and schema.get("properties") else []
    return [*empty, *(_said(e) for e in _failures(answer, schema))][:20]


def bad_rows(answer: JsonValue, schema: Json) -> dict[Place, list[int]] | None:
    """The rows an unfit answer got wrong, by list and from 0. None when it also failed anywhere else (a field outside a
    list, a list that is not a list, an empty reply): that answer is asked again whole."""
    rows: dict[Place, set[int]] = {}
    for e in _failures(answer, schema):
        found = _in_rows(list(e.path))
        if found is None:
            return None
        rows.setdefault(found[0], set()).add(found[1])
    return {where: sorted(at) for where, at in rows.items()} or None


def _rows(answer: JsonValue, where: Place) -> list[JsonValue] | None:
    node = answer
    for step in where:
        if isinstance(node, dict) and isinstance(step, str):
            node = node.get(step)
        elif isinstance(node, list) and isinstance(step, int) and step < len(node):
            node = node[step]
        else:
            return None
    held = node.get("rows") if isinstance(node, dict) else None
    return held if isinstance(held, list) else None


def repaired(first: JsonValue, reply: JsonValue, bad: dict[Place, list[int]]) -> JsonValue:
    """The first answer with its bad rows replaced by the repair ask's. The reply is read as the rows asked for, in
    order, or as the whole list with each bad row at its own number; the first answer's good rows and fields stay. A
    reply that is neither is not trusted to be the list, and the first answer comes back to fail the check again, so a
    short reply never drops rows."""
    merged = copy.deepcopy(first)
    for where, indexes in bad.items():
        mine, theirs = _rows(merged, where), _rows(reply, where)
        if mine is None or theirs is None:
            return first
        if len(theirs) == len(indexes):
            swaps = list(zip(indexes, theirs, strict=True))
        elif len(theirs) == len(mine):
            swaps = [(i, theirs[i]) for i in indexes]
        else:
            return first
        for i, row in swaps:
            mine[i] = row
    return merged
