"""Generates ai-prompt.txt and the README block tables from blockdefs.BLOCKS, so a model sees exactly what the
validator enforces."""

from __future__ import annotations

import json
from pathlib import Path

import calc as C
from blockdefs import BLOCKS, COMMON, FILTERS, OUTPUTS, spec_schema
from validate import example_yaml

HERE = Path(__file__).resolve().parent


def data_paths(customer: dict, calc: dict) -> list[str]:
    out: list[str] = []

    def walk(v, p):
        if isinstance(v, dict):
            for k, x in v.items():
                walk(x, f"{p}.{k}" if p else k)
        elif isinstance(v, list):
            if v and isinstance(v[0], dict):
                out.append(f"{p}  (list of {len(v)}; use `repeat: {p}` with `as: x`, then {{{{ x.{', '.join(v[0])} }}}})")
            else:
                out.append(f"{p}  (list)")
        else:
            kind = "empty (null): guard with `when: " + p + "`" if v is None else "number" if isinstance(v, (int, float)) and not isinstance(v, bool) else "text"
            out.append(f"{p}  ({kind}: {json.dumps(v) if v is not None else 'null'})")

    walk(customer, "")
    out.append("")
    out += [f"calc.{k}  (worked out from the facility)" for k in calc]
    out.append("covenant.<metric>.threshold / .frequency / .name  (the borrower's covenant of that metric: dscr, leverage, liquidity)")
    return out


def field_table() -> str:
    lines = []
    for name, b in BLOCKS.items():
        lines.append(f"### `{name}`: {b['summary']}")
        lines.append("")
        lines.append("| Field | Type and limit | Required | Example |")
        lines.append("|---|---|---|---|")
        for k, f in b["fields"].items():
            t = f["type"]
            if t == "string":
                t = f"text, max {f['x-maxChars']} characters once filled in" if "x-maxChars" in f else "text"
            elif t == "array":
                it = f["items"]
                if it.get("type") == "object":
                    t = f"list of {{{', '.join(it['properties'])}}}, {f['minItems']} to {f['maxItems']}"
                else:
                    t = f"list of text (max {it['x-maxChars']} characters each once filled in), {f['minItems']} to {f['maxItems']}"
            req = "yes" if k in b["required"] else ""
            ex = json.dumps(f["x-example"], ensure_ascii=False).replace("|", "\\|")
            lines.append(f"| `{k}` | {t}. {f['description']} | {req} | `{ex}` |")
        lines.append("")
        lines.append("Renders in: " + "; ".join(f"**{o}**: {d}" for o, d in b["renders"].items()))
        lines.append("")
    return "\n".join(lines)


def matrix() -> str:
    outs = ["html", "deck", "letter", "workbook"]
    head = "| Block | PDF/HTML | Deck | Letter | Workbook |\n|---|---|---|---|---|\n"
    rows = []
    for n, b in BLOCKS.items():
        cells = [("yes" if o in b["renders"] else "-") for o in outs]
        rows.append(f"| `{n}` | {cells[0]} | {cells[1]} | {cells[2]} | {cells[3]} |")
    return head + "\n".join(rows)


def build_prompt(customer_path: Path, policy_path: Path, examples: list[Path], task: str) -> str:
    import loader

    customer = json.loads(customer_path.read_text())
    policy = loader.load_file(policy_path)
    calc = C.derive(customer)
    parts = []
    parts.append("# Write a proposal spec\n")
    parts.append("You write one YAML file that describes a client loan proposal. A tool turns it into an HTML page, a PDF, a "
                 "PowerPoint deck, a Word letter and an Excel workbook. You write what the proposal says, in blocks; the tool "
                 "does the layout. Numbers and names come from the customer data by reference, never typed in.\n")
    parts.append("## Rules\n")
    parts.append(
        "1. Start with `spec: proposal/1`, then `brand`, `data`, `outputs` and `blocks`. `brand` is `forest` or `harbor`. "
        f"`outputs` lists any of {', '.join(OUTPUTS)} (HTML and PDF are always written).\n"
        "2. `blocks` is a list in reading order. Every block starts with `type:`. Use only the fields listed for that type.\n"
        "3. Put any value that contains `{{` in double quotes.\n"
        "4. Fill values from the data with `{{ path }}` or `{{ path | filter }}`. One filter at most. Filters: "
        + "; ".join(f"`{k}` ({v})" for k, v in FILTERS.items()) + ".\n"
        "5. `when:` keeps a block or row only when a data path is set (`when: guarantor`), unset (`when: not guarantor`) or compares "
        "(`when: calc.dscr >= 1.25`). `repeat: <list>` with `as: <name>` repeats a block or row per list item.\n"
        "6. A `clause` block names a clause id from the policy list below; the text and its policy source come from the policy file.\n"
        "7. Keep text short: the deck has fixed room, and the limits below are enforced.\n"
        "8. Do not type amounts, rates, dates or names that exist in the data.\n")
    parts.append("## Block types\n")
    parts.append("Every block also accepts `when`, `repeat` and `as`.\n")
    parts.append(field_table())
    parts.append("## JSON Schema (the same rules, machine readable)\n")
    parts.append("```json\n" + json.dumps(spec_schema(), separators=(",", ":"), ensure_ascii=False) + "\n```\n")
    parts.append("## Data for this proposal\n")
    parts.append("Paths you can use in `{{ }}` (the sample value shows the type):\n")
    parts.append("```\n" + "\n".join(data_paths(customer, calc)) + "\n```\n")
    parts.append("Policy clause ids you can use in `clause:`:\n")
    parts.append("\n".join(f"- `{c['id']}`: {c['title']}" for c in policy["clauses"]) + "\n")
    parts.append("Data files are `data/customer.json` and `data/policy.yaml`, relative to the spec file.\n")
    for i, ex in enumerate(examples, 1):
        parts.append(f"## Example {i}\n")
        parts.append("```yaml\n" + ex.read_text() + "```\n")
    parts.append("## Task\n")
    parts.append(task + "\n")
    parts.append("Reply with the YAML only.\n")
    return "\n".join(parts)
