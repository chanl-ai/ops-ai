"""Validation in three passes, every problem collected, each worded as what to write instead.

1. YAML parse (line numbers, duplicate keys, unquoted `{{`).
2. Structure: the top level and each block against the JSON Schema generated from `blockdefs.BLOCKS`. Blocks are
   dispatched on `type` here rather than through `oneOf`, because jsonschema reports a failed `oneOf` only as
   "not valid under any of the given schemas".
3. Meaning: brand and data files exist, every `{{ }}` and `when:` resolves against the data, clause ids exist in the
   policy file, each requested output has something to render. This pass is the render's own binding code run in
   collect mode (`bind.bind_spec`)."""

from __future__ import annotations

import difflib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from jsonschema import Draft202012Validator

import calc as C
import loader
from bind import Ctx, Problem, RStr, bind_spec
from blockdefs import BLOCKS, OUTPUTS, block_schema, blocks_for, spec_schema

HERE = Path(__file__).resolve().parent
BRANDS_DIR = HERE.parent / "deck-blocks"


@dataclass
class Result:
    problems: list[Problem] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    spec: dict | None = None
    doc: dict | None = None
    spec_path: Path | None = None
    brand_path: Path | None = None
    data: dict | None = None
    policy: dict | None = None
    calc: dict | None = None

    @property
    def ok(self) -> bool:
        return not [p for p in self.problems if p.severity == "error"]


def brands() -> list[str]:
    return sorted(p.stem.removeprefix("brand-") for p in BRANDS_DIR.glob("brand-*.json"))


def _yaml_scalar(v) -> str:
    return json.dumps(v, ensure_ascii=False) if isinstance(v, str) else json.dumps(v)


def example_yaml(key: str, value, indent: int = 0) -> list[str]:
    pad = "  " * indent
    if isinstance(value, list):
        out = [f"{pad}{key}:"]
        for it in value:
            if isinstance(it, dict):
                first = True
                for k, v in it.items():
                    out.append(f"{pad}  {'- ' if first else '  '}{k}: {_yaml_scalar(v)}")
                    first = False
            else:
                out.append(f"{pad}  - {_yaml_scalar(it)}")
        return out
    return [f"{pad}{key}: {_yaml_scalar(value)}"]


def _field_at(btype: str, path: list) -> dict | None:
    """The schema node at a path of keys and indexes inside a block."""
    node = block_schema(btype)
    for step in path:
        if isinstance(step, int):
            node = node.get("items") if node else None
        else:
            node = (node.get("properties") or {}).get(step) if node else None
        if node is None:
            return None
    return node


def _fmt_path(path: list) -> str:
    out = ""
    for p in path:
        out += f"[{p}]" if isinstance(p, int) else (f".{p}" if out else str(p))
    return out


def _indent(snippet: list[str], n: int = 4) -> str:
    return "\n" + "\n".join(" " * n + s for s in snippet)


def _hint_for(btype: str, path: list) -> str:
    """Example YAML for the field a problem is about: the nearest ancestor that has an example."""
    p = list(path)
    while p:
        node = _field_at(btype, p)
        if node and "x-example" in node:
            top = [x for x in p if not isinstance(x, int)][-1]
            return _indent(example_yaml(top, node["x-example"]))
        p.pop()
    return ""


def translate(e, btype: str, base: list) -> tuple[str, str, list]:
    """(where, message, path) for one jsonschema error of a block."""
    path = list(e.absolute_path)
    node = _field_at(btype, path) or {}
    where = _fmt_path(path)
    v = e.validator
    allowed = [k for k in block_schema(btype)["properties"] if k not in ("type",)]
    if v == "required":
        k = re.match(r"'(\w+)' is a required property", e.message).group(1)
        sub_path = path + [k]
        sub = _field_at(btype, sub_path) or {}
        ex = _indent(example_yaml(k, sub["x-example"])) if "x-example" in sub else ""
        what = f" ({sub['description']})" if sub.get("description") else ""
        return where, f"missing `{k}`{what}; write:{ex}" if ex else f"missing `{k}`{what}", path + [k]
    if v == "additionalProperties":
        props = list((e.schema.get("properties") or {}))
        k = re.search(r"\('(\w+)'", e.message).group(1)
        near = difflib.get_close_matches(k, props, 1, 0.6)
        sibling = {
            "heading": "title", "name": "title", "subtitle": "text", "body": "text", "description": "text", "content": "text",
            "bullets": "items", "points": "items", "steps": "items", "columns": "items", "headers": "items", "label": "title", "value": "figure",
            "note": "source", "footnote": "source", "kicker": "title", "id": "clause", "ref": "clause", "number": "figure", "stat": "figure",
            "closing": "text", "sign_off": "text", "signatories": "rows", "columns": "items", "cells": "rows", "paragraph": "text",
        }.get(k)  # fmt: skip
        if sibling and sibling in props:
            near = [sibling]
        controls = {"when", "repeat", "as"}
        content = [p for p in props if p not in controls | {"type"}]
        tail = " (every block also takes when, repeat, as)" if "when" in props else ""
        return where, f"unknown field `{k}`" + (f"; did you mean `{near[0]}`?" if near else "") + f" Fields here: {', '.join(content)}{tail}", path + [k]
    if v == "type":
        want = e.validator_value if isinstance(e.validator_value, str) else "/".join(e.validator_value)
        got = type(e.instance).__name__
        names = {"str": "text", "int": "a number", "float": "a number", "bool": "true/false", "list": "a list", "dict": "a mapping", "LMap": "a mapping", "LSeq": "a list", "NoneType": "empty"}
        gotn = names.get(got, got)
        wantn = {"string": "text", "array": "a list", "object": "a mapping", "integer": "a whole number"}.get(want, want)
        extra = ""
        if want == "string" and got in ("bool", "int", "float", "date"):
            extra = " (YAML read an unquoted value as a number or yes/no or date; wrap it in double quotes)"
        if want == "string" and got in ("LMap", "dict"):
            extra = " (if the value starts with `{{`, wrap it in double quotes)"
        return where, f"must be {wantn}, not {gotn}{extra}" + (f"; write:{_hint_for(btype, path)}" if _hint_for(btype, path) else ""), path
    if v == "minLength":
        return where, "is empty; write some text or remove the field", path
    if v in ("minItems", "maxItems"):
        n = len(e.instance)
        word = "at least" if v == "minItems" else "at most"
        noun = {"rows": "rows", "items": "items"}.get(path[-1] if path and isinstance(path[-1], str) else "", "items")
        noun = noun[:-1] if n == 1 else noun
        return where, f"has {n} {noun}; needs {word} {e.validator_value}" + (f" ({node['description'].lower()})" if node.get("description") else ""), path
    if v == "pattern":
        return where, f"`{e.instance}` is not allowed here: {node.get('description', 'wrong format')}; use lowercase letters, digits and underscores (names) or a capitalised word (Excel names)", path
    if v == "const":
        return where, f"must be `{e.validator_value}`, not `{e.instance}`", path
    if v == "enum":
        near = difflib.get_close_matches(str(e.instance), [str(x) for x in e.validator_value], 1, 0.4)
        return where, f"`{e.instance}` is not allowed; choose from {', '.join(map(str, e.validator_value))}" + (f" (did you mean `{near[0]}`?)" if near else ""), path
    if v == "uniqueItems":
        return where, "lists the same value twice", path
    return where, e.message, path


INPUT_NAMES = {"Amount": "facility.amount", "Rate": "facility.rate", "TermMonths": "facility.term_months", "FirstPayment": "facility.first_payment_date", "OriginationFee": "facility.origination_fee"}


def name_check(ir: dict, add, seen: dict) -> None:
    """A row's `name` becomes an Excel name for one cell, so that cell has to hold one number (or date)."""
    from workbook_names import RESERVED_NAMES  # same list the workbook renderer refuses to reuse

    for i, row in enumerate(ir["rows"]):
        nm, v = row.get("name"), row["value"]
        if not nm:
            continue
        where = f"rows[{i}].name"
        single = isinstance(v, RStr) and v.raw is not None and (v.fmt == "date" or (isinstance(v.raw, (int, float)) and not isinstance(v.raw, bool)))
        if not single:
            suggest = (f"{INPUT_NAMES[nm]}{ {'Amount': ' | money', 'Rate': ' | percent', 'FirstPayment': ' | date', 'OriginationFee': ' | percent'}.get(nm, '') }" if nm in INPUT_NAMES else "facility.amount | money")
            add(ir["n"], "terms", where, f"`{nm}` names one cell, so its value must be a single number such as \"{{{{ {suggest} }}}}\"; this value is text (\"{v}\"). Remove the extra words (move them to the label), or remove `name`", ["blocks", ir["n"] - 1, "rows"])
        elif nm in INPUT_NAMES and v.path != INPUT_NAMES[nm]:
            add(ir["n"], "terms", where, f"`{nm}` is the workbook's name for {INPUT_NAMES[nm]}; this row shows {v.path}. Use another name", ["blocks", ir["n"] - 1, "rows"])
        elif nm in RESERVED_NAMES - set(INPUT_NAMES):
            add(ir["n"], "terms", where, f"`{nm}` is used by the workbook's own formulas; choose another name", ["blocks", ir["n"] - 1, "rows"])
        if nm in seen:
            add(ir["n"], "terms", where, f"`{nm}` is already used by block {seen[nm]}; Excel names must be unique", ["blocks", ir["n"] - 1, "rows"])
        seen[nm] = ir["n"]


def fit_check(ir: dict, spec: dict, add) -> None:
    """Length limits apply to the filled-in text, so they are checked on the bound block, not on the template."""
    t, n = ir["type"], ir["n"]
    props = block_schema(t)["properties"]

    def over(where: str, text, node: dict, key: str) -> None:
        mx = node.get("x-maxChars")
        src = node.get("x-limit-from")
        if src and src not in (spec.get("outputs") or []):
            return  # a limit that comes from the deck does not apply to a spec that does not ask for a deck
        if mx and isinstance(text, str) and len(text) > mx:
            why = f" because the {src} has room for no more" if src else ""
            shown = text if len(text) <= 48 else text[:45] + "..."
            add(n, t, where, f"is {len(text)} characters once filled in (\"{shown}\"); the limit is {mx}{why}; shorten the text", ["blocks", n - 1, key])

    for key, node in props.items():
        v = ir.get(key)
        if v in (None, "", []):
            continue
        if node.get("type") == "string":
            over(key, v, node, key)
        elif node.get("type") == "array":
            it = node["items"]
            for i, x in enumerate(v):
                if it.get("type") == "string" and isinstance(x, str):
                    over(f"{key}[{i}]", x, it, key)
                elif isinstance(x, dict):
                    for k, val in x.items():
                        sub = it.get("properties", {}).get(k)
                        if sub and isinstance(val, str):
                            over(f"{key}[{i}].{k}", val, sub, key)
                elif isinstance(x, list):
                    cell = it["properties"]["cells"]["items"]
                    for j, val in enumerate(x):
                        over(f"{key}[{i}].cells[{j}]", val, cell, key)


def validate(spec_path: str | Path) -> Result:
    res = _validate(spec_path)
    _settle(res)
    return res


def _validate(spec_path: str | Path) -> Result:
    spec_path = Path(spec_path)
    res = Result(spec_path=spec_path)
    P = res.problems

    def add(block, btype, where, msg, path=None, sev="error", root=None):
        line = loader.line_at(root if root is not None else res.spec, path) if path is not None else None
        P.append(Problem(block, btype, where, msg, line, sev))

    # -- pass 1: parse
    try:
        spec, repaired = loader.load_spec_file(spec_path)
        for line, msg in repaired:
            P.append(Problem(None, None, "", msg, line))
    except loader.SpecSyntaxError as e:
        P.append(Problem(None, None, "", str(e), e.line))
        return res
    except FileNotFoundError:
        P.append(Problem(None, None, "", f"{spec_path} does not exist"))
        return res
    if not isinstance(spec, dict):
        P.append(Problem(None, None, "", "the file must be a mapping with spec, brand, data, outputs and blocks at the top", 1))
        return res
    res.spec = spec

    # -- pass 2: structure
    top = spec_schema()
    top["properties"]["blocks"] = {"type": "array", "minItems": 1, "description": "the proposal's blocks, in reading order", "x-example": [{"type": "text", "title": "...", "text": "..."}]}
    top.pop("$defs", None)
    for e in sorted(Draft202012Validator(top).iter_errors(spec), key=lambda e: [str(x) for x in e.absolute_path]):
        path = list(e.absolute_path)
        where = _fmt_path(path)
        if e.validator == "required":
            for k in [k for k in e.validator_value if k not in e.instance]:
                ex = {"spec": 'spec: "proposal/1"', "brand": "brand: forest", "data": 'data:\n    customer: data/customer.json\n    policy: data/policy.yaml',
                      "outputs": "outputs: [deck, letter, workbook]", "blocks": "blocks:\n    - type: cover\n      title: \"...\""}.get(k, "")
                add(None, None, where, f"missing `{k}`" + (f"; write:\n    {ex}" if ex else ""), path, root=spec)
        elif e.validator == "additionalProperties":
            for k in [k for k in e.instance if k not in e.schema["properties"]]:
                near = difflib.get_close_matches(k, list(e.schema["properties"]), 1, 0.5)
                add(None, None, _fmt_path(path + [k]), f"unknown field `{k}`" + (f"; did you mean `{near[0]}`?" if near else "") + f" Allowed: {', '.join(e.schema['properties'])}", path + [k], root=spec)
        elif e.validator == "enum":
            near = difflib.get_close_matches(str(e.instance), list(OUTPUTS), 1, 0.4)
            add(None, None, where, f"`{e.instance}` is not an output; choose from {', '.join(OUTPUTS)}" + (f" (did you mean `{near[0]}`?)" if near else "") + ". HTML and PDF are always written", path, root=spec)
        elif e.validator == "const":
            add(None, None, where, f"must be `{e.validator_value}` (the spec version this tool reads), not `{e.instance}`", path, root=spec)
        elif e.validator == "type":
            want = e.validator_value
            add(None, None, where, f"must be {'a list' if want == 'array' else 'a mapping' if want == 'object' else 'text'}, not {type(e.instance).__name__}", path, root=spec)
        else:
            add(None, None, where, e.message, path, root=spec)

    skip: set[int] = set()
    blocks = spec.get("blocks")
    if isinstance(blocks, list):
        for i, b in enumerate(blocks, 1):
            base = ["blocks", i - 1]
            if not isinstance(b, dict):
                add(i, "?", "", "must be a mapping that starts with `type:`; write:\n    - type: text\n      title: \"...\"\n      text: \"...\"", base)
                skip.add(i)
                continue
            t = b.get("type")
            if t not in BLOCKS:
                near = difflib.get_close_matches(str(t), list(BLOCKS), 1, 0.4)
                add(i, str(t), "type", f"`{t}` is not a block type" + (f"; did you mean `{near[0]}`?" if near else "") + f" Block types: {', '.join(BLOCKS)}", base + ["type"] if t is not None else base)
                skip.add(i)
                continue
            errs = sorted(Draft202012Validator(block_schema(t)).iter_errors(b), key=lambda e: [str(x) for x in e.absolute_path])
            translated = [(e, *translate(e, t, base)) for e in errs]
            # A misnamed field makes the real field "missing" too; one message ("rename it") says both.
            renamed = {(tuple(list(e.absolute_path)), m.group(1)) for e, _, msg, _ in translated if e.validator == "additionalProperties"
                       for m in [re.search(r"did you mean `(\w+)`", msg)] if m}  # fmt: skip
            for e, where, msg, p in translated:
                if e.validator == "required" and (tuple(list(e.absolute_path)), re.match(r"'(\w+)'", e.message).group(1)) in renamed:
                    continue
                P.append(Problem(i, t, where, msg, loader.line_at(spec, base + p)))
            if errs:
                skip.add(i)

    # -- pass 3: meaning
    brand = spec.get("brand")
    if isinstance(brand, str):
        res.brand_path = BRANDS_DIR / f"brand-{brand}.json"
        if not res.brand_path.is_file():
            near = difflib.get_close_matches(brand, brands(), 1, 0.4)
            add(None, None, "brand", f"`{brand}` is not a brand" + (f"; did you mean `{near[0]}`?" if near else "") + f" Brands: {', '.join(brands())}", ["brand"])
            res.brand_path = None
    data_cfg = spec.get("data") if isinstance(spec.get("data"), dict) else {}
    for key, loadf in (("customer", lambda p: json.loads(p.read_text())), ("policy", loader.load_file)):
        rel = data_cfg.get(key)
        if not isinstance(rel, str):
            continue
        p = (spec_path.parent / rel)
        try:
            setattr(res, "data" if key == "customer" else "policy", loadf(p))
        except FileNotFoundError:
            names = [x.name for x in p.parent.iterdir()] if p.parent.is_dir() else []
            near = difflib.get_close_matches(p.name, names, 1, 0.5)
            hint = f"; did you mean {Path(rel).parent / near[0]}?" if near else (f"; that folder holds {', '.join(sorted(names))}" if names else "")
            add(None, None, f"data.{key}", f"{rel} does not exist (paths are relative to the spec file){hint}", ["data", key])
        except (json.JSONDecodeError, loader.SpecSyntaxError) as e:
            add(None, None, f"data.{key}", f"{rel} cannot be read: {e}", ["data", key])
    if res.data is None or res.policy is None or not isinstance(blocks, list):
        return res
    for i, c in enumerate(res.policy.get("clauses") or [], 1):
        for k in ("id", "title", "text", "source"):
            if not c.get(k):
                add(None, None, f"policy clause {i}", f"missing `{k}` in {data_cfg.get('policy')}; every clause needs id, title, text and source (the source line is printed beside the clause)", None)

    res.calc = C.derive(res.data)
    ctx = Ctx(root=spec)
    res.doc = bind_spec(spec, res.data, res.policy, res.calc, ctx, skip)
    P.extend(ctx.problems)
    res.notes.extend(ctx.notes)

    seen_names: dict = {}
    for b in res.doc["blocks"]:
        fit_check(b, spec, add)
        if b["type"] == "terms":
            name_check(b, add, seen_names)
    outs = spec.get("outputs") if isinstance(spec.get("outputs"), list) else []
    kinds = {b["type"] for b in res.doc["blocks"]}
    for o in [o for o in outs if o in OUTPUTS]:
        feeders = blocks_for(o)
        if not kinds & set(feeders):
            add(None, None, f"outputs", f"`{o}` is requested but no block renders in it; add one of: {', '.join(feeders)}", ["outputs"])
    for b in res.doc["blocks"]:
        if b["type"] == "covenants" and "deck" in outs and len(b["rows"]) > 3:
            add(b["n"], "covenants", "items", f"{len(b['rows'])} covenants selected; the deck shows at most 3 columns; list at most 3 ids in `items`", ["blocks", b["n"] - 1, "items"])
    if blocks and isinstance(blocks[0], dict) and blocks[0].get("type") != "cover" and not skip & {1}:
        add(1, str(blocks[0].get("type")), "", "the first block is not a `cover`; the deck and letter open with one", ["blocks", 0], sev="warning")
    if "letter" in outs and "signoff" not in kinds and not skip:
        add(None, None, "blocks", "outputs include `letter` but there is no `signoff` block, so the letter has no closing or signature", ["blocks"], sev="warning")
    return res


def _settle(res: Result) -> None:
    """Order by severity then line, and drop a problem that was reported twice (a repeat checks every item)."""
    seen, out = set(), []
    for p in sorted(res.problems, key=lambda p: (p.severity != "error", p.line or 10**6, p.block or 0)):
        key = (p.block, p.where, p.msg)
        if key not in seen:
            seen.add(key)
            out.append(p)
    res.problems[:] = out


def report(res: Result) -> str:
    _settle(res)
    errs = [p for p in res.problems if p.severity == "error"]
    warns = [p for p in res.problems if p.severity != "error"]
    lines = [f"{'ERROR' if p.severity == 'error' else 'warning'}  {p}" for p in res.problems]
    lines += [f"note     {n}" for n in res.notes]
    lines.append(f"{res.spec_path.name}: {len(errs)} error(s), {len(warns)} warning(s)" + ("" if errs else " - valid"))
    return "\n".join(lines)
