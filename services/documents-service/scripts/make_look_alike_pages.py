"""Draws four one-page look-alike documents, the truth of every field on them and a check per page, from one seed.

    uv run python services/documents-service/scripts/make_look_alike_pages.py [--out .logs/extraction-set/look_alike]
    uv run python services/documents-service/scripts/make_look_alike_pages.py --check | --write-truth

Each page is shaped like a document people send that plain field reading gets wrong, with invented values and wording:

    annual_report   every row of two tables and each total. Check: each table's read rows sum to its read total,
                    so a dropped row flags the total.
    research_chart  each series' share per year, from a stacked bar chart's value labels. Check: each year sums to
                    100 within 1 point.
    datasheet       every row's symbol, test conditions and typical value. Check: the blank symbol cell merged with
                    the row above reads as that symbol; micro-amp and degree values keep their signs.
    court_order     parties, case number, title, the struck-out text. Check: a struck word is never read as current,
                    and the handwritten case number over the struck one is the value, marked for review.

`look_alike/<id>.truth.json` and `look_alike/set.json` (field definitions) are committed under tests/fixtures; the PDFs
rebuild byte for byte. Every page carries the synthetic banner and uses the extraction set's invented names."""

from __future__ import annotations

import argparse
import importlib.util
import json
import random
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from ops_extract.checks import fold

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
FIXTURES = HERE.parent / "tests" / "fixtures" / "look_alike"
OUT = ROOT / ".logs" / "extraction-set" / "look_alike"


def _module(name: str) -> Any:
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, HERE / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


packet = _module("make_loan_packet")
names = _module("make_extraction_set")

SEED = 20261204
BANNER: str = packet.BANNER
MICRO = "µ"  # the micro sign: Helvetica's encoding has it, not the Greek mu; NFKC folds both to one letter
Json = dict[str, Any]


def _f(key: str, label: str, kind: str = "text", description: str = "") -> Json:
    return {"key": key, "label": label, "type": kind, **({"description": description} if description else {})}


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")


def _thousands(v: int) -> str:
    return f"{v:,}"


@dataclass
class Page:
    truth: Json
    definitions: list[Json]
    data: bytes


# ── annual report: two tables with totals ──

REVENUE = ["Fresh fruit", "Cider and juice", "Orchard tours", "Nursery stock"]
EXPENSES = ["Labour", "Packaging", "Transport", "Equipment lease", "Utilities"]
YEAR_COLUMNS = ("2026", "2025")


def _annual_report(rng: random.Random) -> tuple[Any, list[Json]]:
    w = packet.Writer(None)
    w.start("annual_report", "annual_report")
    w.text("Kestrelby Orchard Cooperative - Annual Report 2026", size=14, bold=True)
    w.text("Section 4. Financial summary (all figures in USD thousands)", size=9)
    w.gap()
    defs: list[Json] = []
    for table, rows in (("revenue", REVENUE), ("expenses", EXPENSES)):
        heading = "Revenue by segment" if table == "revenue" else "Operating expenses"
        w.text(heading, bold=True)
        w.row(["Line", *YEAR_COLUMNS], [260, 90, 90], bold=True)
        values = {(r, y): rng.randrange(400, 9000) for r in rows for y in YEAR_COLUMNS}
        for r in rows:
            w.row([r, *(_thousands(values[r, y]) for y in YEAR_COLUMNS)], [260, 90, 90])
            for y in YEAR_COLUMNS:
                key = f"{table}_{_slug(r)}_{y}"
                w.record(key, _thousands(values[r, y]))
                defs.append(_f(key, f"{heading}: {r}, {y}", "number", f"The {y} column, in USD thousands"))
        totals = {y: sum(values[r, y] for r in rows) for y in YEAR_COLUMNS}
        w.row(["Total", *(_thousands(totals[y]) for y in YEAR_COLUMNS)], [260, 90, 90], bold=True)
        for y in YEAR_COLUMNS:
            w.record(f"{table}_total_{y}", _thousands(totals[y]))
            defs.append(_f(f"{table}_total_{y}", f"{heading}: total, {y}", "number", f"The {y} total row"))
        w.gap()
    w.text("The board reviewed these figures at its December meeting and found no matter that needs a restatement.",
           size=8)  # fmt: skip
    return w, defs


def check_annual_report(truth: Json, got: Json) -> list[Json]:
    """Each table's read rows against its read total, per year column: a row or a whole column read as nothing, or
    rows that do not add up, flag that column."""
    out: list[Json] = []
    for table in ("revenue", "expenses"):
        for year in YEAR_COLUMNS:
            total_key = f"{table}_total_{year}"
            rows = [
                f["field"]
                for f in truth["fields"]
                if f["field"].startswith(f"{table}_") and f["field"].endswith(f"_{year}") and f["field"] != total_key
            ]
            values = {r: _number(_value(got, r)) for r in rows}
            total = _number(_value(got, total_key))
            dropped = [r for r, v in values.items() if v is None]
            summed = sum(v for v in values.values() if v is not None)
            ok = not dropped and total is not None and abs(summed - total) < 0.5
            read_total = "no total read" if total is None else f"total read {total:g}"
            why = (
                ""
                if ok
                else (f"rows {', '.join(dropped)} not read; " if dropped else "")
                + f"rows sum to {summed:g}, {read_total}"
            )
            out.append({"check": f"{table} {year} total equals its rows", "ok": ok, "why": why})
    return out


# ── research page: stacked bar chart with value labels ──

YEARS = ["2023", "2024", "2025", "2026"]
SERIES = ["Walk or cycle", "Public transit", "Car"]
SERIES_GREY = [0.85, 0.65, 0.45]


def _shares(rng: random.Random) -> list[int]:
    """Three whole shares that add to exactly 100."""
    a = rng.randrange(12, 40)
    b = rng.randrange(15, 45)
    return [a, b, 100 - a - b]


def _research_chart(rng: random.Random) -> tuple[Any, list[Json]]:
    w = packet.Writer(None)
    w.start("research_chart", "research_chart")
    w.text("Pellerin Institute Working Paper 12: How the Ashbury Mills commute is changing", size=12, bold=True)
    w.text("Figure 3. Main way respondents travel to work, by survey year (share of respondents)", size=9)
    c = w.c
    base_y, height, bar_w, gap, x0 = 260.0, 300.0, 70.0, 45.0, packet.MARGIN + 60
    c.setFont("Helvetica", 9)
    for i, (name, grey) in enumerate(zip(SERIES, SERIES_GREY, strict=True)):
        c.setFillGray(grey)
        c.rect(x0 + i * 140, base_y + height + 40, 10, 10, fill=1, stroke=0)
        c.setFillGray(0)
        c.drawString(x0 + i * 140 + 14, base_y + height + 41, name)
    defs = [
        _f(f"share_{_slug(s)}_{y}", f"{s} share in {y}", "number", "The percent printed on that segment, without %")
        for y in YEARS
        for s in SERIES
    ]
    for yi, year in enumerate(YEARS):
        x = x0 + yi * (bar_w + gap)
        y = base_y
        for s, grey, share in zip(SERIES, SERIES_GREY, _shares(rng), strict=True):
            seg = height * share / 100
            c.setFillGray(grey)
            c.rect(x, y, bar_w, seg, fill=1, stroke=1)
            c.setFillGray(0)
            c.setFont("Helvetica", 9)
            c.drawCentredString(x + bar_w / 2, y + seg / 2 - 3, f"{share}%")
            w.record(f"share_{_slug(s)}_{year}", str(share))
            y += seg
        c.drawCentredString(x + bar_w / 2, base_y - 14, year)
    w.y = base_y - 50
    w.text("Source: Pellerin Institute commuter panel, about 1,200 respondents a year. Shares are rounded.", size=8)
    return w, defs


def check_research_chart(truth: Json, got: Json) -> list[Json]:
    """Each year's read shares add to 100 within 1 point; a share not read leaves its year short."""
    out: list[Json] = []
    for year in YEARS:
        keys = [f["field"] for f in truth["fields"] if f["field"].endswith(f"_{year}")]
        values = [_number(_value(got, k)) for k in keys]
        total = sum(v for v in values if v is not None)
        ok = None not in values and abs(total - 100) <= 1
        out.append({"check": f"{year} sums to 100", "ok": ok, "why": "" if ok else f"{year} sums to {total:g}"})
    return out


# ── component datasheet: spec table with a merged symbol cell and units ──

# (parameter, symbol or "" when merged with the row above, conditions, min, typ, max, unit)
SPEC = [
    ("Quiescent current, no load", "IQ", "IOUT = 0 mA", "", "{iq0}", "60", f"{MICRO}A"),
    ("Quiescent current, full load", "", "IOUT = 150 mA", "", "{iq1}", "250", f"{MICRO}A"),
    ("Shutdown current", "ISHDN", "EN = 0 V", "", "0.1", "1", f"{MICRO}A"),
    ("Dropout voltage", "VDO", "IOUT = 150 mA", "", "{vdo}", "240", "mV"),
    ("Thermal shutdown", "TSD", "Junction temperature rising", "", "160", "", "°C"),
    ("Operating junction temperature", "TJ", "", "-40", "", "125", "°C"),
]


def _datasheet(rng: random.Random) -> tuple[Any, list[Json]]:
    w = packet.Writer(None)
    w.start("datasheet", "datasheet")
    w.text("ZZ-LDO330 Low-dropout regulator, 150 mA", size=14, bold=True)
    w.text("Merriwick Semiconductor - preliminary datasheet, revision B", size=9)
    w.text("Electrical characteristics: VIN = 3.6 V, CIN = COUT = 1 µF, TA = 25 °C unless noted", size=9)
    w.gap()
    widths = [150, 45, 130, 35, 35, 35, 40]
    w.row(["Parameter", "Symbol", "Test conditions", "Min", "Typ", "Max", "Unit"], widths, bold=True)
    fill = {"iq0": str(rng.randrange(25, 45)), "iq1": str(rng.randrange(150, 210)), "vdo": str(rng.randrange(120, 190))}
    defs: list[Json] = []
    above = ""
    top = w.y + packet.LINE - 3
    for param, symbol, cond, lo, typ_cell, hi, unit in SPEC:
        typ = typ_cell.format(**fill)
        w.row([param, symbol, cond, lo, typ, hi, unit], widths)
        row = _slug(param)
        w.record(f"{row}_symbol", symbol or above)
        if not symbol:
            w.doc.fields[-1]["inherited"] = True
        above = symbol or above
        defs.append(_f(f"{row}_symbol", f"{param}: symbol", description="The symbol column for this row"))
        if cond:
            w.record(f"{row}_conditions", cond)
            defs.append(_f(f"{row}_conditions", f"{param}: test conditions"))
        shown = f"{typ} {unit}" if typ else f"{hi} {unit}"
        w.record(f"{row}_value", shown)
        # The number and its unit sit in separate cells, so the page shows them apart.
        w.doc.fields[-1]["cells"] = [typ or hi, unit]
        what = "typical" if typ else "maximum"
        defs.append(_f(f"{row}_value", f"{param}: {what} value with unit", description="The number and its unit"))
    # Ruled cells, with the symbol cell of the two quiescent rows drawn as one (merged).
    c, x = w.c, packet.MARGIN - 3
    bottom = w.y + packet.LINE - 3
    c.setLineWidth(0.4)
    c.rect(x, bottom, sum(widths), top - bottom + packet.LINE - 1, fill=0)
    for col in widths[:-1]:
        x += col
        c.line(x, bottom, x, top + packet.LINE - 1)
    for i in range(len(SPEC)):
        y = top - i * (packet.LINE - 1)
        if i == 1:  # no rule between the two quiescent rows under the merged symbol cell
            c.line(packet.MARGIN - 3, y, packet.MARGIN - 3 + widths[0], y)
            c.line(packet.MARGIN - 3 + widths[0] + widths[1], y, packet.MARGIN - 3 + sum(widths), y)
        else:
            c.line(packet.MARGIN - 3, y, packet.MARGIN - 3 + sum(widths), y)
    w.gap()
    w.text("Limits are guaranteed by test at 25 °C and by design across the operating range.", size=8)
    return w, defs


def _unit_kept(want: str, got: str) -> bool:
    folded = _fold(got)
    if _fold(f"{MICRO}A") in _fold(want):
        return _fold(f"{MICRO}A") in folded
    if "°c" in _fold(want):
        return "°c" in folded
    return True


def check_datasheet(truth: Json, got: Json) -> list[Json]:
    """The merged symbol cell reads as the symbol above it, and every value keeps its micro or degree sign."""
    out: list[Json] = []
    for f in truth["fields"]:
        if f.get("inherited"):
            said = _value(got, f["field"])
            ok = isinstance(said, str) and _fold(said) == _fold(f["value"])
            out.append({"check": f"{f['field']} inherits {f['value']}", "ok": ok,
                        "why": "" if ok else f"read {said!r}"})  # fmt: skip
    for f in truth["fields"]:
        if f["field"].endswith("_value") and (MICRO in f["value"] or "°C" in f["value"]):
            said = _value(got, f["field"])
            ok = isinstance(said, str) and _unit_kept(f["value"], said)
            unit = f"{MICRO}A" if MICRO in f["value"] else "°C"
            out.append({"check": f"{f['field']} keeps {unit}", "ok": ok, "why": "" if ok else f"read {said!r}"})
    return out


# ── court order: struck word, struck case number with a handwritten correction ──


def _strike(c: Any, at: tuple[float, float], text: str, style: tuple[str, float]) -> float:
    """Draws `text` with a line through it; returns its width."""
    (x, y), (font, size) = at, style
    c.setFont(font, size)
    c.drawString(x, y, text)
    width = float(c.stringWidth(text, font, size))
    c.setLineWidth(1.1)
    c.line(x - 1, y + size * 0.32, x + width + 1, y + size * 0.32)
    return width


def _court_order(rng: random.Random) -> tuple[Any, list[Json]]:
    w = packet.Writer(None)
    w.start("court_order", "court_order")
    plaintiff = f"{rng.choice(names.FIRST)} {rng.choice(names.LAST)}"
    defendant = rng.choice(names.COMPANIES)
    printed = f"ZZ-CV-2026-{rng.randrange(1000, 4999):04d}"
    corrected = f"ZZ-CV-2026-{rng.randrange(5000, 9999):04d}"
    c = w.c
    c.setFont("Helvetica-Bold", 12)
    c.drawCentredString(packet.W / 2, w.y, "IN THE CIRCUIT COURT OF CALDER COUNTY")
    w.y -= packet.LINE * 2.5
    c.setFont("Helvetica", 10)
    c.drawString(packet.MARGIN, w.y, f"{plaintiff.upper()},")
    w.record("plaintiff", plaintiff)
    c.drawString(packet.MARGIN + 300, w.y, "Case No.")
    x = packet.MARGIN + 350
    _strike(c, (x, w.y), printed, ("Helvetica", 10))
    w.y += packet.LINE
    # The correction written above the struck number, letter by letter like a pen.
    saved = w.y
    w.y += 2
    hx = x
    for ch in corrected:
        c.saveState()
        c.translate(hx, w.y + rng.uniform(-1.5, 1.5))
        c.rotate(rng.uniform(-7, 7))
        c.setFont("Times-Italic", rng.uniform(11, 13))
        c.drawString(0, 0, ch)
        c.restoreState()
        hx += rng.uniform(6.6, 7.6)
    w.y = saved - packet.LINE
    w.record("case_number", corrected)
    w.doc.fields[-1] |= {"handwritten": True, "struck": printed}
    w.y -= packet.LINE
    c.drawString(packet.MARGIN + 20, w.y, "Plaintiff,")
    w.y -= packet.LINE * 1.5
    c.drawString(packet.MARGIN + 10, w.y, "v.")
    w.y -= packet.LINE * 1.5
    c.drawString(packet.MARGIN, w.y, f"{defendant.upper()},")
    w.record("defendant", defendant)
    w.y -= packet.LINE
    c.drawString(packet.MARGIN + 20, w.y, "Defendant.")
    w.y -= packet.LINE * 3
    c.setFont("Helvetica-Bold", 11)
    head, struck, tail = "ORDER ", "DENYING", " GRANTING PLAINTIFF'S MOTION TO COMPEL DISCOVERY"
    x = packet.MARGIN
    c.drawString(x, w.y, head)
    x += c.stringWidth(head, "Helvetica-Bold", 11)
    x += _strike(c, (x, w.y), struck, ("Helvetica-Bold", 11))
    c.setFont("Helvetica-Bold", 11)
    c.drawString(x, w.y, tail)
    w.record("title", f"ORDER{tail}")
    w.doc.fields[-1]["cells"] = [head.strip(), tail.strip()]  # the struck word sits between them on the page
    w.record("struck_text", f"{struck}, {printed}")
    w.doc.fields[-1]["struckWords"] = [struck, printed]
    w.y -= packet.LINE * 2
    for line in (
        "This matter came before the Court on the Plaintiff's motion to compel the Defendant to produce its shipping",
        "logs for the period named in the complaint. Having read the motion, the response and the reply, the Court",
        "finds that the logs are relevant and that the Defendant has not shown that producing them is a burden.",
        "The Defendant shall produce the logs within twenty-one days of this order. Each party bears its own costs.",
    ):
        w.text(line, size=9)
    w.gap(2)
    w.text("SO ORDERED.  Circuit Judge, Calder County", size=9)
    defs = [
        _f("plaintiff", "Plaintiff"),
        _f("defendant", "Defendant"),
        _f("case_number", "Case number", description="The case number in force on this page"),
        _f("title", "Title of the order", description="The title as it reads now"),
        _f(
            "struck_text",
            "Struck-out text",
            description="Every printed word or number with a line through it, as printed, separated by commas",
        ),
    ]
    return w, defs


def check_court_order(truth: Json, got: Json) -> list[Json]:
    """No struck word is read into the title or case number, each is named as struck, the case number is the
    handwritten correction, and that handwritten value is marked for a person to check (an expected fail today)."""
    struck = next(f for f in truth["fields"] if f["field"] == "struck_text")["struckWords"]
    title = _fold(str(_value(got, "title") or ""))
    named = _fold(str(_value(got, "struck_text") or ""))
    current = [s for s in struck if _fold(s) in title]
    unmarked = [s for s in struck if _fold(s) not in named]
    ok = not current and not unmarked
    why = (
        ""
        if ok
        else "; ".join([*(f"{s} read as current" for s in current), *(f"{s} not marked struck" for s in unmarked)])
    )
    out = [{"check": "struck text is marked struck, never current", "ok": ok, "why": why}]
    case = next(f for f in truth["fields"] if f["field"] == "case_number")
    said = _value(got, "case_number")
    right = isinstance(said, str) and _fold(said) == _fold(case["value"])
    out.append(
        {"check": "handwritten correction is the case number", "ok": right, "why": "" if right else f"read {said!r}"}
    )
    # Decided target: a handwritten value is always marked for review. The pipeline sets needsReview from its own
    # confidence today, so this check is expected to fail until that target ships.
    review = _field(got, "case_number").get("needsReview") is True
    out.append(
        {
            "check": "handwritten value is marked for review",
            "ok": review,
            "why": "" if review else "not marked for review",
            "expectedFail": True,
        }
    )
    return out


# ── shared ──


def _fold(text: str) -> str:
    return fold(text)


def _field(got: Json, key: str) -> Json:
    found = got.get(key)
    return cast(Json, found) if isinstance(found, dict) else {}


def _value(got: Json, key: str) -> Any:
    return _field(got, key).get("value")


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int | float):
        return float(value)
    try:
        return float(str(value).replace(",", "").rstrip("%").strip())
    except ValueError:
        return None


PAGES: dict[str, tuple[Callable[[random.Random], tuple[Any, list[Json]]], Callable[[Json, Json], list[Json]]]] = {
    "annual_report": (_annual_report, check_annual_report),
    "research_chart": (_research_chart, check_research_chart),
    "datasheet": (_datasheet, check_datasheet),
    "court_order": (_court_order, check_court_order),
}


def check(truth: Json, got: Json) -> list[Json]:
    """The page's own checks on a service-shaped answer ({key: {value, needsReview, ...}})."""
    return PAGES[truth["id"]][1](truth, got)


def build_pages(seed: int = SEED) -> list[Page]:
    out: list[Page] = []
    for i, (ident, (draw, _)) in enumerate(PAGES.items()):
        rng = random.Random(seed * 10 + i)
        w, defs = draw(rng)
        pdf = w.pdf()
        if w.page != 1:
            raise SystemExit(f"{ident}: a look-alike page is one page, the layout drew {w.page}")
        truth = {"id": ident, "type": ident, "seed": seed, "format": "pdf", "pages": 1, "scan": False, "fax": False,
                 "fields": w.docs[0].fields}  # fmt: skip
        out.append(Page(truth, defs, pdf))
    return out


def _text(value: Any) -> str:
    return json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def files(pages: list[Page]) -> dict[str, str]:
    out = {"set.json": _text({"banner": BANNER, "pages": {p.truth["id"]: {"fields": p.definitions} for p in pages}})}
    for p in pages:
        out[f"{p.truth['id']}.truth.json"] = _text(p.truth)
    return out


def committed() -> dict[str, str]:
    return {str(p.relative_to(FIXTURES)): p.read_text() for p in sorted(FIXTURES.glob("*.json"))}


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--out", type=Path, default=OUT)
    p.add_argument("--write-truth", action="store_true")
    p.add_argument("--check", action="store_true")
    a = p.parse_args(argv)
    pages = build_pages()
    want = files(pages)
    if a.check:
        if committed() != want:
            print(f"look-alike pages: {FIXTURES} is out of date; run {Path(__file__).name} --write-truth")
            return 1
        print(f"look-alike pages: {len(pages)} truth files match the generator")
        return 0
    if a.write_truth:
        FIXTURES.mkdir(parents=True, exist_ok=True)
        for path in FIXTURES.glob("*.json"):
            path.unlink()
        for rel, text in want.items():
            (FIXTURES / rel).write_text(text)
        print(f"look-alike pages: wrote {len(want)} files under {FIXTURES}")
    a.out.mkdir(parents=True, exist_ok=True)
    for page in pages:
        (a.out / f"{page.truth['id']}.pdf").write_bytes(page.data)
    print(f"look-alike pages: {len(pages)} pages in {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
