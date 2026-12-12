"""What the model is asked and how its answer is checked against the schema, the same for every caller."""

from __future__ import annotations

import json
from typing import Any, cast

import jsonschema

from ops_extract.checks import answer_schema, records_schema
from ops_extract.shapes import CONTAINERS, LIST, FieldDefinition, children, kind_of
from ops_service_kit.http import Json, JsonValue

# Readers on page images and the judge kept the printed label with the value ("Tel (555) 0149-9650", "Receipt
# ZZ-RC-3180179", "Paid DEBIT **** 1800") where the Markdown reader did not; every reader and the judge get this line.
LABEL_RULE = (
    "A value is given without its printed label or caption: for 'Tel (555) 0149-9650' the value is '(555) 0149-9650' "
    "and for 'Receipt No. ZZ-RC-31' it is 'ZZ-RC-31'; the quote keeps the label."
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
                    "type": {"type": "string", "enum": ["text", "number", "money", "date", "enum"]},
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


def reask(user: str, errors: list[str]) -> str:
    """The one re-ask after an answer that did not match the schema (Instructor's pattern)."""
    return f"{user}\n\nYour last answer did not match the schema:\n" + "\n".join(errors)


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
    validator = cast(Any, jsonschema.Draft202012Validator(schema))
    empty = ["(root): the reply is empty"] if answer == {} and schema.get("properties") else []
    return [
        *empty,
        *(f"{'/'.join(str(p) for p in e.path) or '(root)'}: {e.message}" for e in validator.iter_errors(answer)),
    ][:20]
