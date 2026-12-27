"""Deck renderer: spec blocks to slides of the deck-blocks library (read-only reuse), one slide per block that renders
in the deck. Fit errors come back from the library as `slide N (...)`; they are mapped to the spec block here, so a
person edits the spec, not the slide."""

from __future__ import annotations

import re
from pathlib import Path

import common as K  # first: puts deck-blocks on sys.path
import blocks as lib  # noqa: I001  deck-blocks/blocks.py
import build_deck  # noqa: I001
from blockdefs import BLOCKS

ICON = {"dscr": "gauge", "leverage": "scale", "liquidity": "hand-coins"}


def steps(c, d: dict) -> None:
    """Light page: numbered step cards joined by a line. Written against the library's drawing context (box, text, head,
    footer); it is the one layout this proposal needed that the nine library blocks do not have."""
    b = c.brand
    c.need(d, "kicker", "title", "steps")
    c.page(False)
    top = c.head(d["kicker"], d["title"])
    items = d["steps"]
    n, gap = len(items), 43
    cw = (lib.CONTENT_W - gap * (n - 1)) / n
    inner = cw - 64
    y0 = top + 70
    heights = []
    for st in items:
        th, _ = c.measure(st["title"], inner, 44, bold=True, lh=1.15)
        dh, _ = c.measure(st["text"], inner, 32, lh=1.3)
        heights.append(190 + th + 18 + dh + 56)
    h = max(heights)
    if y0 + h > lib.CONTENT_BOTTOM:
        c.fail("steps", f"cards need {h:.0f}px; only {lib.CONTENT_BOTTOM - y0:.0f}px fit (shorter step text)", soft=True)
    d_circle = 96
    for i, st in enumerate(items):
        x = lib.MARGIN + i * (cw + gap)
        if i < n - 1:  # drawn first so each card covers the part of the line that runs behind it
            c.hline(x + 32 + d_circle, y0 + 36 + d_circle / 2, x + cw + gap + 32, y0 + 36 + d_circle / 2, b.border, lw=4, name="step link")
        c.box(x, y0, cw, h, fill=b.card, line=b.border, radius=b.radius, name="step card")
        c.box(x + 32, y0 + 36, d_circle, d_circle, fill=b.brand, kind="ellipse", name="step number disc")
        c.text(x + 32, y0 + 36, d_circle, str(i + 1), size=44, color=b.on_brand, font="mono", bold=True, align="c", anchor="ctr", h=d_circle, max_lines=1, name="step number")
        _, th = c.text(x + 32, y0 + 190, inner, st["title"], size=44, color=b.text, bold=True, lh=1.15, max_lines=2, name="step title")
        c.text(x + 32, y0 + 190 + th + 18, inner, st["text"], size=32, color=b.muted, lh=1.3, max_lines=5, name="step text")
    c.footer(d.get("footer"))


def figure(c, d: dict) -> None:
    """Dark page: one figure across the full width and the sentence under it. The library's `stat` keeps the right 40%
    for a dot chart and fits only about six characters at 240 px; a payment such as $4,979.84 needs the whole width."""
    b = c.brand
    c.need(d, "kicker", "number", "statement")
    c.page(True)
    c.kicker(d["kicker"], 79, bold=False)
    c.text(lib.MARGIN, 200, lib.CONTENT_W, d["number"], size=240, color=b.accent, bold=True, lh=1.0, h=240, max_lines=1, name="number")
    _, sh = c.title(lib.MARGIN, 502, 1180, d["statement"], size=56, color=b.on_dark, bold=False, lh=1.15, max_lines=3)
    if d.get("note"):
        c.text(lib.MARGIN, 502 + sh + 48, 1180, d["note"], size=28, color=b.accent, font="mono", max_lines=2, name="note")
    c.footer(d.get("footer"))


lib.BLOCKS["steps"] = steps  # registered next to the library's own blocks so build_deck dispatches on the name
lib.BLOCKS["figure"] = figure


def _tone(passes: bool) -> str:
    return "ok" if passes else "alert"


def slides(res, footer: str) -> tuple[list[dict], list[int]]:
    """Slide dicts for the library, and the spec block number behind each slide."""
    doc, cur, data = res.doc, K.currency(res.doc), res.doc["data"]
    out: list[dict] = []
    owners: list[int] = []

    def add(slide: dict, n: int) -> None:
        slide["footer"] = footer
        out.append(slide)
        owners.append(n)

    for b in doc["blocks"]:
        if "deck" not in BLOCKS[b["type"]]["renders"]:
            continue
        t, n = b["type"], b["n"]
        kicker = {"cover": data["lender"]["name"], "terms": "The facility", "table": "The detail", "schedule": "Repayment",
                  "covenants": "Covenants", "flow": "Next steps"}.get(t, "")  # fmt: skip
        if t == "cover":
            pr = data.get("proposal") or {}
            sub = b.get("text") or f"Prepared for {data['borrower']['name']}"
            add({"block": "cover", "kicker": data["lender"]["name"], "title": str(b["title"]), "subtitle": str(sub),
                 "motif": {"tag": "Loan", "bands": [str(x) for x in b.get("items", [])], "highlight": data["borrower"]["name"]}}, n)  # fmt: skip
        elif t == "stat":
            add({"block": "figure", "kicker": str(b["title"]), "number": str(b["figure"]), "statement": str(b["text"]),
                 **({"note": str(b["source"])} if b.get("source") else {})}, n)  # fmt: skip
        elif t == "terms":
            rows = [[str(r["label"]), str(r["value"])] for r in b["rows"]]
            add({"block": "table", "kicker": kicker, "title": str(b["title"]), "columns": ["Term", "Detail"], "widths": [32, 68], "align": ["l", "l"],
                 "rows": rows, **({"source": str(b["source"])} if b.get("source") else {})}, n)  # fmt: skip
        elif t == "schedule":
            ys = b["yearly"]
            rows = [[f"Year {y['year']}", K.money2(y["payments"], cur), K.money2(y["interest"], cur), K.money2(y["principal"], cur), K.money2(y["close"], cur)] for y in ys]
            rows.append([{"text": "Total", "bold": True}, {"text": K.money2(sum(y["payments"] for y in ys), cur), "bold": True},
                         {"text": K.money2(sum(y["interest"] for y in ys), cur), "bold": True}, {"text": K.money2(sum(y["principal"] for y in ys), cur), "bold": True}, ""])  # fmt: skip
            add({"block": "table", "kicker": kicker, "title": str(b["title"]), "columns": ["Year", "Payments", "Interest", "Principal", "Balance at year end"],
                 "widths": [16, 21, 21, 21, 21], "align": ["l", "r", "r", "r", "r"], "rows": rows, **({"source": str(b["source"])} if b.get("source") else {})}, n)  # fmt: skip
        elif t == "covenants":
            cols = []
            for c in b["rows"]:
                cols.append({
                    "icon": ICON.get(c["metric"], "scale"), "title": c["name"], "sub": f"tested {c['frequency']}",
                    "rows": [
                        {"name": "Required", "desc": K.cov_requirement(c, cur)},
                        {"name": "Pro forma", "chip": "Pass" if c["passes"] else "Fail", "chip_style": "solid" if c["passes"] else "outline", "desc": K.cov_value(c["metric"], c["actual"], cur)},
                        {"name": "Headroom", "desc": f"{K.pct1(c['headroom'])} inside the limit" if c["headroom"] >= 0 else f"{K.pct1(-c['headroom'])} outside the limit"},
                    ],
                })  # fmt: skip
            add({"block": "columns", "kicker": kicker, "title": str(b["title"]), "columns": cols}, n)
        elif t == "table":
            rows, total = K.table_with_total(b["items"], b["rows"], cur)
            align = ["r" if total and total[j] and total[j] != "Total" else "l" for j in range(len(b["items"]))]
            body = [list(r) for r in rows]
            if total:
                body.append([{"text": x, "bold": True} if x else "" for x in total])
            add({"block": "table", "kicker": kicker, "title": str(b["title"]), "columns": list(b["items"]), "align": align, "rows": body,
                 **({"source": str(b["source"])} if b.get("source") else {})}, n)  # fmt: skip
        elif t == "flow":
            add({"block": "steps", "kicker": kicker, "title": str(b["title"]), "steps": [{"title": str(s["title"]), "text": str(s["text"])} for s in b["items"]]}, n)
    return out, owners


def build(res, brand_name: str, out: Path, fonts_dir: Path | None, fallback_fonts: bool = False) -> tuple[Path, list[str]]:
    """Writes the .pptx. Returns (path, warnings). Raises ValueError listing every fit problem by spec block."""
    brand = K.load_brand(brand_name, fallback_fonts)
    pr = res.doc["data"].get("proposal") or {}
    footer = "  ·  ".join(x for x in (res.doc["data"]["lender"]["name"], f"Proposal {pr['reference']}" if pr.get("reference") else "",
                                      f"Valid until {K.long_date(pr['valid_until'])}" if pr.get("valid_until") else "") if x)  # fmt: skip
    sl, owners = slides(res, footer)
    deck = {"title": res.doc["title"], "transition": "fade", "slides": sl}
    prs, problems, metrics = build_deck.build(deck, brand, K.DECK_BLOCKS, fonts_dir, K.DECK_BLOCKS / "assets" / "icons")
    if problems:
        mapped = []
        for p in problems:
            m = re.match(r"slide (\d+) \((\w+)\) (.*)", p)
            if m:
                n = owners[int(m.group(1)) - 1]
                bt = next(b["type"] for b in res.doc["blocks"] if b["n"] == n)
                mapped.append(f"block {n} ({bt}) in the deck: {m.group(3)}")
            else:
                mapped.append(p)
        raise ValueError("\n".join(mapped))
    out.parent.mkdir(parents=True, exist_ok=True)
    prs.save(out)
    return out, metrics.warnings
