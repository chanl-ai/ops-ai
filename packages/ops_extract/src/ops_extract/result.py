"""The scored answer to an extraction: every field checked (checks.score) and whether a person must look, in the shape
workflows read (`fields`, `needsReview`, `floor`, `schema`, and `records`/`count` for several records)."""

from __future__ import annotations

from typing import Literal

from ops_extract.checks import score
from ops_extract.shapes import GROUP, LIST, FieldDefinition, children, kind_of
from ops_service_kit.http import Json, JsonList, JsonValue
from ops_service_kit.narrow import an_object, entries, json_object

Status = Literal["ok", "review"]


def asked(fields: list[FieldDefinition]) -> list[Json]:
    """The fields asked for, so a person checking the read sees each one's label and type, not only its key. A field
    the document type marks `keyField` keeps the mark, so the check asks for it on its own."""
    out: list[Json] = []
    for f in fields:
        one: Json = {
            "key": f["key"],
            "label": str(f.get("label") or f["key"]),
            "type": f.get("type"),
            "required": bool(f.get("required")),
        }
        if f.get("keyField") is True:
            one["keyField"] = True
        if kind_of(f) in (GROUP, LIST):
            one["fields"] = [*asked(children(f))]
        out.append(one)
    return out


def scored(
    fields: list[FieldDefinition],
    answer: JsonValue,
    texts: dict[int, str],
    ocr_pages: set[int],
    *,
    file_id: str,
    many: bool,
    review_below: float | None,
    floor: float,
    word_confidence: dict[int, dict[str, float]] | None = None,
) -> tuple[Status, Json]:
    """`answer` has passed the schema; `review` when any field (or record) needs a person."""

    def leaf(f: FieldDefinition, said: Json | None) -> Json:
        return score(
            f, said, texts, ocr_pages, file_id=file_id, schema_below=review_below, floor=floor,
            word_confidence=word_confidence,
        )  # fmt: skip

    def walk(f: FieldDefinition, said: JsonValue, path: str, row: Json | None) -> tuple[Json, list[str]]:
        """A field's result and the paths in it that need a person. A leaf in a row is scored on the row's quote and
        page; a group carries `value` (the plain object of its fields) and `fields`; a list `value` (plain rows) and
        `rows`, each row's `cells` scored as leaves."""
        kind = kind_of(f)
        if kind == GROUP:
            found = said if isinstance(said, dict) else {}
            detail: Json = {}
            flagged: list[str] = []
            for c in children(f):
                detail[c["key"]], under = walk(c, found.get(c["key"]), f"{path}.{c['key']}", row)
                flagged += under
            plain: Json = {k: json_object(r).get("value") for k, r in detail.items()}
            return {"value": plain, "fields": detail, "needsReview": bool(flagged)}, flagged
        if kind == LIST:
            given = said.get("rows") if isinstance(said, dict) else None
            rows: JsonList = []
            flagged = []
            for i, one_row in enumerate(entries(given)):
                held = an_object(one_row, f"a row of {path}")
                cells_said = held.get("cells")
                cells_found = cells_said if isinstance(cells_said, dict) else {}
                at: Json = {"quote": held.get("quote"), "page": held.get("page")}
                cells: Json = {}
                for c in children(f):
                    cells[c["key"]], under = walk(c, cells_found.get(c["key"]), f"{path}[{i}].{c['key']}", at)
                    flagged += under
                rows.append({**at, "cells": cells})
            values: JsonList = []
            for r in rows:
                held_cells = an_object(an_object(r, "a row")["cells"], "cells")
                values.append({k: json_object(c).get("value") for k, c in held_cells.items()})
            if not rows and f.get("required"):
                flagged.append(path)
            return {"value": values, "rows": rows, "needsReview": bool(flagged)}, flagged
        if row is not None:
            got = leaf(f, None if said is None else {"value": said, **row})
        else:
            got = leaf(f, an_object(said, f"the answer for {path}") if said else None)
        return got, ([path] if got.get("needsReview") else [])

    def one(found: Json) -> tuple[Json, JsonList]:
        results: Json = {}
        flagged: JsonList = []
        for f in fields:
            results[f["key"]], under = walk(f, found.get(f["key"]), f["key"], None)
            flagged += under
        return results, flagged

    if many:
        records: JsonList = []
        for found in entries(an_object(answer, "the answer")["records"]):
            results, flagged = one(an_object(found, "a record"))
            values: Json = {k: json_object(r).get("value") for k, r in results.items()}
            records.append({"values": values, "fields": results, "needsReview": flagged})
        review_many: JsonList = [i for i, r in enumerate(records) if json_object(r).get("needsReview")]
        out: Json = {"fileId": file_id, "records": records, "count": len(records), "needsReview": review_many}
        out["floor"] = floor
        out["schema"] = [*asked(fields)]
        return ("review" if review_many else "ok"), out
    results, review = one(an_object(answer, "the answer"))
    single: Json = {"fileId": file_id, "fields": results, "needsReview": review, "floor": floor}
    single["schema"] = [*asked(fields)]
    return ("review" if review else "ok"), single
