"""Binding: fill a spec's `{{ path | filter }}` references from the customer data and policy, expand `repeat:` and
`when:`, and produce the resolved document every renderer reads. Validation runs the same code in collect mode, so the
check and the render cannot disagree about what a reference means.

Own resolver, not Jinja2: static checks and "available: ..." lists need to know the shape of each reference, and
`when:` has to stay a path or one comparison (no eval)."""

from __future__ import annotations

import difflib
import re
import sys
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "doc-generation"))
from docfill import money as _docfill_money  # noqa: E402  read-only reuse: currency and amount-in-words

import calc as C  # noqa: E402
from blockdefs import BLOCKS, COMPARATORS, FILTERS  # noqa: E402
from loader import line_at  # noqa: E402

PATH = r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*|\[\d+\])*"
EXPR = re.compile(r"\{\{(.*?)\}\}", re.S)
INNER = re.compile(rf"^\s*(?P<path>{PATH})\s*(?:\|\s*(?P<f>[A-Za-z_]\w*)\s*)?$")
WHEN = re.compile(rf"^\s*(?P<not>not\s+)?(?P<path>{PATH})\s*(?:(?P<op>{'|'.join(map(re.escape, sorted(COMPARATORS, key=len, reverse=True)))})\s*(?P<lit>.+?))?\s*$")


class RStr(str):
    """Text from one whole `{{ expression }}`; keeps the raw value, the filter and the path so the workbook can write a number."""

    raw = None
    fmt: str | None = None
    path: str | None = None


@dataclass
class Problem:
    block: int | None
    btype: str | None
    where: str
    msg: str
    line: int | None = None
    severity: str = "error"

    def __str__(self) -> str:
        head = "spec" if self.block is None else f"block {self.block} ({self.btype})"
        at = f" line {self.line}" if self.line else ""
        where = f"{self.where}: " if self.where else ""
        return f"{head}{at}: {where}{self.msg}"


@dataclass
class Ctx:
    root: object = None  # loaded spec, for line numbers
    problems: list[Problem] = field(default_factory=list)
    block: int | None = None
    btype: str | None = None
    currency: str = "USD"
    notes: list[str] = field(default_factory=list)

    def err(self, where: str, msg: str, path: list | None = None, severity: str = "error") -> None:
        line = line_at(self.root, path) if (self.root is not None and path is not None) else None
        self.problems.append(Problem(self.block, self.btype, where, msg, line, severity))


class Unresolved(Exception):
    pass


def _desc(v) -> str:
    if v is None:
        return "empty (null)"
    return {dict: "an object", list: "a list", bool: "true/false", str: "text", int: "a number", float: "a number", Decimal: "a number"}.get(type(v), type(v).__name__)


def _contains(a: str, b: str) -> bool:
    a, b = a.lower().replace("_", ""), b.lower().replace("_", "")
    return a in b or b in a


def _near(name: str, options: list[str]) -> list[str]:
    """Closest first: a name that contains or is contained in the wanted one (monthly_payment, payment) beats spelling similarity."""
    return sorted(options, key=lambda o: (not _contains(name, o), -difflib.SequenceMatcher(None, name.lower(), o.lower()).ratio()))


def _listing(prefix: str, keys: list[str], missing: str, limit: int = 8) -> str:
    ordered = _near(missing, keys)
    shown = [f"{prefix}{k}" for k in ordered[:limit]]
    return ", ".join(shown) + (f" (and {len(ordered) - limit} more)" if len(ordered) > limit else "")


def resolve(ns: dict, path: str):
    """Value at a dotted path with [n] list indexes. Raises Unresolved with a message that says what exists instead."""
    cur, walked = ns, ""
    for m in re.finditer(r"([A-Za-z_]\w*)|\[(\d+)\]", path):
        key, idx = m.group(1), m.group(2)
        if key is not None:
            if cur is None:
                raise Unresolved(f"{walked} is empty (null) in the data, so it has no field `{key}`; fill it in, or add `when: {walked}` to this block or row")
            if not isinstance(cur, dict):
                raise Unresolved(f"{walked or 'the data'} is {_desc(cur)}, so it has no field `{key}`")
            if key not in cur:
                keys = [k for k in cur if not str(k).startswith("_")]
                at = f"{walked}." if walked else ""
                hint = _near(key, keys)[:1]
                sure = hint and (_contains(key, hint[0]) or difflib.SequenceMatcher(None, key, hint[0]).ratio() > 0.72)
                close = f"; did you mean {at}{hint[0]}?" if sure else ""
                raise Unresolved(f"references {path} which is missing{close}; available: {_listing(at, keys, key)}")
            cur = cur[key]
            walked = f"{walked}.{key}" if walked else key
        else:
            i = int(idx)
            if not isinstance(cur, list):
                raise Unresolved(f"{walked} is {_desc(cur)}, not a list, so [{i}] does not apply")
            if i >= len(cur):
                raise Unresolved(f"{walked} has {len(cur)} items, so [{i}] is out of range (use [0] to [{len(cur) - 1}])")
            cur = cur[i]
            walked += f"[{i}]"
    return cur


def _num(v):
    if isinstance(v, bool) or not isinstance(v, (int, float, Decimal)):
        raise ValueError("number")
    return Decimal(str(v))


def apply_filter(name: str | None, v, currency: str) -> str:
    if name is None:
        if isinstance(v, (dict, list)):
            raise ValueError(f"is {_desc(v)}, which cannot be printed as text; point at one of its fields")
        if isinstance(v, bool):
            return "yes" if v else "no"
        return str(v)
    if name in ("money", "words", "percent", "ratio"):
        try:
            n = _num(v)
        except ValueError:
            raise ValueError(f"is {_desc(v)} ({str(v)[:40]!r}), but `{name}` needs a number; remove `| {name}` or point at a number") from None
    if name == "money":
        return _docfill_money(n, currency)
    if name == "words":
        full = _docfill_money(n, currency, words=True)
        return full[full.index("(") + 1 : -1]
    if name == "percent":
        if abs(n) > 5:
            raise ValueError(f"is {n}, but `percent` takes a fraction (0.0725 prints 7.25%); store the rate as a fraction in the data")
        return f"{(n * 100).normalize():f}%"
    if name == "ratio":
        return f"{n.quantize(Decimal('0.01'), 'ROUND_HALF_UP')}x"
    if name == "date":
        from datetime import date

        try:
            dt = date.fromisoformat(str(v))
        except ValueError:
            raise ValueError(f"is {str(v)!r}, but `date` needs YYYY-MM-DD") from None
        return f"{dt:%B} {dt.day}, {dt.year}"
    raise ValueError(f"unknown filter `{name}`")


def render(tpl, ns: dict, ctx: Ctx, where: str, path: list | None = None):
    """Fill every {{ }} in a string. Returns RStr (with raw value) when the string is exactly one expression."""
    if not isinstance(tpl, str):
        return tpl
    if "{%" in tpl:
        ctx.err(where, "uses `{% %}`, which this spec does not have; use `when:` to skip and `repeat:` to loop", path)
    whole = EXPR.fullmatch(tpl.strip())
    state = {"raw": None, "f": None, "p": None}

    def one(m: re.Match) -> str:
        inner = INNER.match(m.group(1))
        if not inner:
            ctx.err(where, f"`{{{{{m.group(1)}}}}}` is not a valid reference; write {{{{ path }}}} or {{{{ path | filter }}}} (one filter at most)", path)
            return "⟦?⟧"
        p, f = inner["path"], inner["f"]
        if f and f not in FILTERS:
            alias = {"currency": "money", "usd": "money", "dollars": "money", "dollar": "money", "amount": "money", "pct": "percent", "percentage": "percent",
                     "rate": "percent", "text": "words", "spell": "words", "spelled": "words", "x": "ratio", "multiple": "ratio", "format_date": "date", "datetime": "date"}  # fmt: skip
            near = [alias[f.lower()]] if f.lower() in alias else difflib.get_close_matches(f, list(FILTERS), 1, 0.5)
            ctx.err(where, f"unknown filter `{f}`" + (f"; did you mean `{near[0]}`?" if near else ".") + f" Filters: {', '.join(FILTERS)}", path)
            f = None
        try:
            v = resolve(ns, p)
        except Unresolved as e:
            msg = str(e)
            ctx.err(where, msg if msg.startswith("references") else f"references {p}, but {msg}", path)
            return "⟦?⟧"
        if v is None or (isinstance(v, str) and not v.strip()):
            ctx.err(where, f"references {p}, which has no value (null) in the data; fill it in, or wrap the block or row in `when: {p}`", path)
            return "⟦?⟧"
        if isinstance(v, dict):
            ctx.err(where, f"{p} is an object; point at one of its fields: {', '.join(f'{p}.{k}' for k in list(v)[:5])}", path)
            return "⟦?⟧"
        if isinstance(v, list):
            ctx.err(where, f"{p} is a list; use `repeat: {p}` with `as: x` and {{{{ x.field }}}}, or pick one item such as {p}[0]", path)
            return "⟦?⟧"
        try:
            out = apply_filter(f, v, ctx.currency)
        except ValueError as e:
            ctx.err(where, f"{p} {e}", path)
            return "⟦?⟧"
        state.update(raw=v, f=f, p=p)
        return out

    text = EXPR.sub(one, tpl)
    if "{{" in text or "}}" in text:
        ctx.err(where, "has an unmatched `{{` or `}}`; every reference needs both, like {{ facility.amount | money }}", path)
    if whole and "⟦?⟧" not in text:
        r = RStr(text)
        r.raw, r.fmt, r.path = state["raw"], state["f"], state["p"]
        return r
    return text


def eval_when(expr: str, ns: dict, ctx: Ctx, where: str, path: list | None) -> bool:
    m = WHEN.match(expr or "")
    if not m or (m["not"] and m["op"]):
        ctx.err(where, f"`{expr}` is not a condition; write a data path (`collateral`), `not path`, or one comparison like `calc.dscr >= 1.25`", path)
        return False
    try:
        v = resolve(ns, m["path"])
    except Unresolved as e:
        msg = str(e)
        ctx.err(where, msg if msg.startswith("references") else f"references {m['path']}, but {msg}", path)
        return False
    if not m["op"]:
        truth = bool(v) and not (isinstance(v, str) and not v.strip())
        return (not truth) if m["not"] else truth
    lit = m["lit"].strip()
    if re.fullmatch(r"-?\d+(\.\d+)?", lit):
        try:
            a, b = _num(v), Decimal(lit)
        except ValueError:
            ctx.err(where, f"compares {m['path']} ({_desc(v)}) with the number {lit}; only numbers compare with numbers", path)
            return False
    elif (len(lit) > 1 and lit[0] == lit[-1] and lit[0] in "'\""):
        a, b = str(v), lit[1:-1]
        if m["op"] not in ("==", "!="):
            ctx.err(where, f"text can only be compared with == or !=, not {m['op']}", path)
    else:
        ctx.err(where, f"`{lit}` must be a number or quoted text, like `{m['path']} {m['op']} 1.25` or `{m['path']} == \"fixed\"`", path)
        return False
    return {"==": a == b, "!=": a != b, ">=": a >= b, "<=": a <= b, ">": a > b, "<": a < b}[m["op"]]


def _repeat(spec: dict, ns: dict, ctx: Ctx, where: str, path: list) -> list[dict] | None:
    """Namespaces to bind once each, or None when there is no `repeat`."""
    rep, alias = spec.get("repeat"), spec.get("as")
    if alias and not rep:
        ctx.err(f"{where}as" if where else "as", "is set without `repeat:`; either add `repeat: <list>` or remove `as`", path + ["as"])
    if not rep:
        return None
    if not alias:
        ctx.err(f"{where}repeat" if where else "repeat", "needs `as: <name>` so the items can be referenced, e.g. `as: u` then {{ u.field }}", path + ["repeat"])
        return []
    try:
        items = resolve(ns, rep)
    except Unresolved as e:
        msg = str(e)
        ctx.err(f"{where}repeat" if where else "repeat", msg if msg.startswith("references") else f"references {rep}, but {msg}", path + ["repeat"])
        return []
    if not isinstance(items, list):
        ctx.err(f"{where}repeat" if where else "repeat", f"`{rep}` is {_desc(items)}, not a list; repeat needs a list such as `covenants` or `use_of_funds`", path + ["repeat"])
        return []
    if not items:
        ctx.err(f"{where}repeat" if where else "repeat", f"`{rep}` is an empty list, so nothing would print; add `when: {rep}` to skip the block when it is empty", path + ["repeat"])
        return []
    return [{**ns, alias: it} for it in items]


def _rows(rows: list, ns: dict, ctx: Ctx, base: list, shape: str) -> list:
    out = []
    for i, row in enumerate(rows):
        p = base + [i]
        where = f"rows[{i}]"
        if "when" in row and not eval_when(row["when"], ns, ctx, f"{where}.when", p + ["when"]):
            continue
        for ns2 in _repeat(row, ns, ctx, f"{where}.", p) or [ns]:
            if shape == "cells":
                out.append([render(c, ns2, ctx, f"{where}.cells[{j}]", p + ["cells", j]) for j, c in enumerate(row["cells"])])
            else:
                out.append({k: render(row[k], ns2, ctx, f"{where}.{k}", p + [k]) if k != "name" else row[k] for k in row if k in ("label", "value", "name")})
    return out


def bind_block(n: int, b: dict, ns: dict, ctx: Ctx, data: dict, policy: dict, calc: dict, base: list) -> list[dict]:
    t = b["type"]
    ctx.block, ctx.btype = n, t

    def f(key):
        return render(b[key], ns, ctx, key, base + [key]) if key in b else None

    ir: dict = {"n": n, "type": t}
    if t == "cover":
        ir.update(title=f("title"), text=f("text"), items=[render(x, ns, ctx, f"items[{i}]", base + ["items", i]) for i, x in enumerate(b.get("items", []))])
    elif t == "text":
        ir.update(title=f("title"), text=f("text"), items=[render(x, ns, ctx, f"items[{i}]", base + ["items", i]) for i, x in enumerate(b.get("items", []))])
    elif t == "stat":
        ir.update(title=f("title"), figure=f("figure"), text=f("text"), source=f("source"))
    elif t == "terms":
        ir.update(title=f("title"), rows=_rows(b["rows"], ns, ctx, base + ["rows"], "lv"), source=f("source"))
    elif t == "schedule":
        rows = C.schedule(data["facility"]["amount"], data["facility"]["rate"], data["facility"]["term_months"]) if "payment" in calc else []
        ir.update(title=f("title"), text=f("text"), source=f("source"), rows=rows, yearly=C.yearly(rows))
    elif t == "covenants":
        allc = C.covenant_rows(data, calc)
        want = b.get("items")
        if want:
            known = [c["id"] for c in allc]
            for i, w in enumerate(want):
                if w not in known:
                    ctx.err(f"items[{i}]", f"`{w}` is not a covenant of this borrower; available: {', '.join(known)}", base + ["items", i])
            allc = [c for c in allc if c["id"] in want]
        for c in allc:
            if c.get("passes") is None:
                ctx.err("", f"covenant `{c.get('id')}` cannot be tested: its metric `{c.get('metric')}` is not one of {', '.join(C.COVENANT_METRICS)}, or the financials it needs are missing", base)
        ir.update(title=f("title"), text=f("text"), source=f("source"), rows=allc)
    elif t == "table":
        ir.update(title=f("title"), items=list(b["items"]), rows=_rows(b["rows"], ns, ctx, base + ["rows"], "cells"), source=f("source"))
        w = len(b["items"])
        for i, r in enumerate(ir["rows"]):
            if len(r) != w:
                ctx.err(f"rows[{i}]", f"has {len(r)} cells but the table has {w} columns ({', '.join(b['items'])}); give each row exactly {w} cells", base + ["rows", i])
    elif t == "clause":
        cid = render(b["clause"], ns, ctx, "clause", base + ["clause"])
        clauses = {c["id"]: c for c in policy.get("clauses", [])}
        c = clauses.get(str(cid))
        if c is None:
            if "⟦?⟧" not in str(cid):
                near = difflib.get_close_matches(str(cid), list(clauses), 1, 0.5)
                ctx.err("clause", f"`{cid}` is not in the policy file" + (f"; did you mean `{near[0]}`?" if near else "") + f" Available: {', '.join(clauses)}", base + ["clause"])
            ir.update(id=str(cid), title=b.get("title") or str(cid), text="", source="")
        else:
            txt = render(c["text"], ns, ctx, f"policy clause {c['id']} text", base + ["clause"])
            ir.update(id=c["id"], title=b.get("title") or c["title"], text=txt, source=c["source"])
    elif t == "flow":
        ir.update(title=f("title"), items=[{k: render(it[k], ns, ctx, f"items[{i}].{k}", base + ["items", i, k]) for k in ("title", "text")} for i, it in enumerate(b["items"])])
    elif t == "signoff":
        ir.update(text=f("text"), rows=_rows(b["rows"], ns, ctx, base + ["rows"], "lv"))
    return [ir]


def bind_spec(spec: dict, data: dict, policy: dict, calc: dict, ctx: Ctx, skip: set[int] | None = None) -> dict:
    """The resolved document. Blocks with schema problems (`skip`) are not bound, so one mistake is reported once."""
    ctx.currency = (data.get("facility") or {}).get("currency", "USD")
    ns = {**data, "calc": calc, "covenant": {c["metric"]: c for c in data.get("covenants") or [] if c.get("metric")}}
    out = []
    for i, b in enumerate(spec.get("blocks", []), 1):
        if skip and i in skip:
            continue
        ctx.block, ctx.btype = i, b.get("type")
        base = ["blocks", i - 1]
        if "when" in b:
            before = len(ctx.problems)
            if not eval_when(b["when"], ns, ctx, "when", base + ["when"]):
                if len(ctx.problems) == before:
                    ctx.notes.append(f"block {i} ({b['type']}) skipped: when `{b['when']}` is false for this customer; its fields were not checked")
                continue
        reps = _repeat(b, ns, ctx, "", base)
        for ns2 in reps if reps is not None else [ns]:
            out.extend(bind_block(i, b, ns2, ctx, data, policy, calc, base))
    ctx.block, ctx.btype = None, None
    title = render(spec.get("title", "Proposal"), ns, ctx, "title", ["title"]) if spec.get("title") else "Proposal"
    return {"title": str(title), "blocks": out, "data": data, "calc": calc, "policy": policy}
