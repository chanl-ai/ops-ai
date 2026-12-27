"""Proof run.

    python -B prove.py            all checks (needs docker with ops-ai-converter:dev and proposal-spec-converter-calc:tmp; node + Playwright)
    python -B prove.py --quick    validation checks only (no rendering)

Three groups. (1) The validator: the generated schema matches the block definitions, the five wrong specs fail with the
named messages, the examples and the second AI attempt pass. (2) Output structure: real Word styles, fields, numbering,
header rows, formulas and names in the workbook. (3) Consistency: the numbers printed in the deck and the letter are read
back from the files and compared with the numbers LibreOffice computes from the workbook's formulas. That check is shown
failing on purpose (workbook built from the old rate) and passing after the workbook is rebuilt."""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tempfile
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from jsonschema import Draft202012Validator

import blockdefs
import validate as V
from ooxml_order import ABSTRACT_NUM, LVL, PPR, RPR, TBLPR, TCPR

HERE = Path(__file__).resolve().parent
QUICK = "--quick" in sys.argv
FONTS = Path(os.environ["DECK_FONTS_DIR"]) if os.environ.get("DECK_FONTS_DIR") else None
results: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> bool:
    results.append((name, ok))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"\n        {detail}" if detail and not ok else ""))
    return ok


# ------------------------------------------------------------------------------------------------ 1. validator
def group_validator() -> None:
    print("\n-- validator")
    on_disk = json.loads((HERE / "schema" / "proposal.schema.json").read_text())
    check("schema file is what the block definitions generate", on_disk == json.loads(json.dumps(blockdefs.spec_schema())))
    good = V.validate(HERE / "proposal.yaml")
    check("golden spec is valid", good.ok, V.report(good))
    spec_ok = not list(Draft202012Validator(on_disk).iter_errors(json.loads(json.dumps(good.spec))))
    check("golden spec also passes the generated JSON Schema directly", spec_ok)
    broken = json.loads(json.dumps(good.spec))
    del broken["blocks"][2]["figure"]
    check("JSON Schema rejects a stat block without `figure`", bool(list(Draft202012Validator(on_disk).iter_errors(broken))))

    expect = {
        "bad/1-unquoted-braces.yaml": ["value starts with `{{` but is not in quotes", 'title: "{{ facility.amount | money }} term loan"'],
        "bad/2-block-types-and-fields.yaml": ["`tabel` is not a block type; did you mean `table`?", "unknown field `heading`; did you mean `title`?", "missing `figure`", "is 89 characters once filled in"],
        "bad/3-data-references.yaml": ["references facility.rate_pct which is missing; did you mean facility.rate?; available: facility.rate", "`money` needs a number", "guarantor is empty (null)", "borrower is an object"],
        "bad/4-clauses-when-repeat.yaml": ["`collateral.std` is not in the policy file; did you mean `collateral.standard`?", "references guarantr which is missing; did you mean guarantor?", "needs `as: <name>`", "`workbook` is requested but no block renders in it"],
        "bad/5-top-level.yaml": ["`forrest` is not a brand; did you mean `forest`?", "`powerpoint` is not an output", "did you mean ../data/policy.yaml?", "must be `proposal/1`"],
    }
    for f, frags in expect.items():
        text = V.report(V.validate(HERE / f))
        missing = [x for x in frags if x not in text]
        check(f"{f}: every expected message appears", not missing, f"missing: {missing}")
    a1 = V.report(V.validate(HERE / "attempt-1.yaml"))
    mistakes = ["not in quotes", "calc.monthly_payment which is missing; did you mean calc.payment?", "unknown filter `currency`; did you mean `money`?", "unknown field `closing`; did you mean `text`?", "`TermMonths` names one cell"]
    check("AI attempt 1: its 5 messages (4 mistakes, plus the later Excel-name rule) are all reported", all(m in a1 for m in mistakes) and "5 error(s)" in a1, a1)
    check("AI attempt 3 (attempt 2 with the one name fix) is valid", V.validate(HERE / "attempt-3.yaml").ok)
    check("both prompt examples are valid", all(V.validate(HERE / "examples" / f).ok for f in ("pinecrest.yaml", "larkspur.yaml")))


# ------------------------------------------------------------------------------------------------ builders
def build_outputs(spec: Path, work: Path, brand: str = "forest") -> dict[str, Path]:
    """Deck, letter and workbook (plus a LibreOffice-recalculated copy of the workbook), no PDFs."""
    import lo
    import render_deck
    import render_letter
    import render_workbook

    res = V.validate(spec)
    assert res.ok, V.report(res)
    work.mkdir(parents=True, exist_ok=True)
    out = {
        "deck": render_deck.build(res, brand, work / "deck.pptx", FONTS)[0],
        "letter": render_letter.build(res, brand, work / "letter.docx"),
        "workbook": render_workbook.build(res, brand, work / "workbook.xlsx"),
    }
    out["recalculated"] = lo.convert(out["workbook"], "xlsx:Calc MS Excel 2007 XML", work / "recalc", FONTS)[0]
    return out


def d(text: str) -> Decimal:
    t = text.replace("$", "").replace(",", "").strip()
    return Decimal(t[:-1]) / 100 if t.endswith("%") else Decimal(t[:-1]) if t.endswith("x") else Decimal(t)


def q2(x) -> Decimal:
    return Decimal(str(x)).quantize(Decimal("0.01"), ROUND_HALF_UP)


# ------------------------------------------------------------------------------------------------ fact readers
def deck_facts(p: Path) -> dict:
    from pptx import Presentation

    prs, terms, texts = Presentation(p), {}, []
    for slide in prs.slides:
        flat = []
        for sh in slide.shapes:
            if sh.has_table:
                rows = [[c.text for c in r.cells] for r in sh.table.rows]
                if rows[0][:2] == ["Term", "Detail"]:
                    terms = {r[0]: r[1] for r in rows[1:]}
            elif sh.has_text_frame and sh.text_frame.text.strip():
                flat.append(sh.text_frame.text.strip())
        texts.append(flat)
    cov = next(t for t in texts if any("Debt service coverage" in x for x in t))
    i = cov.index("Pro forma")
    dscr = next(x for x in cov[i:] if re.fullmatch(r"\d+\.\d\dx", x))
    chip = cov[i + 1]
    stat = next(t for t in texts if "Monthly payment".upper() in " ".join(t).upper() and any(re.fullmatch(r"\$[\d,]+\.\d\d", x) for x in t))
    return {"amount": d(terms["Loan amount"]), "rate": d(terms["Interest rate (fixed)"]), "payment": d(terms["Monthly payment"]),
            "headline payment": d(next(x for x in stat if re.fullmatch(r"\$[\d,]+\.\d\d", x))), "dscr": d(dscr), "dscr result": chip}  # fmt: skip


def letter_facts(p: Path) -> dict:
    from docx import Document

    doc = Document(p)
    terms = {}
    cov = {}
    for t in doc.tables:
        head = [c.text for c in t.rows[0].cells]
        if head[:2] == ["Term", "Detail"]:
            terms = {r.cells[0].text: r.cells[1].text for r in t.rows[1:]}
        if head[0] == "Covenant":
            cov = {r.cells[0].text: [c.text for c in r.cells] for r in t.rows[1:]}
    body = "\n".join(par.text for par in doc.paragraphs)
    pay = re.search(r"Monthly payments of (\$[\d,]+\.\d\d)", body)
    return {"amount": d(terms["Loan amount"]), "rate": d(terms["Interest rate (fixed)"]), "payment": d(terms["Monthly payment"]),
            "headline payment": d(pay.group(1)), "dscr": d(cov["Debt service coverage ratio"][3]), "dscr result": cov["Debt service coverage ratio"][5]}  # fmt: skip


def workbook_facts(recalculated: Path) -> dict:
    import openpyxl

    wb = openpyxl.load_workbook(recalculated, data_only=True)
    terms = {r[0].value: r[1].value for r in wb["Terms"].iter_rows(min_col=1, max_col=2) if r[0].value}
    cov = next(r for r in wb["Covenants"].iter_rows(min_col=1, max_col=6) if r[0].value == "Debt service coverage ratio")
    pay = q2(terms["Monthly payment"])
    return {"amount": Decimal(str(terms["Loan amount"])), "rate": Decimal(str(terms["Interest rate (fixed)"])), "payment": pay, "headline payment": pay,
            "dscr": q2(cov[3].value), "dscr result": cov[5].value}  # fmt: skip


def compare(facts: dict[str, dict]) -> list[str]:
    """One line per fact on which the outputs disagree."""
    bad = []
    for key in next(iter(facts.values())):
        vals = {name: f[key] for name, f in facts.items()}
        if len({str(v) for v in vals.values()}) > 1:
            bad.append(f"{key}: " + ", ".join(f"{n} {v}" for n, v in vals.items()))
    return bad


def read_all(o: dict[str, Path]) -> dict[str, dict]:
    return {"deck": deck_facts(o["deck"]), "letter": letter_facts(o["letter"]), "workbook": workbook_facts(o["recalculated"])}


# ------------------------------------------------------------------------------------------------ 2 and 3
def order_problems(docx_path: Path) -> list[str]:
    """Word rejects (or silently repairs) elements written out of schema order, and LibreOffice does not mind, so a render in
    LibreOffice proves nothing here. Checks the property containers in every part, and the numbering part's own rules:
    abstractNum elements before num elements, and the children of abstractNum and lvl in order."""
    import zipfile

    from lxml import etree

    w = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    seqs = {w + "pPr": PPR, w + "tcPr": TCPR, w + "tblPr": TBLPR, w + "rPr": RPR, w + "lvl": LVL, w + "abstractNum": ABSTRACT_NUM}
    bad = []
    with zipfile.ZipFile(docx_path) as z:
        for name in z.namelist():
            if not re.match(r"word/(document|styles|numbering|header\d*|footer\d*)\.xml", name):
                continue
            root = etree.fromstring(z.read(name))
            for tag, seq in seqs.items():
                for el in root.iter(tag):
                    idx = [seq.index(c.tag.removeprefix(w)) for c in el if c.tag.removeprefix(w) in seq]
                    if idx != sorted(idx):
                        bad.append(f"{name}: <{tag.removeprefix(w)}> children {[c.tag.removeprefix(w) for c in el]}")
            if name.endswith("numbering.xml"):
                kinds = [c.tag.removeprefix(w) for c in root if c.tag.removeprefix(w) in ("abstractNum", "num")]
                if kinds != sorted(kinds, key=lambda k: k != "abstractNum"):
                    bad.append(f"{name}: an abstractNum comes after a num")
    return bad


def group_structure(o: dict[str, Path]) -> None:
    print("\n-- output structure")
    import openpyxl
    from docx import Document

    bad = order_problems(o["letter"])
    check("Word XML: pPr, rPr, tcPr, tblPr, numbering abstractNum and lvl children are in schema order", not bad, "\n        ".join(bad[:4]) + (f"\n        ... {len(bad)} in all" if len(bad) > 4 else ""))
    doc = Document(o["letter"])
    styles = {p.style.name for p in doc.paragraphs}
    check("letter uses real Word styles (Heading 2, Clause, List Bullet, Small)", {"Heading 2", "Clause", "List Bullet", "Small"} <= styles, str(styles))
    check("letter has 7 numbered clause paragraphs from the Clause style", sum(p.style.name == "Clause" for p in doc.paragraphs) == 7)
    xml = doc.element.xml
    check("every letter table has a repeating header row", len(doc.tables) == 3 and xml.count("<w:tblHeader") == 3)
    foot = "".join(s.footer._element.xml + s.first_page_footer._element.xml for s in doc.sections)
    check("letter footer carries PAGE and NUMPAGES fields", "PAGE" in foot and "NUMPAGES" in foot)
    numbering = doc.part.numbering_part.element.xml
    check("clause numbering is a Word numbering definition", 'w:abstractNumId="71"' in numbering)

    wb = openpyxl.load_workbook(o["workbook"])
    names = set(wb.defined_names)
    check("workbook has named ranges for the inputs", {"Amount", "Rate", "TermMonths", "FirstPayment", "Payment"} <= names, str(names))
    pay = next(c for r in wb["Terms"].iter_rows(min_col=2, max_col=2) for c in r if isinstance(c.value, str) and "PMT" in c.value)
    check("monthly payment is a PMT formula, not a pasted number", pay.value.startswith("=ROUND(-PMT(Rate/12,TermMonths,Amount)"), pay.value)
    sched = wb["Schedule"]
    rows = [r for r in sched.iter_rows(min_row=1, min_col=4, max_col=4) if isinstance(r[0].value, str) and r[0].value.startswith("=IF(A")]
    check("schedule has one formula row per payment (60)", len(rows) == 60, str(len(rows)))
    tests = [c.value for r in wb["Covenants"].iter_rows(min_col=6, max_col=6) for c in r if isinstance(c.value, str) and c.value.startswith("=IF(")]
    check("each covenant has an IF test cell", len(tests) >= 3, str(tests))


def group_consistency(work: Path) -> None:
    spec = HERE / "proposal.yaml"
    a = build_outputs(spec, work / "a")
    base = read_all(a)
    group_structure(a)
    print("\n-- consistency across deck, letter and workbook")
    check("baseline rate 7.25%: deck, letter and workbook agree", not compare(base), "\n        ".join(compare(base)))
    check("workbook PMT, computed by LibreOffice, equals the payment printed in the deck (4979.84)", base["workbook"]["payment"] == Decimal("4979.84") == base["deck"]["payment"])

    # same spec, customer.json with the rate changed to 8.00%
    other = work / "rate8"
    shutil.copytree(HERE / "data", other / "data")
    shutil.copy(HERE / "proposal.yaml", other / "proposal.yaml")
    cj = other / "data" / "customer.json"
    cj.write_text(cj.read_text().replace('"rate": 0.0725', '"rate": 0.08'))
    b = build_outputs(other / "proposal.yaml", work / "b")
    new = read_all(b)
    check("rate changed to 8.00%: deck, letter and workbook agree", not compare(new), "\n        ".join(compare(new)))
    moved = all(new[k]["payment"] != base[k]["payment"] and new[k]["rate"] == Decimal("0.08") for k in new)
    check("the new rate moved the payment in all three outputs", moved, str({k: (base[k]["payment"], new[k]["payment"]) for k in new}))

    # the check has to be able to fail: new deck and letter, workbook still built from the old rate
    stale = {**read_all({**b, "workbook": a["workbook"], "recalculated": a["recalculated"]})}
    problems = compare(stale)
    print("        stale workbook, as read back:", *problems, sep="\n          ")
    check("ON PURPOSE: deck and letter at 8.00% with the old workbook are reported as different", len(problems) >= 3 and any(p.startswith("payment") for p in problems))
    check("after rebuilding the workbook from the same customer.json they agree again", not compare(read_all(b)))

    # `when:` and `repeat:` follow the data: a guarantor appears as an eighth clause
    g = work / "guarantor"
    shutil.copytree(HERE / "data", g / "data")
    shutil.copy(HERE / "proposal.yaml", g / "proposal.yaml")
    cj = g / "data" / "customer.json"
    cj.write_text(cj.read_text().replace('"guarantor": null', '"guarantor": {"name": "Priya Raman"}'))
    res = V.validate(g / "proposal.yaml")
    check("a guarantor in customer.json adds the guaranty clause (when:)", res.ok and [b["id"] for b in res.doc["blocks"] if b["type"] == "clause"].count("guaranty.personal") == 1, V.report(res))


def group_files() -> None:
    print("\n-- exported files (out/<brand>/)")
    import pages

    for brand in ("forest", "harbor"):
        out = HERE / "out" / brand
        if not (out / "proposal.pdf").is_file():
            check(f"{brand}: out/ is populated (run make export)", False)
            continue
        for pdf in sorted(out.glob("*.pdf")):
            check(f"{brand}/{pdf.name}: no text in the margins", not pages.words_outside(pdf), str(pages.words_outside(pdf)[:5]))
        fonts = pages.pdf_fonts(out / "proposal-letter.pdf")
        want = "PublicSans" if brand == "forest" else "Lato"
        check(f"{brand}: the letter PDF uses the brand font {want}", any(want in f for f in fonts), str(fonts))


def main() -> int:
    group_validator()
    if not QUICK:
        work = Path(tempfile.mkdtemp(prefix="proposal-prove-"))
        try:
            group_consistency(work)
        finally:
            shutil.rmtree(work, ignore_errors=True)
        group_files()
    failed = [n for n, ok in results if not ok]
    print(f"\n{len(results) - len(failed)} of {len(results)} checks pass" + (f"; failed: {failed}" if failed else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
