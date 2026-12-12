"""The scored answer to an extraction: every field checked (checks.score) and whether a person must look, in the shape
workflows read (`fields`, `needsReview`, `floor`, `schema`, and `records`/`count` for several records)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Literal, cast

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
            empty = not rows and bool(f.get("required"))
            if empty:
                flagged.append(path)
            listed: Json = {"value": values, "rows": rows, "needsReview": bool(flagged)}
            if empty:
                listed["emptyRequired"] = True
            return listed, flagged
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


# A leaf's or cell's status on a read: found by the readers, not printed, settled by the judge, left in doubt by the
# readers, read by one reader only (its page was not shown to the second), or rejected by one of its rules.
FOUND, NOT_ON_PAGE, JUDGED, DISAGREED, ONE_READER, REJECTED = (
    "found", "not_on_page", "judged", "disagreed", "one_reader", "rejected",
)  # fmt: skip
# Settled by a person: a value they put in, or one they checked and kept.
CORRECTED, CONFIRMED = "corrected", "confirmed"


def _container(r: Json) -> str | None:
    if "citation" in r:
        return None
    if isinstance(r.get("rows"), list):
        return LIST
    return GROUP if isinstance(r.get("fields"), dict) else None


def walked(results: Json, prefix: str = "") -> list[tuple[str, Json]]:
    """Every leaf and cell result of a scored read with its path (`bill_to.name`, `lines[2].amount`)."""
    out: list[tuple[str, Json]] = []
    for key, value in results.items():
        r, path = json_object(value), f"{prefix}{key}"
        kind = _container(r)
        if kind == GROUP:
            out += walked(json_object(r["fields"]), f"{path}.")
        elif kind == LIST:
            for i, row in enumerate(entries(r["rows"])):
                out += walked(json_object(json_object(row).get("cells")), f"{path}[{i}].")
        else:
            out.append((path, r))
    return out


def replained(results: Json, fields: list[FieldDefinition]) -> None:
    """Each group's and list's plain `value` built again from its leaves and cells after a person changed one, a row
    or the rows; a required list left with no rows is marked `emptyRequired` again, and one given a row is not."""
    for f in fields:
        r = json_object(results.get(f["key"]))
        kind = kind_of(f)
        if kind == GROUP and isinstance(r.get("fields"), dict):
            replained(json_object(r["fields"]), children(f))
            r["value"] = {k: json_object(c).get("value") for k, c in json_object(r["fields"]).items()}
        elif kind == LIST and isinstance(r.get("rows"), list):
            values: JsonList = []
            for row in entries(r["rows"]):
                cells = json_object(json_object(row).get("cells"))
                replained(cells, children(f))
                values.append({k: json_object(c).get("value") for k, c in cells.items()})
            r["value"] = values
            if not values and f.get("required"):
                r["emptyRequired"] = True
            else:
                r.pop("emptyRequired", None)


def flagged(results: Json) -> list[str]:
    """The paths a person must check, each group and list marked when anything inside it is; a required list with no
    rows names the list itself."""
    out: list[str] = []
    for key, value in results.items():
        r = json_object(value)
        kind = _container(r)
        if kind is None:
            if r.get("needsReview"):
                out.append(key)
            continue
        inner = (
            flagged(json_object(r["fields"]))
            if kind == GROUP
            else [
                f"[{i}].{p}"
                for i, row in enumerate(entries(r["rows"]))
                for p in flagged(json_object(json_object(row).get("cells")))
            ]
        )
        own = [key] if kind == LIST and r.get("emptyRequired") else []
        mine = own + [f"{key}{'.' if kind == GROUP else ''}{p}" for p in inner]
        r["needsReview"] = bool(mine)
        out += mine
    return out


def has_value(value: object) -> bool:
    """Whether a plain value holds something: not null and not blank text, and for a list or group (rows, an object)
    at least one leaf under it that does. A row of nulls and blanks leaves its list empty."""
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, list):
        return any(has_value(v) for v in cast(list[object], value))
    if isinstance(value, dict):
        return any(has_value(v) for v in cast(dict[str, object], value).values())
    return True


def required_empty(fields: Sequence[Mapping[str, object]], values: Mapping[str, object]) -> list[str]:
    """The keys, in the fields' order, of the required fields with no value in `values` (a record's plain values, as a
    read's `values` or `rules.plain` hold them). The one rule Confirm of a read and Approve of its review both apply, so
    what counts as filled is the same on both."""
    return [str(f["key"]) for f in fields if f.get("required") and not has_value(values.get(str(f["key"])))]


def marked(out: Json, judged: set[str], unsettled: dict[str, str]) -> Status:
    """Each leaf's and cell's status (and why, when it is not found), the paths that need a person, and the summary:
    counts per status, the checks that failed and each list's rows. `review` when any path needs a person."""
    fields = json_object(out["fields"])
    counts: dict[str, int] = {}
    failed: list[str] = []
    for path, r in walked(fields):
        reason: str | None = None
        if path in unsettled:
            status = ONE_READER if ONE_READER_WHY in unsettled[path] else DISAGREED
            reason = unsettled[path]
            r["needsReview"] = True
        elif r.get("rejected"):
            status, reason = REJECTED, str(r["rejected"])
            if reason.startswith("check:") and reason[6:] not in failed:
                failed.append(reason[6:])
        elif r.get("corrected"):
            status = CORRECTED
        elif r.get("confirmed"):
            status = CONFIRMED
        elif r.get("value") is None:
            status = NOT_ON_PAGE
        else:
            status = JUDGED if path in judged else FOUND
        r["status"] = status
        if status == JUDGED:
            r["source"] = "judge"
        if reason is not None or r.get("struck"):
            r["reason"] = reason or f"crossed out on the page: {' '.join(str(w) for w in entries(r.get('struck')))}"
        counts[status] = counts.get(status, 0) + 1
    rows = {k: len(entries(json_object(v)["rows"])) for k, v in fields.items() if _container(json_object(v)) == LIST}
    out["needsReview"] = [*flagged(fields)]
    summary: Json = {"counts": {**counts}, "checksFailed": [*failed], "rows": {**rows}}
    out["summary"] = summary
    return "review" if out["needsReview"] else "ok"


# The words second_read gives a cell only one reader saw; matched here so ops_extract does not import the service.
ONE_READER_WHY = "only one reader saw its page"
