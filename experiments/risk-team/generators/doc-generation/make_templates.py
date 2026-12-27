"""Builds templates/loan-agreement.docx and templates/portfolio-deck.pptx. Run once; the outputs are the templates.

The loan template puts placeholders where real templates break them: split across runs with different formatting,
inside table cells, in the header and footer, and in a repeating table row. Sample wording only, not legal advice."""

from __future__ import annotations

from pathlib import Path

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor
from pptx import Presentation
from pptx.enum.shapes import PP_PLACEHOLDER as PH
from pptx.oxml.ns import qn as pqn
from pptx.enum.text import MSO_ANCHOR
from pptx.util import Inches as PI

HERE = Path(__file__).parent
NAVY = RGBColor(0x1F, 0x2A, 0x44)

CLAUSES = [
    ("Definitions", "Capitalised terms have the meanings given in this Agreement."),
    ("Interpretation", "Headings are for convenience and do not affect the meaning of any clause."),
    ("Currency", "All payments are made in {{ loan.currency }} in immediately available funds."),
    ("Disbursement", "The Lender disburses the principal to the account the Borrower names in writing."),
    ("Conditions precedent", "Disbursement requires signed security documents and evidence of insurance."),
    ("Use of proceeds", "The Borrower uses the loan only for the purpose stated in the loan terms."),
    ("Payment dates", "If a payment date is not a business day, payment is due on the next business day."),
    ("Application of payments", "Payments apply first to costs, then to interest, then to principal."),
    ("Prepayment", "The Borrower may prepay all or part of the loan on ten days' notice without penalty."),
    ("Late charge", "A payment more than ten days late carries a charge of {{ loan.late_fee_pct | pct }} of the instalment."),
    ("Default interest", "Overdue amounts bear interest at two percentage points above the contract rate."),
    ("Computation", "Interest accrues daily on the basis of a 360-day year."),
    ("Taxes", "Payments are made free of withholding unless the law requires otherwise."),
    ("Increased costs", "The Borrower reimburses the Lender for costs that arise from a change in law."),
    ("Representations", "The Borrower is duly organised and has authority to sign this Agreement."),
    ("No conflict", "Signing this Agreement does not breach the Borrower's constitutional documents."),
    ("Financial statements", "Statements given to the Lender fairly present the Borrower's financial condition."),
    ("No litigation", "No proceeding is pending that could affect the Borrower's ability to repay."),
    ("Title to collateral", "The Borrower owns the collateral free of any other lien."),
    ("Insurance", "The Borrower keeps the collateral insured for its full replacement value."),
    ("Reporting", "The Borrower delivers annual financial statements within 120 days of the year end."),
    ("Compliance certificates", "Each quarter the Borrower certifies each covenant calculation in writing."),
    ("Inspection", "The Lender may inspect the collateral on reasonable notice."),
    ("Maintenance", "The Borrower keeps the collateral in good repair."),
    ("Negative pledge", "The Borrower grants no other lien over the collateral."),
    ("Further debt", "The Borrower takes on no further secured debt without the Lender's consent."),
    ("Change of control", "The Borrower tells the Lender within ten days of any change of control."),
    ("Distributions", "The Borrower makes no distribution to owners while a default continues."),
    ("Books and records", "The Borrower keeps books and records in line with accepted accounting standards."),
    ("Set-off", "The Lender may set off amounts due against deposits it holds for the Borrower."),
    ("Assignment", "The Borrower may not assign this Agreement; the Lender may assign it to an affiliate."),
    ("Notices", "Notices are in writing and go to the addresses on the first page."),
    ("Waiver", "A delay in exercising a right is not a waiver of that right."),
    ("Severability", "If a clause is unenforceable, the rest of this Agreement continues in force."),
    ("Entire agreement", "This Agreement is the whole agreement between the Lender and {{ borrower.name }}."),
    ("Amendments", "An amendment is effective only if it is in writing and signed by both parties."),
    ("Counterparts", "This Agreement may be signed in counterparts, each of which is an original."),
    ("Governing law", "This Agreement is governed by the laws of {{ borrower.jurisdiction }}."),
    ("Jurisdiction", "The courts of that jurisdiction have exclusive authority over any dispute."),
    ("Jury trial", "Each party waives any right to a trial by jury."),
]


def runs(p, parts):
    """parts: (text, bold, italic). Splitting a placeholder across parts is deliberate."""
    for text, bold, italic in parts:
        r = p.add_run(text)
        r.bold, r.italic = bold or None, italic or None


def heading(doc, text):
    p = doc.add_paragraph(style="Heading 1")
    p.add_run(text)
    return p


def shade(cell, fill="E7EAF0"):
    pr = cell._tc.get_or_add_tcPr()
    sh = OxmlElement("w:shd")
    sh.set(qn("w:val"), "clear")
    sh.set(qn("w:fill"), fill)
    pr.append(sh)


def table(doc, rows, widths, style="Table Grid"):
    t = doc.add_table(rows=len(rows), cols=len(widths))
    t.style, t.autofit, t.alignment = style, False, WD_TABLE_ALIGNMENT.CENTER
    for col, w in zip(t.columns, widths):
        col.width = Inches(w)  # the grid LibreOffice reads; cell widths alone leave the columns equal there
    for row, texts in zip(t.rows, rows):
        for cell, w, text in zip(row.cells, widths, texts):
            cell.width = Inches(w)
            cell.paragraphs[0].add_run(text)
    return t


def page_field(p):
    f = OxmlElement("w:fldSimple")
    f.set(qn("w:instr"), "PAGE")
    r = OxmlElement("w:r")
    t = OxmlElement("w:t")
    t.text = "1"
    r.append(t)
    f.append(r)
    p._p.append(f)


def loan_template() -> Document:
    doc = Document()
    s = doc.sections[0]
    s.page_width, s.page_height = Inches(8.5), Inches(11)
    s.left_margin = s.right_margin = s.top_margin = s.bottom_margin = Inches(1)
    st = doc.styles
    st["Normal"].font.name, st["Normal"].font.size = "Calibri", Pt(10.5)
    st["Normal"].paragraph_format.space_after = Pt(6)
    h = st["Heading 1"]
    h.font.name, h.font.size, h.font.bold, h.font.color.rgb = "Calibri", Pt(12.5), True, NAVY
    h.paragraph_format.space_before, h.paragraph_format.space_after = Pt(14), Pt(4)
    for name in ("List Number", "List Number 2"):
        st[name].paragraph_format.space_after = Pt(3)

    hp = s.header.paragraphs[0]
    hp.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    runs(hp, [("{{ lender.", True, False), ("name }}", True, False), ("  |  Loan Agreement No. {{ loan.number }}", False, False)])
    fp = s.footer.paragraphs[0]
    fp.alignment = WD_ALIGN_PARAGRAPH.CENTER
    runs(fp, [("Confidential. Loan {{ loan.number }}. Page ", False, False)])
    page_field(fp)

    t = doc.add_paragraph()
    t.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = t.add_run("LOAN AGREEMENT")
    r.bold, r.font.size, r.font.color.rgb = True, Pt(20), NAVY
    n = doc.add_paragraph()
    n.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = n.add_run("Sample form for testing. Not legal advice.")
    r.italic, r.font.size, r.font.color.rgb = True, Pt(9), RGBColor(0x66, 0x66, 0x66)

    p = doc.add_paragraph()
    runs(p, [
        ("This Loan Agreement is made on {{ agreement_date | date }} between {{ lender.name }}, of {{ lender.address }} "
         "(the “Lender”), and ", False, False),
        ("{{ borrower.", True, False), ("na", True, True), ("me }}", True, False),  # one placeholder over three runs
        (", a {{ borrower.entity_type }} organised under the laws of {{ borrower.jurisdiction }}, of "
         "{{ borrower.address }} (the “Borrower”).", False, False),
    ])  # fmt: skip

    heading(doc, "Loan terms")
    tt = table(doc, [
        ("Borrower", "{{ borrower.name }}"),
        ("Principal", "{{ loan.amount | money_words(loan.currency) }}"),
        ("Interest rate", "{{ loan.rate_pct | pct }} per year, {{ loan.rate_type }}"),
        ("Term", "{{ loan.term_months }} months, maturing {{ loan.maturity_date | date }}"),
        ("Repayment", "{{ loan.payment_frequency }} instalments from {{ loan.first_payment_date | date }}"),
        ("Purpose", "{{ loan.purpose }}"),
    ], (1.5, 5.0))  # fmt: skip
    for row in tt.rows:
        shade(row.cells[0])
        row.cells[0].paragraphs[0].runs[0].bold = True

    heading(doc, "Collateral")
    doc.add_paragraph("The loan is secured by {{ collateral.description }}, located at {{ collateral.location }}, with an "
                      "appraised value of {{ collateral.value | money(loan.currency) }}.")  # fmt: skip

    heading(doc, "Financial covenants")
    doc.add_paragraph("The Borrower keeps to each covenant below for as long as any amount is owed.")
    ct = table(doc, [
        ("No.", "Covenant", "Requirement", "Tested"),
        ("{% each covenants as c %}{{ loop.index }}", "{{ c.name }}", "{{ c.requirement }}", "{{ c.frequency }}"),
    ], (0.5, 2.5, 2.3, 1.2))  # fmt: skip
    for cell in ct.rows[0].cells:
        shade(cell)
        cell.paragraphs[0].runs[0].bold = True

    heading(doc, "Events of default")
    for text in ("The Borrower fails to pay an amount when due and does not cure the failure within ten days.",
                 "The Borrower breaches a covenant and does not cure the breach within thirty days.",
                 "The Borrower becomes insolvent or starts a proceeding to restructure its debts."):  # fmt: skip
        doc.add_paragraph(text, style="List Number")

    doc.add_paragraph("{% if options.standard_terms %}")
    heading(doc, "Standard terms and conditions")
    for title, text in CLAUSES:
        p = doc.add_paragraph(style="List Number 2")
        runs(p, [(f"{title}. ", True, False), (text, False, False)])
    doc.add_paragraph("{% endif %}")

    heading(doc, "General")
    doc.add_paragraph("Remedies are cumulative and the Lender may exercise them in any order.", style="List Number")
    doc.add_paragraph("This Agreement binds the parties and their successors.", style="List Number")

    heading(doc, "Signatures")
    sig = table(doc, [
        ("For {{ lender.name }}", "For {{ borrower.name }}"),
        ("\n\n______________________________", "\n\n______________________________"),
        ("Name: {{ lender_signatory.name }}", "Name: {{ borrower.signatory.name }}"),
        ("Title: {{ lender_signatory.title }}", "Title: {{ borrower.signatory.title }}"),
        ("Date: ____________________", "Date: ____________________"),
    ], (3.25, 3.25), style="Normal Table")  # fmt: skip
    for cell in sig.rows[0].cells:
        cell.paragraphs[0].runs[0].bold = True
    return doc


def deck_template() -> Presentation:
    prs = Presentation()
    prs.slide_width, prs.slide_height = PI(13.333), PI(7.5)
    master = prs.slide_master
    tx = master._element.find(pqn("p:txStyles"))
    t1 = tx.find(pqn("p:titleStyle")).find(pqn("a:lvl1pPr"))
    t1.set("algn", "l")
    d = t1.find(pqn("a:defRPr"))
    d.set("sz", "3000")
    d.set("b", "1")
    for child in list(d.findall(pqn("a:solidFill"))):
        d.remove(child)
    fill = d.makeelement(pqn("a:solidFill"), {})
    fill.append(fill.makeelement(pqn("a:srgbClr"), {"val": "1F2A44"}))
    d.insert(0, fill)
    for lvl, size in zip(("lvl1pPr", "lvl2pPr", "lvl3pPr"), ("2400", "2000", "1800")):
        tx.find(pqn("p:bodyStyle")).find(pqn(f"a:{lvl}")).find(pqn("a:defRPr")).set("sz", size)

    def place(shape, l, t, w, h):
        shape.left, shape.top, shape.width, shape.height = PI(l), PI(t), PI(w), PI(h)

    titles = (PH.TITLE, PH.CENTER_TITLE)
    for shape in master.placeholders:
        kind = shape.placeholder_format.type
        if kind in titles:
            place(shape, 0.7, 0.4, 11.9, 1.1)
        elif kind == PH.BODY:
            place(shape, 0.7, 1.7, 11.9, 5.0)
    for layout in prs.slide_layouts:
        for shape in layout.placeholders:
            kind = shape.placeholder_format.type
            if layout.name == "Title Slide":
                if kind in titles:
                    place(shape, 0.8, 1.9, 11.7, 2.2)
                    shape.text_frame.vertical_anchor = MSO_ANCHOR.BOTTOM
                elif kind == PH.SUBTITLE:
                    place(shape, 0.8, 4.3, 11.7, 1.2)
                    for lvl in shape._element.iter(pqn("a:lvl1pPr")):
                        lvl.set("algn", "l")
            elif layout.name in ("Title and Content", "Title Only"):
                if kind in titles:
                    place(shape, 0.7, 0.4, 11.9, 1.1)
                elif kind in (PH.OBJECT, PH.BODY):
                    place(shape, 0.7, 1.7, 11.9, 5.0)
    return prs


if __name__ == "__main__":
    (HERE / "templates").mkdir(exist_ok=True)
    loan_template().save(HERE / "templates" / "loan-agreement.docx")
    deck_template().save(HERE / "templates" / "portfolio-deck.pptx")
    print("templates written")
