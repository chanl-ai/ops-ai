# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""The shapes ops_extract reads and builds, named once: a file's layout, a field's box, and what a team writes on a
document type (a field, a check across fields, a layout template). A read's scored answer is still `Json`.

A key a save check proves (`request_of`, `templates.problems`, `rules.problems`) has its type here; a key no check
proves, or one a team defines the values of, stays `JsonValue` and is narrowed where it is read, so a document saved
with an odd value is read and refused exactly as before. A stored document is read into these with
`ops_store.documents.stored`, which keeps the keys a shape does not name, so writing one back loses nothing."""

from __future__ import annotations

from typing import NotRequired, TypedDict, cast

from ops_service_kit.http import JsonValue

# [x0, top, x1, bottom] as fractions of the page from its top left, the reader's own boxes (`ops_ingest.reading`).
Rect = list[float]


class LayoutPage(TypedDict):
    number: int
    width: float | None
    height: float | None
    source: str
    # The clockwise turn that shows the page upright as drawn, when OCR read the whole page and recorded it.
    turn: NotRequired[int]
    # Why the page was not read; absent on a page that was read, and on one that was looked at and holds no words.
    unreadReason: NotRequired[str]


class LayoutCell(TypedDict):
    id: str
    row: int
    col: int
    rowSpan: int
    colSpan: int
    text: str
    box: Rect | None


class LayoutBlock(TypedDict):
    id: str
    page: int
    kind: str
    text: str
    box: Rect | None
    order: int
    # Only on a table.
    cells: NotRequired[list[LayoutCell]]


class LayoutWord(TypedDict):
    page: int
    text: str
    box: Rect
    conf: float


class Layout(TypedDict):
    """A file's layout (`ops_extract.layout.layout_of`), built from its reading each time and never stored."""

    engine: str
    pages: list[LayoutPage]
    blocks: list[LayoutBlock]
    words: list[LayoutWord]


class Box(TypedDict):
    """Where a field's value is on its page, one per line: fractions of the page from the top left."""

    page: int
    x: float
    y: float
    w: float
    h: float


class Located(TypedDict):
    """A field's boxes and the ids of the layout blocks (or table cells) its words are in."""

    boxes: list[Box]
    blocks: list[str]


class TemplateAnchor(TypedDict):
    """A label printed on the form, where the template expects it; one not `required` may be missing."""

    text: str
    box: Rect
    required: NotRequired[bool]


class TemplateZone(TypedDict):
    """Where a field's value is printed."""

    field: str
    box: Rect


class TemplatePage(TypedDict):
    page: int
    anchors: list[TemplateAnchor]
    zones: list[TemplateZone]


class Template(TypedDict):
    """A layout template as `ops_extract.templates.suggest` drafts it."""

    id: str
    pages: list[TemplatePage]


class DocumentKind(TypedDict):
    """A team's document type as classification is shown it."""

    id: str
    name: str
    description: str | None


class FieldDefinition(TypedDict):
    """A field a document type version (or an extraction request) asks for. `request_of` proves the key is text when
    it is saved. Its rules (`pattern`, `emptyWhen`, `keyField`, `clean`) are checked when saved too, but a type saved
    before a rule was checked, or edited by hand, may hold another value, so they are narrowed where they are read
    with the rest of the team's keys."""

    key: str
    label: NotRequired[JsonValue]
    # One of FIELD_TYPES, or empty for text.
    type: NotRequired[JsonValue]
    description: NotRequired[JsonValue]
    required: NotRequired[JsonValue]
    alwaysReview: NotRequired[JsonValue]
    keyField: NotRequired[JsonValue]
    reviewBelow: NotRequired[JsonValue]
    # MDY or DMY, set on every date field from its version.
    dateOrder: NotRequired[JsonValue]
    # An enum's values, the team's own.
    options: NotRequired[JsonValue]
    pattern: NotRequired[JsonValue]
    emptyWhen: NotRequired[JsonValue]
    clean: NotRequired[JsonValue]
    # A group's or list's own fields (GROUP, LIST); `shape_problems` proves them when saved.
    fields: NotRequired[JsonValue]


class Check(TypedDict):
    """A check across a version's fields (`ops_extract.rules`): `rules.problems` proves the kind when it is saved."""

    id: JsonValue
    kind: str
    # sum: the parts and the field they add up to.
    fields: NotRequired[JsonValue]
    equals: NotRequired[JsonValue]
    tolerance: NotRequired[JsonValue]
    # before: the field that must not come after the other.
    earlier: NotRequired[JsonValue]
    later: NotRequired[JsonValue]
    # rows_sum, running_balance and ordered: the rows read, as `lines[*]` or one column `lines[*].amount`.
    rows: NotRequired[JsonValue]
    # running_balance: the header balances and the row's columns (`amount`, or `credit` and `debit`).
    opening: NotRequired[JsonValue]
    closing: NotRequired[JsonValue]
    balance: NotRequired[JsonValue]
    amount: NotRequired[JsonValue]
    credit: NotRequired[JsonValue]
    debit: NotRequired[JsonValue]
    # format and required_if: the leaf checked, its pattern, and the leaf whose value makes it required.
    field: NotRequired[JsonValue]
    pattern: NotRequired[JsonValue]
    when: NotRequired[JsonValue]
    # judge or review (rules.action gives the default per kind).
    onFail: NotRequired[JsonValue]


class SavedAnchor(TypedDict):
    # Any value whose text is not blank; `templates.problems` reads it as text.
    text: JsonValue
    box: Rect
    required: NotRequired[JsonValue]


class SavedTemplatePage(TypedDict):
    # Numbered from 1; a page without one is page 1.
    page: NotRequired[int]
    anchors: list[SavedAnchor]
    # `templates.problems` reads any empty value as no zones ("", {}, 0, false), so each is read the same way; a zone
    # is {field, box}.
    zones: NotRequired[JsonValue]


class SavedTemplate(TypedDict):
    """A layout template saved on a document type version, as `templates.problems` lets it be saved. One carried to a
    version that lacks a field it reads carries `needsRebuild` and is never matched."""

    id: str
    pages: list[SavedTemplatePage]
    # Read for truth only, as every reader of a saved template reads it.
    needsRebuild: NotRequired[JsonValue]


# A field that holds other fields: a group (one object of them) or a list (rows of them). Kept apart from the leaf
# types in `ops_contracts.field_values.FIELD_TYPES`, which case types share and must not gain these.
GROUP = "group"
LIST = "list"
CONTAINERS = (GROUP, LIST)
# Counted on the shape, not on rows: how deep groups and lists nest, the leaves of one type, the columns of one list.
MAX_DEPTH = 3
MAX_LEAVES = 150
MAX_COLUMNS = 30
# A key inside a nested shape cannot hold the path's own marks.
_PATH_MARKS = frozenset(".[]*")


def kind_of(field: FieldDefinition) -> str:
    return str(field.get("type") or "text")


def children(field: FieldDefinition) -> list[FieldDefinition]:
    """A group's or list's own fields; none for a leaf or a malformed container (refused when saved)."""
    held = field.get("fields")
    if kind_of(field) not in CONTAINERS or not isinstance(held, list):
        return []
    return [cast(FieldDefinition, f) for f in held if isinstance(f, dict) and isinstance(f.get("key"), str)]


def nested(fields: list[FieldDefinition]) -> bool:
    return any(kind_of(f) in CONTAINERS for f in fields)


def leaves(fields: list[FieldDefinition], prefix: str = "") -> list[tuple[str, FieldDefinition]]:
    """Every leaf with its path, a list's rows written `[*]`: `bill_to.name`, `line_items[*].amount`."""
    out: list[tuple[str, FieldDefinition]] = []
    for f in fields:
        path = f"{prefix}{f['key']}"
        kind = kind_of(f)
        if kind == GROUP:
            out += leaves(children(f), f"{path}.")
        elif kind == LIST:
            out += leaves(children(f), f"{path}[*].")
        else:
            out.append((path, f))
    return out


def shape_problems(
    fields: list[JsonValue], *, many: bool, leaf_types: tuple[str, ...], capped: bool = True
) -> list[str]:
    """Every way a type's shape is refused, each naming its path, so one answer lists them all: an unknown type, a
    key named twice at one level, a group or list with no fields, nesting deeper than MAX_DEPTH, a list wider than
    MAX_COLUMNS, more than MAX_LEAVES leaves (unless not `capped`: a flat type saved before the cap still reads), or a
    group or list on a type reading several records."""
    problems: list[str] = []
    count = 0

    def walk(level: list[JsonValue], prefix: str, depth: int, inside: bool) -> None:
        nonlocal count
        seen: set[str] = set()
        for one in level:
            key = one.get("key") if isinstance(one, dict) else None
            if not isinstance(one, dict) or not isinstance(key, str) or not key:
                problems.append(f"{prefix or '(top)'}: every field has a key")
                continue
            path = f"{prefix}{key}"
            if key in seen:
                problems.append(f"{path}: named twice")
            seen.add(key)
            kind = str(one.get("type") or "text")
            nested_here = kind in CONTAINERS
            if (inside or nested_here) and _PATH_MARKS & set(key):
                problems.append(f"{path}: a key inside a group or list has no . [ ] or *")
            if not nested_here:
                if kind not in leaf_types:
                    problems.append(f"{path}: type {kind!r}; types are {', '.join((*leaf_types, *CONTAINERS))}")
                count += 1
                continue
            if many:
                problems.append(f"{path}: a type reading several records takes no group or list")
                continue
            if depth + 1 > MAX_DEPTH:
                problems.append(f"{path}: groups and lists nest at most {MAX_DEPTH} levels")
                continue
            inner = one.get("fields")
            if not isinstance(inner, list) or not inner:
                problems.append(f"{path}: a {kind} has at least one field")
                continue
            if kind == LIST and len(cast(list[JsonValue], inner)) > MAX_COLUMNS:
                problems.append(f"{path}: a list has at most {MAX_COLUMNS} columns")
            walk(cast(list[JsonValue], inner), f"{path}[*]." if kind == LIST else f"{path}.", depth + 1, True)

    walk(fields, "", 0, False)
    if capped and count > MAX_LEAVES:
        problems.append(f"(top): a type has at most {MAX_LEAVES} fields, counting those inside groups and lists")
    return problems


# JSON Schema keywords a type's fields cannot hold, each refused by its JSON Pointer rather than dropped, so an
# imported type never reads less than the schema said.
REFUSED_KEYWORDS = (
    "oneOf", "anyOf", "allOf", "not", "if", "then", "else", "patternProperties", "prefixItems", "dependentSchemas",
)  # fmt: skip
_SCALARS = {"string": "text", "number": "number", "integer": "number"}


def from_json_schema(schema: JsonValue) -> tuple[list[JsonValue], list[str]]:
    """A type's fields made from a JSON Schema object, and every keyword refused, as `<pointer>/<keyword>`. An object
    becomes a group, an array of objects a list, an array of scalars a list of one `value` column; `format: date` or
    `date-time` makes a date, `enum` an enum with its options, a boolean a true-or-false field; `title` is the
    label and `required` marks the field. `$ref` reads only the schema's own `$defs` or `definitions`."""
    problems: list[str] = []
    root = schema if isinstance(schema, dict) else {}

    def resolved(node: JsonValue, at: str) -> dict[str, JsonValue] | None:
        if not isinstance(node, dict):
            problems.append(f"{at}: is not a schema")
            return None
        ref = node.get("$ref")
        if ref is None:
            return node
        parts = str(ref).split("/")
        target: JsonValue = root
        if len(parts) == 3 and parts[0] == "#" and parts[1] in ("$defs", "definitions"):
            target = cast(dict[str, JsonValue], root.get(parts[1]) or {}).get(parts[2])
        if len(parts) != 3 or parts[0] != "#" or not isinstance(target, dict) or "$ref" in target:
            problems.append(f"{at}/$ref: only a reference into this schema's own $defs is read")
            return None
        return target

    def refused(node: dict[str, JsonValue], at: str) -> bool:
        bad = [k for k in REFUSED_KEYWORDS if k in node]
        if isinstance(node.get("additionalProperties"), dict):
            bad.append("additionalProperties")
        problems.extend(f"{at}/{k}" for k in bad)
        return bool(bad)

    def props(node: dict[str, JsonValue], at: str) -> list[JsonValue]:
        held = node.get("properties")
        if not isinstance(held, dict) or not held:
            problems.append(f"{at}/properties: an object names its properties")
            return []
        needed = node.get("required")
        must = {str(k) for k in needed} if isinstance(needed, list) else set[str]()
        out: list[JsonValue] = []
        for key, sub in held.items():
            one = field(key, sub, f"{at}/properties/{key}")
            if one is not None:
                if key in must:
                    one["required"] = True
                out.append(one)
        return out

    def field(key: str, raw: JsonValue, at: str) -> dict[str, JsonValue] | None:
        node = resolved(raw, at)
        if node is None or refused(node, at):
            return None
        out: dict[str, JsonValue] = {"key": key}
        if isinstance(node.get("title"), str):
            out["label"] = node["title"]
        if isinstance(node.get("description"), str):
            out["description"] = node["description"]
        kind = node.get("type")
        if isinstance(kind, list):
            kinds = [k for k in kind if k != "null"]
            kind = kinds[0] if len(kinds) == 1 else kind
        if isinstance(node.get("enum"), list):
            return {**out, "type": "enum", "options": [str(v) for v in cast(list[JsonValue], node["enum"])]}
        if kind == "object":
            return {**out, "type": GROUP, "fields": props(node, at)}
        if kind == "array":
            items = resolved(node.get("items"), f"{at}/items")
            if items is None or refused(items, f"{at}/items"):
                return None
            if items.get("type") == "object":
                return {**out, "type": LIST, "fields": props(items, f"{at}/items")}
            column = field("value", items, f"{at}/items")
            return None if column is None else {**out, "type": LIST, "fields": [column]}
        if kind == "boolean":
            return {**out, "type": "boolean"}
        if kind == "string" and node.get("format") in ("date", "date-time"):
            return {**out, "type": "date"}
        if isinstance(kind, str) and kind in _SCALARS:
            return {**out, "type": _SCALARS[kind]}
        problems.append(f"{at}/type: one of object, array, string, number, integer or boolean")
        return None

    top = resolved(schema, "")
    if top is None or refused(top, ""):
        return [], problems
    if top.get("type") != "object":
        return [], [*problems, "/type: the schema is an object"]
    return props(top, ""), problems
