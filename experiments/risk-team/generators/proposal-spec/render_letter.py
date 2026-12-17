"""Letter renderer: python-docx, real Word styles (Normal, Heading 2, Clause, Small, Table Text), a real header row on each
table, clause numbers from a Word numbering definition, header and footer with PAGE / NUMPAGES fields. Blocks that
only make sense on a slide (stat, schedule, flow) are skipped, which is why the letter reads as a letter."""

from __future__ import annotations

import copy
from pathlib import Path

from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_TAB_ALIGNMENT
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Inches, Pt, RGBColor

import common as K
from blockdefs import BLOCKS
from ooxml_order import PPR, TBLPR, TCPR, insert_ordered

TEXT_W = 6.5  # inches between the margins
CLAUSE_NUM_ID = 71


def rgb(hexstr: str) -> RGBColor:
    return RGBColor.from_string(hexstr.lstrip("#").upper())


def style_font(style, name: str, size: float, color: str | None = None, bold: bool | None = None, italic: bool | None = None) -> None:
    f = style.font
    f.name, f.size = name, Pt(size)
    if color:
        f.color.rgb = rgb(color)
    if bold is not None:
        f.bold = bold
    if italic is not None:
        f.italic = italic
    rpr = style.element.get_or_add_rPr()
    fonts = rpr.find(qn("w:rFonts"))
    if fonts is None:
        fonts = OxmlElement("w:rFonts")
        rpr.insert(0, fonts)
    for attr in ("asciiTheme", "hAnsiTheme", "eastAsiaTheme", "cstheme"):  # a theme font would win over the name above
        fonts.attrib.pop(qn(f"w:{attr}"), None)
    for attr in ("ascii", "hAnsi", "eastAsia", "cs"):
        fonts.set(qn(f"w:{attr}"), name)


def para_fmt(style, before=0, after=6, line=1.15, keep_next=False, keep_lines=False, left=None) -> None:
    pf = style.paragraph_format
    pf.space_before, pf.space_after, pf.line_spacing = Pt(before), Pt(after), line
    pf.keep_with_next, pf.keep_together = keep_next, keep_lines
    if left is not None:
        pf.left_indent = Inches(left)


def add_field(par, code: str, size: float, color: str, font: str) -> None:
    """A Word field (PAGE, NUMPAGES): Word and LibreOffice both compute it on open and print."""
    for kind in ("begin", None, "separate", "text", "end"):
        run = par.add_run()
        run.font.size, run.font.name = Pt(size), font
        run.font.color.rgb = rgb(color)
        if kind == "text":
            run.text = "1"
        elif kind is None:
            it = OxmlElement("w:instrText")
            it.set(qn("xml:space"), "preserve")
            it.text = f" {code} "
            run._r.append(it)
        else:
            fc = OxmlElement("w:fldChar")
            fc.set(qn("w:fldCharType"), kind)
            run._r.append(fc)


def border(par, side: str, color: str, size: int = 8, space: int = 4) -> None:
    ppr = par._p.get_or_add_pPr()
    pb = ppr.find(qn("w:pBdr"))
    if pb is None:
        pb = OxmlElement("w:pBdr")
        insert_ordered(ppr, pb, PPR)
    el = OxmlElement(f"w:{side}")
    for k, v in (("val", "single"), ("sz", str(size)), ("space", str(space)), ("color", color.lstrip("#"))):
        el.set(qn(f"w:{k}"), v)
    pb.append(el)


def define_numbering(doc, accent: str) -> None:
    """One decimal list ("1.") for clauses. abstractNum elements must precede num elements in numbering.xml."""
    root = doc.part.numbering_part.element
    absn = parse_xml(
        f'<w:abstractNum {nsdecls("w")} w:abstractNumId="{CLAUSE_NUM_ID}"><w:multiLevelType w:val="singleLevel"/>'
        f'<w:lvl w:ilvl="0"><w:start w:val="1"/><w:numFmt w:val="decimal"/><w:lvlText w:val="%1."/><w:lvlJc w:val="left"/>'
        f'<w:pPr><w:tabs><w:tab w:val="num" w:pos="432"/></w:tabs><w:ind w:left="432" w:hanging="432"/></w:pPr>'
        f'<w:rPr><w:b/><w:color w:val="{accent.lstrip("#")}"/></w:rPr></w:lvl></w:abstractNum>')
    first_num = root.find(qn("w:num"))
    (first_num.addprevious(absn) if first_num is not None else root.append(absn))
    root.append(parse_xml(f'<w:num {nsdecls("w")} w:numId="{CLAUSE_NUM_ID}"><w:abstractNumId w:val="{CLAUSE_NUM_ID}"/></w:num>'))


def make_styles(doc, brand) -> None:
    text, mono = brand.font("text"), brand.font("mono")
    col = {k: "#" + v for k, v in brand.colors.items()}
    st = doc.styles
    n = st["Normal"]
    style_font(n, text, 10.5, col["text"])
    para_fmt(n, 0, 6, 1.15)
    h2 = st["Heading 2"]
    style_font(h2, text, 13, col["brand"], bold=True)
    para_fmt(h2, 16, 5, 1.1, keep_next=True)
    h1 = st["Heading 1"]
    style_font(h1, text, 20, col["text"], bold=True)
    para_fmt(h1, 0, 4, 1.05, keep_next=True)
    for name, size, color in (("Small", 8.5, col["muted"]), ("Table Text", 9.5, col["text"])):
        s = st.add_style(name, WD_STYLE_TYPE.PARAGRAPH)
        s.base_style = n
        style_font(s, mono if name == "Small" else text, size, color)
        para_fmt(s, 0, 0, 1.1)
    st["Small"].paragraph_format.space_before = Pt(3)
    cl = st.add_style("Clause", WD_STYLE_TYPE.PARAGRAPH)
    cl.base_style = n
    para_fmt(cl, 0, 2, 1.15, keep_next=True, keep_lines=True)
    ppr = cl.element.get_or_add_pPr()
    insert_ordered(ppr, parse_xml(f'<w:numPr {nsdecls("w")}><w:ilvl w:val="0"/><w:numId w:val="{CLAUSE_NUM_ID}"/></w:numPr>'), PPR)
    cs = st.add_style("Clause Source", WD_STYLE_TYPE.PARAGRAPH)
    cs.base_style = st["Small"]
    para_fmt(cs, 0, 9, 1.1, left=0.3)
    st["List Bullet"].base_style = n
    para_fmt(st["List Bullet"], 0, 3, 1.15)
    for name in ("Header", "Footer"):  # the template's centre tab would catch a single \t before our right tab
        ts = st[name].paragraph_format.tab_stops
        ts.clear_all()
        ts.add_tab_stop(Inches(TEXT_W), WD_TAB_ALIGNMENT.RIGHT)


def shade(cell, fill: str) -> None:
    tcpr = cell._tc.get_or_add_tcPr()
    insert_ordered(tcpr, parse_xml(f'<w:shd {nsdecls("w")} w:val="clear" w:color="auto" w:fill="{fill.lstrip("#")}"/>'), TCPR)


def cell_borders(cell, **sides) -> None:
    tcpr = cell._tc.get_or_add_tcPr()
    b = OxmlElement("w:tcBorders")
    for side in ("top", "left", "bottom", "right"):
        spec = sides.get(side)
        el = OxmlElement(f"w:{side}")
        if spec:
            el.set(qn("w:val"), "single")
            el.set(qn("w:sz"), str(spec[0]))
            el.set(qn("w:color"), spec[1].lstrip("#"))
            el.set(qn("w:space"), "0")
        else:
            el.set(qn("w:val"), "nil")
        b.append(el)
    insert_ordered(tcpr, b, TCPR)


def add_table(doc, brand, head: list[str], rows: list[list[str]], widths: list[float], aligns: list[str], total: list[str] | None = None, chip_col: int | None = None) -> None:
    col = {k: "#" + v for k, v in brand.colors.items()}
    t = doc.add_table(rows=1, cols=len(head))
    t.style = doc.styles["Table Grid"]
    t.alignment = WD_TABLE_ALIGNMENT.CENTER
    t.autofit = False
    # LibreOffice ignores cell widths unless the grid columns carry them too.
    for i, w in enumerate(widths):
        t.columns[i].width = Inches(w)
    tblpr = t._tbl.tblPr
    insert_ordered(tblpr, parse_xml(f'<w:tblCellMar {nsdecls("w")}><w:top w:w="55" w:type="dxa"/><w:left w:w="110" w:type="dxa"/><w:bottom w:w="55" w:type="dxa"/><w:right w:w="110" w:type="dxa"/></w:tblCellMar>'), TBLPR)

    def fill(row, values, header=False, is_total=False):
        trpr = row._tr.get_or_add_trPr()
        trpr.append(OxmlElement("w:cantSplit"))
        if header:
            trpr.append(OxmlElement("w:tblHeader"))
        for i, (cell, v) in enumerate(zip(row.cells, values)):
            cell.width = Inches(widths[i])
            p = cell.paragraphs[0]
            p.style = doc.styles["Table Text"]
            p.alignment = WD_ALIGN_PARAGRAPH.RIGHT if aligns[i] == "r" else WD_ALIGN_PARAGRAPH.LEFT
            r = p.add_run(v)
            if header:
                r.bold = True
                r.font.size = Pt(8.5)
                r.font.color.rgb = rgb(col["on_dark"])
                shade(cell, col["dark"])
                cell_borders(cell)
            else:
                r.bold = is_total or (chip_col == i)
                if chip_col == i:
                    r.font.color.rgb = rgb(col["brand"] if v == "Pass" else col["alert"])
                cell_borders(cell, bottom=(12, col["text"]) if is_total else (4, col["border"]), top=(12, col["text"]) if is_total else None)

    fill(t.rows[0], head, header=True)
    for r in rows:
        fill(t.add_row(), r)
    if total:
        fill(t.add_row(), total, is_total=True)
    # keep the table with the paragraph after it (its source line) and its rows together on short tables
    if len(rows) <= 8:
        for row in t.rows[:-1]:
            for c in row.cells:
                for p in c.paragraphs:
                    p.paragraph_format.keep_with_next = True


def header_footer(doc, brand, data: dict) -> None:
    col = {k: "#" + v for k, v in brand.colors.items()}
    text, mono = brand.font("text"), brand.font("mono")
    sec = doc.sections[0]
    sec.different_first_page_header_footer = True
    pr = data.get("proposal") or {}
    lender = data["lender"]
    ref = f"Proposal {pr['reference']}" if pr.get("reference") else ""

    first = sec.first_page_header.paragraphs[0]
    first.paragraph_format.space_after = Pt(2)
    r = first.add_run(lender["name"])
    r.bold, r.font.size, r.font.name = True, Pt(17), text
    r.font.color.rgb = rgb(col["brand"])
    p2 = sec.first_page_header.add_paragraph()
    p2.paragraph_format.space_after = Pt(0)
    r2 = p2.add_run(lender["address"])
    r2.font.size, r2.font.name = Pt(8.5), mono
    r2.font.color.rgb = rgb(col["muted"])
    border(p2, "bottom", col["accent"], 12, 6)

    cont = sec.header.paragraphs[0]
    cont.paragraph_format.tab_stops.add_tab_stop(Inches(TEXT_W), WD_TAB_ALIGNMENT.RIGHT)
    r = cont.add_run(lender["name"])
    r.bold, r.font.size, r.font.name = True, Pt(10), text
    r.font.color.rgb = rgb(col["brand"])
    r = cont.add_run(f"\t{ref}")
    r.font.size, r.font.name = Pt(8.5), mono
    r.font.color.rgb = rgb(col["muted"])
    border(cont, "bottom", col["accent"], 8, 4)

    for ft in (sec.footer, sec.first_page_footer):
        p = ft.paragraphs[0]
        p.paragraph_format.tab_stops.add_tab_stop(Inches(TEXT_W), WD_TAB_ALIGNMENT.RIGHT)
        r = p.add_run(f"{lender['name']}  ·  {ref}".strip(" ·"))
        r.font.size, r.font.name = Pt(8), mono
        r.font.color.rgb = rgb(col["muted"])
        r = p.add_run("\tPage ")
        r.font.size, r.font.name = Pt(8), mono
        r.font.color.rgb = rgb(col["muted"])
        add_field(p, "PAGE", 8, col["muted"], mono)
        r = p.add_run(" of ")
        r.font.size, r.font.name = Pt(8), mono
        r.font.color.rgb = rgb(col["muted"])
        add_field(p, "NUMPAGES", 8, col["muted"], mono)


def build(res, brand_name: str, out: Path, fallback_fonts: bool = False) -> Path:
    doc_ir, brand = res.doc, K.load_brand(brand_name, fallback_fonts)
    data, cur = doc_ir["data"], K.currency(doc_ir)
    doc = Document()
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Inches(8.5), Inches(11)
    sec.left_margin = sec.right_margin = Inches(1)
    sec.top_margin, sec.bottom_margin = Inches(1.15), Inches(0.9)
    sec.header_distance, sec.footer_distance = Inches(0.5), Inches(0.45)
    make_styles(doc, brand)
    define_numbering(doc, "#" + brand.brand)
    header_footer(doc, brand, data)
    cp = doc.core_properties
    cp.title, cp.author, cp.subject = doc_ir["title"], data["lender"]["name"], f"Proposal {(data.get('proposal') or {}).get('reference', '')}".strip()

    col = {k: "#" + v for k, v in brand.colors.items()}
    in_clauses = False
    blocks = [b for b in doc_ir["blocks"] if "letter" in BLOCKS[b["type"]]["renders"]]
    for i, b in enumerate(blocks):
        t = b["type"]
        if t != "clause":
            in_clauses = False
        if t == "cover":
            pr = data.get("proposal") or {}
            contact, borrower = data["borrower"].get("contact") or {}, data["borrower"]
            if pr.get("date"):
                doc.add_paragraph(K.long_date(pr["date"]))
            doc.paragraphs[-1].paragraph_format.space_after = Pt(14)
            for line in (contact.get("name"), contact.get("title"), borrower["name"], borrower.get("address")):
                if line:
                    p = doc.add_paragraph(line)
                    p.paragraph_format.space_after = Pt(0)
            p = doc.add_paragraph()
            p.paragraph_format.space_before = Pt(14)
            p.paragraph_format.space_after = Pt(2)
            p.paragraph_format.keep_with_next = True
            r = p.add_run(f"Re: {b['title']}")
            r.bold = True
            if b.get("text"):
                p2 = doc.add_paragraph(str(b["text"]))
                p2.paragraph_format.left_indent = Inches(0.3)
                p2.paragraph_format.space_after = Pt(12)
                p2.runs[0].font.color.rgb = rgb(col["muted"])
            if contact.get("name"):
                doc.add_paragraph(f"Dear {contact['name']},")
        elif t == "text":
            doc.add_paragraph(str(b["title"]), style="Heading 2")
            doc.add_paragraph(str(b["text"]))
            for x in b.get("items", []):
                doc.add_paragraph(str(x), style="List Bullet")
        elif t == "terms":
            doc.add_paragraph(str(b["title"]), style="Heading 2")
            add_table(doc, brand, ["Term", "Detail"], [[str(r["label"]), str(r["value"])] for r in b["rows"]], [2.1, 4.4], ["l", "l"])
            if b.get("source"):
                doc.add_paragraph(f"Source: {b['source']}", style="Small")
        elif t == "covenants":
            doc.add_paragraph(str(b["title"]), style="Heading 2")
            if b.get("text"):
                doc.add_paragraph(str(b["text"]))
            rows = [[c["name"], K.cov_requirement(c, cur), str(c["frequency"]).capitalize(), K.cov_value(c["metric"], c["actual"], cur), K.pct1(c["headroom"]), "Pass" if c["passes"] else "Fail"] for c in b["rows"]]
            add_table(doc, brand, ["Covenant", "Required", "Tested", "Pro forma", "Headroom", "Result"], rows, [1.9, 1.3, 0.85, 0.9, 0.85, 0.7], ["l", "l", "l", "r", "r", "l"], chip_col=5)
            if b.get("source"):
                doc.add_paragraph(f"Source: {b['source']}", style="Small")
        elif t == "table":
            doc.add_paragraph(str(b["title"]), style="Heading 2")
            rows, total = K.table_with_total(b["items"], b["rows"], cur)
            n = len(b["items"])
            widths = [TEXT_W / n] * n if n != 2 else [4.5, 2.0]
            add_table(doc, brand, b["items"], rows, widths, ["r" if total and total[j] and total[j] != "Total" else "l" for j in range(n)], total)
            if b.get("source"):
                doc.add_paragraph(f"Source: {b['source']}", style="Small")
        elif t == "clause":
            if not in_clauses:
                doc.add_paragraph("Terms and conditions", style="Heading 2")
                in_clauses = True
            p = doc.add_paragraph(style="Clause")
            r = p.add_run(f"{b['title']}. ")
            r.bold = True
            p.add_run(str(b["text"]))
            doc.add_paragraph(f"Policy: {b['source']}", style="Clause Source")
        elif t == "signoff":
            p = doc.add_paragraph(str(b["text"]))
            p.paragraph_format.space_before = Pt(18)
            p.paragraph_format.keep_with_next = True
            for k, r_ in enumerate(b["rows"]):
                sp = doc.add_paragraph()
                sp.paragraph_format.space_before = Pt(34 if k == 0 else 20)
                sp.paragraph_format.keep_with_next = True
                border(sp, "bottom", col["text"], 4, 1)
                sp.paragraph_format.right_indent = Inches(3.8)
                n_ = doc.add_paragraph()
                n_.paragraph_format.keep_with_next = True
                n_.paragraph_format.space_after = Pt(0)
                n_.add_run(str(r_["label"])).bold = True
                tl = doc.add_paragraph(str(r_["value"]))
                tl.paragraph_format.keep_with_next = k < len(b["rows"]) - 1
    out.parent.mkdir(parents=True, exist_ok=True)
    doc.save(out)
    return out
