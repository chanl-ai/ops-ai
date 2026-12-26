"""Proof run. Builds every sample and awkward case, reads each file back with the repo's own reader
(ops_ingest.reading.read), converts to PDF with the product's converter image, and renders PNGs.

    /path/to/ops-ai/.venv/bin/python -B prove.py            all cases
    /path/to/ops-ai/.venv/bin/python -B prove.py --mutate   makes lookup() accept blanks and shows the cases go red

Needs docker with the ops-ai-converter:dev image (or soffice on PATH) for the PDF cases; those are reported SKIP
without one. Scratch files go to $PROVE_TMP or a fresh temp dir."""

from __future__ import annotations

import copy
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import pdfplumber
from docx import Document
from ops_ingest.reading import ReadingSettings, read

import docfill
import generate_deck as gd
import generate_loan_agreement as gl
from docfill import FillError, fill_document, money, to_pdf

HERE = Path(__file__).parent
OUT = HERE / "out"
TMP = Path(os.environ.get("PROVE_TMP") or tempfile.mkdtemp(prefix="prove-"))
PY = sys.executable
results: list[tuple[str, bool, str]] = []


def case(name: str, passed: bool, detail: str = "") -> None:
    results.append((name, passed, detail))
    print(f"{'PASS' if passed else 'FAIL'}  {name}" + (f"  [{detail}]" if detail and not passed else ""))


def text_of(path: Path) -> str:
    """The whole file as the product's reader sees it (docx is one unpaged page, pptx one page per slide)."""
    r = read(path.read_bytes(), filename=path.name, settings=ReadingSettings(ocr="off"))
    return "\n".join(p.text for p in r.pages)


def pdf_pages(pdf: Path) -> list[pdfplumber.page.Page]:
    f = pdfplumber.open(pdf)
    return list(f.pages)


def inside_margins(pdf: Path, margin: float = 30) -> list[str]:
    """Words that start or end inside the outer margin: text that ran off the page."""
    bad = []
    with pdfplumber.open(pdf) as f:
        for n, p in enumerate(f.pages, 1):
            bad += [f"p{n}:{w['text']}" for w in p.extract_words() if w["x1"] > p.width - margin or w["x0"] < margin]
    return bad


def png(pdf: Path, page: int, name: str, dpi: int = 80) -> None:
    with pdfplumber.open(pdf) as f:
        f.pages[page - 1].to_image(resolution=dpi).save(OUT / name)


def cli(script: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([PY, "-B", str(HERE / script), *args], capture_output=True, text=True, cwd=HERE)


def load(name: str) -> dict:
    return json.loads((HERE / name).read_text())


def build_loan(record: dict, terms: bool | None) -> Path:
    doc, number = gl.build(record, HERE / "templates" / "loan-agreement.docx", terms)
    path = TMP / f"loan-{number}-{'terms' if terms else 'noterms'}.docx"
    doc.save(path)
    return path


def problems_of(record: dict, terms: bool) -> list[str]:
    try:
        gl.build(record, HERE / "templates" / "loan-agreement.docx", terms)
    except FillError as e:
        return e.problems
    return []


def loan_cases() -> None:
    rec = load("loan.json")
    template = Document(HERE / "templates" / "loan-agreement.docx")
    token = "{{ borrower.name }}"
    runs_of = [[r.text for r in p.runs] for p in template.paragraphs if "borrower." in "".join(r.text for r in p.runs)]
    case("template really splits a placeholder across runs (test is not vacuous)",
         any(token in "".join(rs) and not any(token in r for r in rs) for rs in runs_of))  # fmt: skip

    # A. full agreement with the 40-clause section
    full = build_loan(rec, True)
    t = text_of(full)
    wanted = ["Harborline Credit Union", "Cedar Mill Hardware LLC", "$250,000 (two hundred fifty thousand dollars)",
              "7.25% per year, fixed", "December 14, 2026", "$410,000", "Debt service coverage ratio",
              "At least 1.25 to 1", "Priya Raman", "Tomas Veldkamp", "Jury trial", "5% of the instalment",
              "laws of Oregon"]  # fmt: skip
    case("A reads back: every key value present", all(w in t for w in wanted), str([w for w in wanted if w not in t]))
    case("A no placeholder markup left", "{{" not in t and "{%" not in t and "}}" not in t)
    d = Document(full)
    hdr, ftr = d.sections[0].header.paragraphs[0].text, d.sections[0].footer.paragraphs[0].text
    case("A header placeholders (split across runs) and footer filled",
         "Harborline Credit Union" in hdr and "HL-2026-00417" in hdr and "HL-2026-00417" in ftr, hdr + "|" + ftr)  # fmt: skip

    # B. same record, section dropped
    short = build_loan(rec, False)
    s = text_of(short)
    case("B section dropped: heading, clause 1 and clause 40 gone", all(x not in s for x in
         ("Standard terms and conditions", "Definitions.", "Jury trial")), "")  # fmt: skip
    case("B section dropped: no marker left, body intact", "{%" not in s and "Remedies are cumulative" in s)
    rec_no_fee = copy.deepcopy(rec)
    del rec_no_fee["loan"]["late_fee_pct"]
    case("B dropped section does not require its own fields", problems_of(rec_no_fee, False) == [])
    case("B included section does require them", problems_of(rec_no_fee, True) == ["missing: loan.late_fee_pct"],
         str(problems_of(rec_no_fee, True)))  # fmt: skip

    # C. missing, blank and null fields: all named, nothing written
    bad = copy.deepcopy(rec)
    del bad["borrower"]["address"]
    bad["covenants"][1]["requirement"] = "   "
    bad["loan"]["amount"] = None
    gone = TMP / "clidir"
    (TMP / "bad.json").write_text(json.dumps(bad))
    run = cli("generate_loan_agreement.py", str(TMP / "bad.json"), "--out", str(gone))
    err = run.stderr
    case("C CLI exits 2 and names every missing field",
         run.returncode == 2 and all(f"missing: {f}" in err for f in ("borrower.address", "covenants[1].requirement", "loan.amount")), err)  # fmt: skip
    case("C no file written on failure", not gone.exists())

    # D. special characters, long name, cents, line break, braces inside a value
    awk = load("loan-awkward.json")
    path = build_loan(awk, False)
    a = text_of(path)
    name = awk["borrower"]["name"]
    case("D special characters survive (& < > quotes, accents, braces in a value)",
         name in a and "{{ not a field }}" in a and "Zoë Müller-Székely" in a, "")  # fmt: skip
    case("D amount with cents in words",
         "$1,250,000.50 (one million two hundred fifty thousand dollars and fifty cents)" in a)
    case("D newline in a value becomes a line break, text intact", "Fleet refit," in a and "fuel hedging & working capital" in a)
    xml = Document(path).element.xml
    case("D reopened file is valid XML with the name escaped", "&lt;Supply&gt;" in xml and "&amp; Sons" in xml)

    # E. amounts
    table = {(0, "USD"): "$0 (zero dollars)", (1, "USD"): "$1 (one dollar)", ("0.01", "USD"): "$0.01 (one cent)",
             (21, "USD"): "$21 (twenty-one dollars)", ("250,000", "USD"): "$250,000 (two hundred fifty thousand dollars)",
             (1000000, "USD"): "$1,000,000 (one million dollars)", ("2.50", "GBP"): "£2.50 (two pounds and fifty pence)",
             ("999999999999.99", "EUR"): "€999,999,999,999.99 (nine hundred ninety-nine billion nine hundred ninety-nine million "
             "nine hundred ninety-nine thousand nine hundred ninety-nine euros and ninety-nine cents)"}  # fmt: skip
    wrong = {k: money(*k, words=True) for k, v in table.items() if money(*k, words=True) != v}
    case("E amount formatting table (zero, singular, cents, GBP, 12 digits)", not wrong, str(wrong))
    refused = [(v, c) for v, c in ((-1, "USD"), (1.234, "USD"), (True, "USD"), ("abc", "USD"), (5, "XXX"), (10**12, "USD"))
               if not _raises(lambda v=v, c=c: money(v, c, words=True))]  # fmt: skip
    case("E negative, 3 decimals, boolean, text, unknown currency, over a trillion are refused", not refused, str(refused))

    # F. bad values and a broken template
    for label, mutate, expect in (
        ("control character", lambda r: r["borrower"].update(address="Line\x00one"), "contains control characters"),
        ("date not ISO", lambda r: r.update(agreement_date="14/12/2026"), "bad value: agreement_date"),
        ("rate that is not a number", lambda r: r["loan"].update(rate_pct="seven"), "bad value: loan.rate_pct"),
        ("loan number as a path", lambda r: r["loan"].update(number="../../etc"), "bad value: loan.number"),
    ):
        r = copy.deepcopy(rec)
        mutate(r)
        case(f"F {label} refused, field named", any(expect in p for p in problems_of(r, False)), str(problems_of(r, False)))
    for label, mutate in (("empty covenants list", lambda r: r.update(covenants=[])), ("covenants not a list", lambda r: r.update(covenants="none"))):
        r = copy.deepcopy(rec)
        mutate(r)
        got = problems_of(r, False)
        case(f"F {label} refused, never a header-only table", len(got) == 1 and "covenants" in got[0], str(got))
    for v in ("NaN", "Infinity", float("nan"), "1e500"):
        r = copy.deepcopy(rec)
        r["loan"]["amount"] = v
        r["loan"]["rate_pct"] = v
        got = problems_of(r, False)
        case(f"F {v!r} as amount and rate is a reported problem, not a traceback", any("bad value: loan.amount" in g for g in got) and any("bad value: loan.rate_pct" in g for g in got), str(got))
    case("F placeholders wrapped in a tracked insertion and a content control are filled",
         _wrapped_runs_filled(rec))
    broken = Document(HERE / "templates" / "loan-agreement.docx")
    for p in broken.element.body.iter(docfill.qn("w:t")):
        if p.text == "{{ loan.purpose }}":
            p.text = "{{ loan.purpose }"
    try:
        fill_document(broken, {**rec, "options": {"standard_terms": False}})
        case("F broken placeholder in template is refused", False, "no error")
    except FillError as e:
        case("F broken placeholder in template is refused", any("broken placeholder" in p for p in e.problems), str(e.problems))


def _wrapped_runs_filled(rec: dict) -> bool:
    """A placeholder whose run sits inside w:ins (tracked insertion) or w:sdt (content control) must be filled."""
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    doc = Document()
    a, b = doc.add_paragraph("Tracked: {{ loan.number }}"), doc.add_paragraph("Control: {{ borrower.name }}")
    ins, sdt, content = OxmlElement("w:ins"), OxmlElement("w:sdt"), OxmlElement("w:sdtContent")
    for k, v in (("w:id", "9"), ("w:author", "t"), ("w:date", "2026-12-05T00:00:00Z")):
        ins.set(qn(k), v)
    run_a, run_b = a._p.findall(qn("w:r"))[0], b._p.findall(qn("w:r"))[0]
    run_a.addprevious(ins)
    ins.append(run_a)
    run_b.addprevious(sdt)
    sdt.append(content)
    content.append(run_b)
    fill_document(doc, {**rec, "options": {"standard_terms": False}})
    text = "|".join("".join(t.text or "" for t in x._p.iter(qn("w:t"))) for x in (a, b))
    return "Tracked: HL-2026-00417|Control: Cedar Mill Hardware LLC" == text


def _raises(fn) -> bool:
    try:
        fn()
    except ValueError:
        return True
    return False


def deck_cases() -> None:
    deck = load("portfolio-review.json")
    prs = gd.build(deck, HERE / "templates" / "portfolio-deck.pptx")
    path = TMP / "deck.pptx"
    prs.save(path)
    t = text_of(path)
    wanted = ["Monthly portfolio review", "Harborline Credit Union", "$412.6M", "Equipment finance", "118.4", "1.2%",
              "Jun", "371.2", "Nov", "412.6", "Lead with delinquency"]  # fmt: skip
    case("G deck reads back: title, bullets, table cells, chart categories and values, notes",
         all(w in t for w in wanted), str([w for w in wanted if w not in t]))
    case("G slide count", len(read(path.read_bytes(), filename="d.pptx", settings=ReadingSettings(ocr="off")).pages) == 6)

    bad = copy.deepcopy(deck)
    del bad["slides"][3]["columns"]
    bad["slides"][0]["bullets"] += ["a", "b", "c", "d"]
    bad["slides"][1]["bullets"][0] = "x" * 200
    bad["slides"][4]["chart"]["series"][0]["values"][2] = "n/a"
    (TMP / "bad-deck.json").write_text(json.dumps(bad))
    run = cli("generate_deck.py", str(TMP / "bad-deck.json"), "--out", str(TMP / "deckdir"))
    want = ["missing: slides[3].columns", "slides[0].bullets has 8 items", "slides[1].bullets[0] is 200 characters",
            "slides[4].chart.series[0].values"]  # fmt: skip
    case("H deck problems all named by path, exit 2", run.returncode == 2 and all(w in run.stderr for w in want), run.stderr)
    case("H no file written on failure", not (TMP / "deckdir").exists())

    odd = copy.deepcopy(deck)
    odd["title"] = 'Q&A: "Risk" <watch> list for Zoë, a very long title that goes on to describe the review of all segments'
    odd["slides"][0]["bullets"][0] = "{{ not a field }} & <b>bold?</b> 50% of 'loans'"
    odd["slides"][3]["rows"] += [[f"Segment {i}", i, i * 1.5, "1.0%", "7.0%"] for i in range(1, 7)]
    prs = gd.build(odd, HERE / "templates" / "portfolio-deck.pptx")
    p2 = TMP / "deck-odd.pptx"
    prs.save(p2)
    t2 = text_of(p2)
    case("I special characters in deck text survive", odd["title"] in t2 and "{{ not a field }} & <b>bold?</b>" in t2)
    case("I 11-row table continues on a second slide", "Portfolio by segment (cont.)" in t2, "")

    from pptx import Presentation

    tp = Presentation(HERE / "templates" / "portfolio-deck.pptx")
    for lay in tp.slide_layouts:
        if lay.name == "Title Only":
            lay._element.cSld.set("name", "Renamed")
    tp.save(TMP / "no-layout.pptx")
    try:
        gd.build(deck, TMP / "no-layout.pptx")
        case("J template without the named layout is refused", False, "no error")
    except gd.DeckError as e:
        case("J template without the named layout is refused", "Title Only" in str(e), str(e))


def render_cases() -> None:
    probe = TMP / "probe.docx"
    Document().save(probe)
    if to_pdf(probe) is None:
        for n in ("K loan PDF", "K deck PDF"):
            print(f"SKIP  {n}: no soffice and no converter image")
        return
    OUT.mkdir(exist_ok=True)
    rec, awk = load("loan.json"), load("loan-awkward.json")
    full, short, odd = build_loan(rec, True), build_loan(rec, False), build_loan(awk, True)
    pdfs = {k: to_pdf(v) for k, v in (("full", full), ("short", short), ("odd", odd))}
    for k, v in pdfs.items():
        case(f"K loan PDF ({k}) written, text off the page: none", v is not None and inside_margins(v) == [], str(inside_margins(v)[:5]))
    full_txt = "\n".join(p.extract_text() or "" for p in pdf_pages(pdfs["full"]))
    short_txt = "\n".join(p.extract_text() or "" for p in pdf_pages(pdfs["short"]))
    case("K clause numbering continues: General is 4 and 5 with and without the 40 clauses",
         all(re.search(r"4\.\s+Remedies", t) and re.search(r"5\.\s+This Agreement binds", t) for t in (full_txt, short_txt)))  # fmt: skip
    case("K 40th clause numbered 40 and PDF carries header and filled value",
         re.search(r"40\.\s+Jury trial", full_txt) is not None and "HL-2026-00417" in full_txt)  # fmt: skip
    odd_lines = [ln for pg in pdf_pages(pdfs["odd"]) for ln in (pg.extract_text() or "").splitlines()]
    case("K long borrower name wraps (never one line)", any("Estate of Margaretha" in ln and "Co." not in ln for ln in odd_lines))
    png(pdfs["full"], 1, "loan-agreement-p1.png")
    png(pdfs["odd"], 1, "loan-awkward-p1.png")

    deck = load("portfolio-review.json")
    gd.build(deck, HERE / "templates" / "portfolio-deck.pptx").save(OUT / "portfolio-review.pptx")
    dpdf = to_pdf(OUT / "portfolio-review.pptx")
    case("K deck PDF: 6 pages, no text off the slide", len(pdf_pages(dpdf)) == 6 and inside_margins(dpdf, 20) == [], str(inside_margins(dpdf, 20)[:5]))
    for n, name in ((1, "deck-slide1.png"), (5, "deck-slide5-table.png"), (6, "deck-slide6-chart.png")):
        png(dpdf, n, name, 55)
    odd_deck = copy.deepcopy(deck)
    odd_deck["title"] = ("Q&A: \"Risk\" <watch> list for Zoë, a very long title that goes on to describe the review "
                         "of all segments")  # fmt: skip
    odd_deck["slides"][1]["title"] = "A slide title long enough to need two lines when it is set at thirty points on a wide slide"
    odd_deck["slides"][3]["rows"][0][0] = "Equipment finance and leasing, including vendor and dealer-floorplan lines"
    odd_deck["slides"][3]["rows"][2][0] = "Working capital lines of credit, revolving and seasonal, with borrowing base"
    gd.build(odd_deck, HERE / "templates" / "portfolio-deck.pptx").save(TMP / "deck-long.pptx")
    lpdf = to_pdf(TMP / "deck-long.pptx")
    case("K long titles and a long table cell stay on the slide", inside_margins(lpdf, 20) == [], str(inside_margins(lpdf, 20)[:5]))
    png(lpdf, 1, "deck-long-title-slide1.png", 55)
    png(lpdf, 5, "deck-long-table-slide5.png", 55)


def main() -> int:
    if "--mutate" in sys.argv:
        # Mutation: a lookup that fills a missing key with a blank instead of raising must turn the case red.
        original = docfill.lookup

        def lenient(data, path):
            try:
                return original(data, path)
            except KeyError:
                return " "

        docfill.lookup = lenient
        loan_cases_mutated()
    else:
        loan_cases()
        deck_cases()
        render_cases()
    failed = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(failed)} passed, {len(failed)} failed")
    return 1 if failed and "--mutate" not in sys.argv else 0


def loan_cases_mutated() -> None:
    rec = load("loan.json")
    bad = copy.deepcopy(rec)
    del bad["borrower"]["address"]
    case("C (mutated) missing field is named", "missing: borrower.address" in problems_of(bad, False))
    case("A (mutated) sample still builds", problems_of(rec, True) == [])


if __name__ == "__main__":
    sys.exit(main())
