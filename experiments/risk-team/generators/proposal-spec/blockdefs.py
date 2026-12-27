"""The one source of truth for the proposal spec: every block type, its fields, limits and where it renders.

The JSON Schema (`schema/proposal.schema.json`), the field tables in the README, the schema section of `ai-prompt.txt`,
the "write this instead" hints in validation messages and the block-to-output mapping are all generated from `BLOCKS`
below. Add a block type here and all five follow; nothing else lists block fields."""

from __future__ import annotations

OUTPUTS = ("deck", "letter", "workbook")  # chosen in the spec; html and pdf are always produced
RENDERS = ("html", "deck", "letter", "workbook")  # pdf is the html printed, so it follows html

FILTERS = {
    "money": "a number as currency, from facility.currency: 250000 -> $250,000",
    "percent": "a fraction as a percentage: 0.0725 -> 7.25%",
    "date": "an ISO date as text: 2026-12-14 -> December 14, 2026",
    "words": "an amount in words: 250000 -> two hundred fifty thousand dollars",
    "ratio": "a number as a coverage ratio: 1.4731 -> 1.47x",
}

COMPARATORS = ("==", "!=", ">=", "<=", ">", "<")

# Shared field vocabulary. Each block picks from it and may tighten a limit; `limit_from` names the output that sets it.
_S = {"type": "string", "minLength": 1}


def s(max_len: int, desc: str, example: str, limit_from: str | None = None) -> dict:
    # Not JSON Schema `maxLength`: the limit applies to the text after {{ }} is filled, which the schema cannot see.
    d = {**_S, "x-maxChars": max_len, "description": desc, "x-example": example}
    if limit_from:
        d["x-limit-from"] = limit_from
    return d


def strings(max_items: int, max_len: int, desc: str, example: list[str], min_items: int = 1, limit_from: str | None = None) -> dict:
    d = {"type": "array", "minItems": min_items, "maxItems": max_items, "items": {**_S, "x-maxChars": max_len},
         "description": desc, "x-example": example}  # fmt: skip
    if limit_from:
        d["x-limit-from"] = limit_from
    return d


def objects(props: dict, required: list[str], desc: str, example: list[dict], min_items: int = 1, max_items: int = 20, extra: dict | None = None) -> dict:
    item = {"type": "object", "additionalProperties": False, "required": required, "properties": {**props, **(extra or {})}}
    return {"type": "array", "minItems": min_items, "maxItems": max_items, "items": item, "description": desc, "x-example": example}


# Row-level controls shared by every list of rows: skip a row, or repeat it over a list in the data.
ROW_CONTROLS = {
    "when": {"type": "string", "description": "Keep this row only when the condition holds: a data path, `not path`, or `path >= 1.25`", "x-example": "guarantor"},
    "repeat": {"type": "string", "description": "Repeat this row once per item of a list in the data", "x-example": "use_of_funds"},
    "as": {"type": "string", "pattern": "^[a-z_][a-z0-9_]*$", "description": "Name for the current item inside a repeat, used as {{ name.field }}", "x-example": "u"},
}

BLOCKS: dict[str, dict] = {
    "cover": {
        "label": "Cover",
        "summary": "Opening page: the proposal title, one line under it and up to four at-a-glance chips.",
        "fields": {
            "title": s(70, "Proposal title", "{{ facility.amount | money }} term loan", "deck"),
            "text": s(140, "One line under the title", "Prepared for {{ borrower.name }}", "deck"),
            "items": strings(4, 24, "Chips shown beside the title", ["{{ facility.term_months }} months", "{{ facility.rate | percent }} fixed"], 1, "deck"),
        },
        "required": ["title"],
        "renders": {
            "html": "Hero band with the lender name, title, line and chips",
            "deck": "Dark cover slide; chips become the labelled bands",
            "letter": "Letterhead block, date, addressee, `Re:` line and salutation",
        },
    },
    "text": {
        "label": "Text",
        "summary": "A short heading with a paragraph and optional bullets.",
        "fields": {
            "title": s(60, "Section heading", "Why this structure fits"),
            "text": s(700, "Paragraph", "Five years matches the useful life of the racking and the van."),
            "items": strings(8, 160, "Bullets under the paragraph", ["Fixed rate for the full term"], 1),
        },
        "required": ["title", "text"],
        "renders": {"html": "Section with paragraph and bullets", "letter": "Heading 2, paragraph, bullet list"},
    },
    "stat": {
        "label": "Headline figure",
        "summary": "One large number and the sentence that explains it.",
        "fields": {
            "title": s(60, "Small heading above the number", "Monthly payment", "deck"),
            "figure": s(10, "The number, already formatted", "{{ calc.payment | money }}", "deck"),
            "text": s(220, "What the number means", "a month for {{ facility.term_months }} months, fixed at {{ facility.rate | percent }}", "deck"),
            "source": s(100, "Where the number comes from", "Harborline pricing sheet, December 2026"),
        },
        "required": ["title", "figure", "text"],
        "renders": {"html": "Large figure panel", "deck": "Dark slide with the figure at 240 px"},
    },
    "terms": {
        "label": "Terms",
        "summary": "The facility terms as label and value rows.",
        "fields": {
            "title": s(60, "Table heading", "Facility at a glance", "deck"),
            "rows": objects(
                {
                    "label": s(40, "Row label", "Interest rate"),
                    "value": s(120, "Row value", "{{ facility.rate | percent }} fixed"),
                    "name": {"type": "string", "pattern": "^[A-Z][A-Za-z0-9]*$", "description": "Excel name for this cell, when the value is a single number", "x-example": "Rate"},
                },
                ["label", "value"], "Label and value rows", [{"label": "Amount", "value": "{{ facility.amount | money }}", "name": "Amount"}], 2, 12, ROW_CONTROLS,
            ),
            "source": s(100, "Where the terms come from", "Harborline commercial rate sheet"),
        },
        "required": ["title", "rows"],
        "renders": {"html": "Two-column table", "deck": "Table slide", "letter": "Word table with a header row",
                    "workbook": "Terms sheet: numeric rows become input cells, named when `name` is set, with PMT beneath"},  # fmt: skip
    },
    "schedule": {
        "label": "Repayment schedule",
        "summary": "The repayment schedule, worked out from the facility amount, rate and term.",
        "fields": {
            "title": s(60, "Heading", "Repayment", "deck"),
            "text": s(200, "Sentence under the heading", "Equal monthly payments; interest is charged on the unpaid balance."),
            "source": s(100, "Note under the table", "Interest on actual balance, 30/360"),
        },
        "required": ["title"],
        "renders": {"html": "Year-by-year summary table", "deck": "Year-by-year table slide",
                    "workbook": "Schedule sheet: one formula row per payment, totals and a closing-balance check"},  # fmt: skip
    },
    "covenants": {
        "label": "Covenants",
        "summary": "Each financial covenant with its limit, the pro forma result and a pass or fail.",
        "fields": {
            "title": s(60, "Heading", "Financial covenants", "deck"),
            "text": s(200, "Sentence under the heading", "Tested quarterly from the borrower's financial statements."),
            "items": strings(3, 20, "Covenant ids to show; leave out for all", ["dscr", "leverage"], 1, "deck"),
            "source": s(100, "Note under the table", "Pro forma on 2025 financial statements"),
        },
        "required": ["title"],
        "renders": {"html": "Table with a pass/fail chip", "deck": "One column per covenant (max 3) with the result",
                    "letter": "Word table: covenant, requirement, test frequency, pro forma result",
                    "workbook": "Covenants sheet: inputs, ratio formulas and an IF test cell per covenant"},  # fmt: skip
    },
    "table": {
        "label": "Table",
        "summary": "A free table with column headings; money columns get a total row.",
        "fields": {
            "title": s(60, "Table heading", "Use of funds", "deck"),
            "items": strings(5, 30, "Column headings", ["Use", "Amount"], 2, "deck"),
            "rows": objects(
                {"cells": strings(5, 80, "One value per column", ["{{ u.item }}", "{{ u.amount | money }}"], 2)},
                ["cells"], "Table rows", [{"cells": ["Delivery van", "{{ facility.amount | money }}"]}], 1, 14, ROW_CONTROLS,
            ),
            "source": s(100, "Note under the table", "Quotes dated November 2026"),
        },
        "required": ["title", "items", "rows"],
        "renders": {"html": "Table with total row", "deck": "Table slide", "letter": "Word table with total row",
                    "workbook": "Own sheet, money cells as numbers, =SUM total row"},  # fmt: skip
    },
    "clause": {
        "label": "Policy clause",
        "summary": "A clause from the lender's policy file, filled from the data and cited to its policy source.",
        "fields": {
            "clause": {**_S, "description": "Clause id from the policy file; may use {{ }}", "x-example": "collateral.standard"},
            "title": s(60, "Overrides the clause's own heading", "Security"),
        },
        "required": ["clause"],
        "renders": {"html": "Numbered clause with its policy source", "letter": "Numbered Word list item, bold heading, source in small type"},
    },
    "flow": {
        "label": "Process steps",
        "summary": "Three to five steps in order.",
        "fields": {
            "title": s(80, "Heading", "From approval to funds in four steps", "deck"),
            "items": objects(
                {"title": s(28, "Step name", "Credit decision", "deck"), "text": s(110, "One sentence", "Committee meets on Tuesdays", "deck")},
                ["title", "text"], "Steps", [{"title": "Application", "text": "Signed application and 2025 statements"}], 3, 5,
            ),
        },
        "required": ["title", "items"],
        "renders": {"html": "Numbered step cards", "deck": "Step cards slide"},
    },
    "signoff": {
        "label": "Sign-off",
        "summary": "Closing line and signature block.",
        "fields": {
            "text": s(60, "Closing line", "Sincerely,"),
            "rows": objects(
                {"label": s(60, "Name", "{{ lender.officer.name }}"), "value": s(80, "Title", "{{ lender.officer.title }}")},
                ["label", "value"], "Signatories", [{"label": "{{ lender.officer.name }}", "value": "{{ lender.officer.title }}"}], 1, 2,
            ),
        },
        "required": ["text", "rows"],
        "renders": {"html": "Signature lines", "letter": "Closing line and signature block kept together on one page"},
    },
}

# Keys every block accepts. `repeat` clones the block once per item of a list in the data.
COMMON = {
    "type": {"type": "string", "description": "Block type"},
    "when": {"type": "string", "description": "Keep this block only when the condition holds: a data path, `not path`, or `path >= 1.25`", "x-example": "collateral"},
    "repeat": {"type": "string", "description": "Repeat this block once per item of a list in the data", "x-example": "covenants"},
    "as": {"type": "string", "pattern": "^[a-z_][a-z0-9_]*$", "description": "Name for the current item inside a repeat", "x-example": "cov"},
}

# Content reached through these keys is checked as templates; everything else is plain.
TOP_LEVEL = {"spec": "proposal/1", "title": "text", "brand": "name of brand-<name>.json", "data": "customer and policy paths",
             "outputs": list(OUTPUTS), "blocks": "list of blocks"}  # fmt: skip


def block_schema(name: str) -> dict:
    b = BLOCKS[name]
    props = {"type": {"const": name}, **{k: v for k, v in COMMON.items() if k != "type"}, **b["fields"]}
    return {"type": "object", "additionalProperties": False, "required": ["type", *b["required"]], "properties": props,
            "x-summary": b["summary"]}  # fmt: skip


def spec_schema() -> dict:
    defs = {f"block_{n}": block_schema(n) for n in BLOCKS}
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": "proposal-spec/1",
        "title": "Proposal spec",
        "type": "object",
        "additionalProperties": False,
        "required": ["spec", "brand", "data", "outputs", "blocks"],
        "properties": {
            "spec": {"const": "proposal/1"},
            "title": {"type": "string", "description": "Document title (browser tab, Word and PowerPoint properties)"},
            "brand": {"type": "string", "description": "Brand name: brand-<name>.json in the brands folder"},
            "data": {
                "type": "object", "additionalProperties": False, "required": ["customer", "policy"],
                "properties": {"customer": {"type": "string", "description": "Path to customer.json"},
                               "policy": {"type": "string", "description": "Path to policy.yaml"}},
            },  # fmt: skip
            "outputs": {"type": "array", "uniqueItems": True, "minItems": 1, "items": {"enum": list(OUTPUTS)}},
            "blocks": {
                "type": "array", "minItems": 1,
                "items": {"type": "object", "required": ["type"],
                          "allOf": [{"if": {"properties": {"type": {"const": n}}, "required": ["type"]}, "then": {"$ref": f"#/$defs/block_{n}"}} for n in BLOCKS]},
            },  # fmt: skip
        },
        "$defs": defs,
    }


def rendered_in(name: str) -> set[str]:
    return set(BLOCKS[name]["renders"])


def blocks_for(output: str) -> list[str]:
    return [n for n in BLOCKS if output in BLOCKS[n]["renders"]]
