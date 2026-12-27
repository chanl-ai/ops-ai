# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""Checks across a read's fields, declared on the document type version beside its fields, from a fixed set
of kinds so a type carries them as configuration. Each names leaves by path: `total`, `bill_to.name`, and a list's
column for every row as `line_items[*].amount`.

    {"id": "total_adds_up", "kind": "sum", "fields": ["subtotal", "tax"], "equals": "total", "tolerance": 0.01}
    {"id": "due_after_issue", "kind": "before", "earlier": "invoice_date", "later": "due_date"}
    {"id": "lines_add_up", "kind": "rows_sum", "rows": "line_items[*].amount", "equals": "total"}
    {"id": "runs", "kind": "running_balance", "rows": "lines[*]", "opening": "opening", "amount": "amount",
     "balance": "balance", "closing": "closing"}            (or "credit" and "debit" columns for "amount")
    {"id": "iban_form", "kind": "format", "field": "lines[*].iban", "pattern": "^[A-Z]{2}[0-9]{2}"}
    {"id": "po_when_ordered", "kind": "required_if", "field": "po_reference", "when": "order_date"}
    {"id": "dated_in_order", "kind": "ordered", "rows": "lines[*].date"}

A check runs only when the values it compares are there, so a document that does not print a part is not failed for
it. Two exceptions are the point of the new kinds: a list with no rows sums to 0, so an empty table fails the total it
should add up to, and `required_if` fails on the missing value itself.

`onFail` says what a failing check does. `review` sends the leaves it names to a person, marked
`rejected: "check:<id>"`; `judge` (the default for every kind but `sum` and `before`) first sends the lists and fields
it names to the judge with the page images, takes the judge's answer, and runs the checks again, and a check still
failing then goes to review. `sum` and `before` keep review, and only their leaves join the one targeted re-read.
`reject` ends the extraction as failed, naming the check, before any judge or review runs."""

from __future__ import annotations

import re
from collections.abc import Sequence

from ops_extract.checks import REJECTED_TYPE
from ops_extract.shapes import Check
from ops_service_kit.http import Json, JsonValue
from ops_service_kit.narrow import entries, json_object

SUM = "sum"
BEFORE = "before"
ROWS_SUM = "rows_sum"
RUNNING_BALANCE = "running_balance"
FORMAT = "format"
REQUIRED_IF = "required_if"
ORDERED = "ordered"
CHECK_KINDS = (SUM, BEFORE, ROWS_SUM, RUNNING_BALANCE, FORMAT, REQUIRED_IF, ORDERED)
# The two kinds saved before `onFail` existed keep what they did: review, and a re-read of their fields.
REREAD_KINDS = (SUM, BEFORE)
JUDGE, REVIEW, REJECT = "judge", "review", "reject"
ACTIONS = (JUDGE, REVIEW, REJECT)
CHECK_PREFIX = "check:"
DEFAULT_TOLERANCE = 0.01
# Why each rule failed, in the words a re-read is told.
REASONS = {
    REJECTED_TYPE: "is not a valid value of its type",
    "pattern": "does not match the field's pattern",
    "emptyWhen": "is a placeholder the document prints instead of a value",
}
_STEP = re.compile(r"^([^.\[\]]+)(?:\[(\*|\d+)\])?$")


def action(check: Check | Json) -> str:
    said = check.get("onFail")
    if said in ACTIONS:
        return str(said)
    return REVIEW if check.get("kind") in REREAD_KINDS else JUDGE


def _text(check: Check | Json, key: str) -> str:
    return str(check.get(key) or "")


def _column(rows: str, column: str) -> str:
    """`lines[*]` and `amount` as the column path `lines[*].amount`."""
    return f"{rows}.{column}" if column else ""


def named(check: Check | Json) -> list[str]:
    """The paths a check reads, from a saved check or one posted and not yet checked."""
    kind = check.get("kind")
    if kind == SUM:
        return [*(str(k) for k in entries(check.get("fields"))), _text(check, "equals")]
    if kind == ROWS_SUM:
        parts = [str(k) for k in entries(check.get("fields"))] if check.get("fields") else [_text(check, "rows")]
        return [*parts, _text(check, "equals")]
    if kind == RUNNING_BALANCE:
        rows = _text(check, "rows")
        columns = ("balance", "amount") if check.get("amount") else ("balance", "credit", "debit")
        out = [_column(rows, _text(check, c)) for c in columns if check.get(c)]
        return [*out, *(_text(check, k) for k in ("opening", "closing") if check.get(k))]
    if kind == FORMAT:
        return [_text(check, "field")]
    if kind == REQUIRED_IF:
        return [_text(check, "field"), _text(check, "when")]
    if kind == ORDERED:
        return [_text(check, "rows")]
    return [_text(check, "earlier"), _text(check, "later")]


def root(path: str) -> str:
    return path.split("[", 1)[0].split(".", 1)[0]


def roots(check: Check | Json) -> set[str]:
    """The top-level fields a check reads: what a new version must still have for the check to carry forward."""
    return {root(p) for p in named(check)}


def shape_path(path: str) -> str:
    """A path as the shape writes it: every row index read as `[*]`."""
    return re.sub(r"\[\d+\]", "[*]", path)


# The field types each kind of check reads: sums add numbers, a before compares dates.
NUMBERS, DATES = ("number", "money", "rate"), ("date",)
READS = {SUM: NUMBERS, ROWS_SUM: NUMBERS, RUNNING_BALANCE: NUMBERS, BEFORE: DATES}


def problems(checks: JsonValue | list[Check], keys: set[str], types: dict[str, str] | None = None) -> list[str]:
    """What is wrong with a version's checks, refused when it is saved: an id each, a known kind and action, only
    paths of the version (`keys` holds each leaf's path with `[*]` for rows, and each list as `name[*]`), and (with
    the leaves' `types`) leaves of a type the kind reads."""
    if not isinstance(checks, list):
        return ["checks is a list"]
    found: list[str] = []
    for c in checks:
        check = json_object(c)
        cid = str(check.get("id") or "")
        kind = str(check.get("kind") or "")
        paths = [shape_path(p) for p in named(check)] if kind in CHECK_KINDS else []
        if not cid:
            found.append("every check has an id")
        elif kind not in CHECK_KINDS:
            found.append(f"check {cid}: kind is one of {', '.join(CHECK_KINDS)}")
        elif check.get("onFail") is not None and check.get("onFail") not in ACTIONS:
            found.append(f"check {cid}: onFail is one of {', '.join(ACTIONS)}")
        elif missing := [p for p in paths if p not in keys]:
            found.append(f"check {cid} names {', '.join(repr(m) for m in missing)}, not fields of the version")
        elif kind == FORMAT and not _pattern(check):
            found.append(f"check {cid}: pattern is not a regular expression")
        elif (
            types is not None
            and kind in READS
            and (wrong := [p for p in paths if p in types and types[p] not in READS[kind]])
        ):
            takes = " or ".join(READS[kind])
            found.append(f"check {cid}: {', '.join(repr(w) for w in wrong)} must be {takes} fields for a {kind}")
    return found


def _pattern(check: Check | Json) -> re.Pattern[str] | None:
    try:
        return re.compile(_text(check, "pattern"))
    except re.error:
        return None


# ── reading values and results by path ──


def _steps(path: str) -> list[tuple[str, str | None]] | None:
    out: list[tuple[str, str | None]] = []
    for part in path.split("."):
        m = _STEP.match(part)
        if m is None:
            return None
        out.append((m.group(1), m.group(2)))
    return out


def _rows_of(held: JsonValue, index: str | None) -> list[tuple[int, JsonValue]]:
    rows = list(enumerate(entries(held))) if isinstance(held, list) else []
    if index is None or index == "*":
        return rows
    return [(i, r) for i, r in rows if i == int(index)]


def values_at(values: Json, path: str) -> list[tuple[str, JsonValue]]:
    """Each concrete path a path names in a read's plain values, with its value: `lines[*].amount` gives one per
    row, none when the list has no rows."""
    steps = _steps(path)
    if not steps:
        return []
    found: list[tuple[str, JsonValue]] = [("", values)]
    for key, index in steps:
        nxt: list[tuple[str, JsonValue]] = []
        for at, node in found:
            here = f"{at}.{key}" if at else key
            child = node.get(key) if isinstance(node, dict) else None
            if index is None:
                nxt.append((here, child))
            else:
                nxt += [(f"{here}[{i}]", row) for i, row in _rows_of(child, index)]
        found = nxt
    return found


def results_at(fields: Json, path: str) -> list[Json]:
    """The scored results a path names (`result.scored`'s tree): a group's `fields`, a list's `rows` and `cells`."""
    steps = _steps(path)
    if not steps:
        return []
    found: list[JsonValue] = [fields]
    for n, (key, index) in enumerate(steps):
        last = n == len(steps) - 1
        nxt: list[JsonValue] = []
        for node in found:
            r = json_object(node.get(key)) if isinstance(node, dict) else {}
            if not r:
                continue
            if index is not None:
                nxt += [json_object(row).get("cells") for _, row in _rows_of(r.get("rows"), index)]
            elif last:
                nxt.append(r)
            else:
                nxt.append(r.get("fields"))
        found = nxt
    return [json_object(r) for r in found if isinstance(r, dict)]


def plain(fields: Json) -> Json:
    """A scored read's plain values (`value` per field: a group's is an object, a list's its rows)."""
    return {k: json_object(r).get("value") for k, r in fields.items()}


# ── failing ──


def _number(value: JsonValue) -> float:
    if isinstance(value, int | float | str) and not isinstance(value, bool):
        return float(value)
    raise TypeError(f"{type(value).__name__} is not a number")


def _numbers(got: Sequence[JsonValue]) -> list[float] | None:
    try:
        return [_number(v) for v in got]
    except (TypeError, ValueError):
        return None  # a value that is not a number cannot be added; its own type check names it


def _given(values: Json, path: str) -> list[JsonValue]:
    return [v for _, v in values_at(values, path)]


def _one(values: Json, path: str) -> JsonValue:
    got = _given(values, path)
    return got[0] if len(got) == 1 else None


def _empty(v: JsonValue) -> bool:
    return v is None or v in ("", [], {})


def _tolerance(check: Check) -> float:
    try:
        return _number(check.get("tolerance") or DEFAULT_TOLERANCE)
    except (TypeError, ValueError):
        return DEFAULT_TOLERANCE


def _sum_fails(check: Check, values: Json) -> bool | None:
    *parts, equals = named(check)
    total = _one(values, equals)
    if total is None:
        return None
    added = 0.0
    for part in parts:
        many = "[" in part
        got = [v for v in _given(values, part) if v is not None]
        if not many and not got:
            return None
        numbers = _numbers(got)
        if numbers is None:
            return None
        added += sum(numbers)
    want = _numbers([total])
    return None if want is None else abs(added - want[0]) > _tolerance(check)


def _change(check: Check, row: Json) -> float | None:
    """What a statement row moves the balance by: its signed amount, or its credit less its debit."""
    if check.get("amount"):
        got = _numbers([row.get(_text(check, "amount"))])
        return got[0] if got else None
    got = _numbers([row.get(_text(check, "credit")) or 0, row.get(_text(check, "debit")) or 0])
    return got[0] - got[1] if got else None


def _balance_fails(check: Check, values: Json) -> bool | None:
    """Each row's balance is the one before it (the opening balance for the first row) plus its change, and the last
    balance is the closing one."""
    running = _numbers([_one(values, _text(check, "opening"))]) if check.get("opening") else None
    before = running[0] if running else None
    ran = False
    for _, r in values_at(values, _text(check, "rows")):
        row = json_object(r)
        got = _numbers([row.get(_text(check, "balance"))])
        balance = got[0] if got and row.get(_text(check, "balance")) is not None else None
        change = _change(check, row)
        if balance is not None and before is not None and change is not None:
            ran = True
            if abs(before + change - balance) > _tolerance(check):
                return True
        before = balance
    closing = _numbers([_one(values, _text(check, "closing"))]) if check.get("closing") else None
    if closing and before is not None:
        return abs(closing[0] - before) > _tolerance(check)
    return False if ran else None


def _before_fails(check: Check, values: Json) -> bool | None:
    early = [str(v) for v in _given(values, _text(check, "earlier")) if v is not None]
    late = [str(v) for v in _given(values, _text(check, "later")) if v is not None]
    if not early or not late:
        return None
    return max(early) > min(late)  # ISO dates compare in order


def _fails(check: Check, values: Json) -> bool | None:
    """True when the check fails, False when it holds, None when a value it compares is not there."""
    kind = check["kind"]
    if kind in (SUM, ROWS_SUM):
        return _sum_fails(check, values)
    if kind == RUNNING_BALANCE:
        return _balance_fails(check, values)
    if kind == FORMAT:
        pattern = _pattern(check)
        got = [v for v in _given(values, _text(check, "field")) if v is not None]
        return None if pattern is None or not got else any(not pattern.search(str(v)) for v in got)
    if kind == REQUIRED_IF:
        # An unticked box asks for nothing, so as the trigger false counts as empty; as the field asked for, false is an
        # answer (`_empty` does not count it empty).
        trigger = _one(values, _text(check, "when"))
        if _empty(trigger) or trigger is False:
            return None
        return _empty(_one(values, _text(check, "field")))
    if kind == ORDERED:
        got = [v for v in _given(values, _text(check, "rows")) if v is not None]
        if isinstance(got[0] if got else None, int | float):
            nums = _numbers(got)
            return None if nums is None else nums != sorted(nums)
        text = [str(v) for v in got]
        return text != sorted(text)
    return _before_fails(check, values)


def failing(fields: Json, checks: list[Check]) -> list[Check]:
    """The checks a scored read fails."""
    values = plain(fields)
    return [c for c in checks if c.get("kind") in CHECK_KINDS and _fails(c, values)]


def apply(fields: Json, checks: list[Check]) -> list[Check]:
    """Marks the leaves and cells each failing check names: sent to review, with the check named unless a rule
    already was. Returns the failing checks."""
    failed_now = failing(fields, checks)
    for check in failed_now:
        for path in named(check):
            for result in results_at(fields, path):
                if isinstance(result.get("rows"), list) or isinstance(result.get("fields"), dict):
                    continue
                result["needsReview"] = True
                result.setdefault("rejected", f"{CHECK_PREFIX}{check['id']}")
    return failed_now


def failed(fields: Json, checks: list[Check] | None = None) -> dict[str, tuple[JsonValue, str]]:
    """Each top-level field a rule rejected, with what was read and why it failed, as a re-read is told. A field
    held back by a check that is not a `sum` or `before` is acted on by the check's own `onFail`, not re-read."""
    own = {str(c["id"]) for c in checks or [] if c.get("kind") not in REREAD_KINDS}
    out: dict[str, tuple[JsonValue, str]] = {}
    for key, value in fields.items():
        r = json_object(value)
        rule = r.get("rejected")
        if not rule or (str(rule).removeprefix(CHECK_PREFIX) in own and str(rule).startswith(CHECK_PREFIX)):
            continue
        reason = REASONS.get(str(rule)) or f"breaks the check {str(rule).removeprefix(CHECK_PREFIX)}"
        out[key] = (r.get("extractedValue"), reason)
    return out
