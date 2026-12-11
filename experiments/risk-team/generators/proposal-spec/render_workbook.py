"""Workbook renderer: openpyxl, formulas and defined names, not pasted values.

Sheets: Terms (inputs, the payment as =ROUND(-PMT(...),2), checks), Schedule (one formula row per payment), Covenants
(financial inputs, ratio formulas, an IF test per covenant), and one sheet per `table` block with a =SUM total.
Numeric cells whose spec value is one `{{ path | filter }}` reference are written as numbers; the facility inputs are
named (Amount, Rate, TermMonths, FirstPayment) and every other sheet refers to those names."""

from __future__ import annotations

import datetime as dt
import re
from decimal import Decimal
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter as L
from openpyxl.workbook.defined_name import DefinedName

import calc as C
import common as K
from bind import RStr
from blockdefs import BLOCKS

INPUT_PATHS = {
    "facility.amount": ("Amount", "$#,##0"),
    "facility.rate": ("Rate", "0.00%"),
    "facility.term_months": ("TermMonths", "0"),
    "facility.origination_fee": ("OriginationFee", "0.00%"),
    "facility.first_payment_date": ("FirstPayment", "mmmm d, yyyy"),
}
CALC_FORMULA = {
    "calc.payment": ("=ROUND(-PMT(Rate/12,TermMonths,Amount),2)", "Payment", "$#,##0.00"),
    "calc.annual_debt_service": ("=Payment*12", None, "$#,##0.00"),
    "calc.fee": ("=ROUND(Amount*OriginationFee,2)", None, "$#,##0.00"),
    "calc.maturity_date": ("=EDATE(FirstPayment,TermMonths-1)", None, "mmmm d, yyyy"),
}
from workbook_names import RESERVED_NAMES  # noqa: E402


class Sheet:
    """A worksheet with the brand's look and a cursor."""

    def __init__(self, wb: Workbook, title: str, brand):
        self.ws, self.wb, self.brand = wb.create_sheet(title), wb, brand
        self.col = {k: v for k, v in brand.colors.items()}
        self.font = brand.font("text")
        self.r = 1
        self.ws.sheet_view.showGridLines = False

    def f(self, bold=False, size=10, color=None, italic=False) -> Font:
        return Font(name=self.font, size=size, bold=bold, italic=italic, color=color or self.col["text"])

    def put(self, row: int, col: int, v, fmt: str | None = None, bold=False, color=None, size=10, align=None, fill=None, italic=False):
        c = self.ws.cell(row=row, column=col, value=v)
        c.font = self.f(bold, size, color, italic)
        if fmt:
            c.number_format = fmt
        if align:
            c.alignment = Alignment(horizontal=align, vertical="center", wrap_text=False)
        if fill:
            c.fill = PatternFill("solid", fgColor=fill)
        return c

    def title(self, text: str, sub: str = "") -> None:
        self.put(1, 1, text, bold=True, size=16, color=self.col["brand"])
        self.ws.row_dimensions[1].height = 26
        if sub:
            self.put(2, 1, sub, size=9, color=self.col["muted"])
        self.r = 4

    def heading(self, text: str) -> None:
        self.put(self.r, 1, text, bold=True, size=12, color=self.col["brand"])
        self.ws.cell(row=self.r, column=1).border = Border(bottom=Side(style="medium", color=self.col["accent"]))
        self.r += 1

    def header(self, labels: list[str], aligns: list[str] | None = None) -> int:
        for j, lab in enumerate(labels, 1):
            self.put(self.r, j, lab, bold=True, size=9, color=self.col.get("on_dark", "FFFFFF"), fill=self.col["dark"], align=(aligns or ["left"] * len(labels))[j - 1])
        self.ws.row_dimensions[self.r].height = 20
        self.r += 1
        return self.r - 1

    def name(self, name: str, ref: str) -> None:
        self.wb.defined_names[name] = DefinedName(name, attr_text=f"'{self.ws.title}'!{ref}")

    def widths(self, ws_widths: list[float]) -> None:
        for i, w in enumerate(ws_widths, 1):
            self.ws.column_dimensions[L(i)].width = w

    def line(self, row: int, ncols: int, bottom: str | None = None) -> None:
        for j in range(1, ncols + 1):
            self.ws.cell(row=row, column=j).border = Border(bottom=Side(style="thin", color=bottom or self.col["border"]))


def _num(v):
    return float(v) if isinstance(v, (Decimal, int, float)) and not isinstance(v, bool) else v


def build(res, brand_name: str, out: Path, fallback_fonts: bool = False) -> Path:
    doc, brand = res.doc, K.load_brand(brand_name, fallback_fonts)
    data, cur = doc["data"], K.currency(doc)
    col = brand.colors
    blocks = [b for b in doc["blocks"] if "workbook" in BLOCKS[b["type"]]["renders"]]
    wb = Workbook()
    wb.remove(wb.active)
    pr = data.get("proposal") or {}
    sub = f"Prepared for {data['borrower']['name']}  ·  Proposal {pr.get('reference', '')}  ·  {data['lender']['name']}".strip()

    has_schedule = any(b["type"] == "schedule" for b in blocks)
    has_cov = any(b["type"] == "covenants" for b in blocks)
    terms = Sheet(wb, "Terms", brand)
    terms.title(doc["title"], sub)
    terms.widths([34, 26, 4, 46])
    named: dict[str, str] = {}
    input_font = "1F4FBF"  # the convention: blue is a number you may change

    def define(name: str, cell: str) -> None:
        terms.name(name, cell)
        named[name] = cell

    # -- Terms blocks: label and value rows; numbers stay numbers
    for b in [b for b in blocks if b["type"] == "terms"]:
        terms.heading(str(b["title"]))
        terms.header(["Term", "Detail"])
        for row in b["rows"]:
            r, v = terms.r, row["value"]
            terms.put(r, 1, str(row["label"]), color=col["muted"])
            path = getattr(v, "path", None)
            cell = f"$B${r}"
            if isinstance(v, RStr) and path in INPUT_PATHS:
                name, fmt = INPUT_PATHS[path]
                raw = dt.date.fromisoformat(v.raw) if name == "FirstPayment" else _num(v.raw)
                if name == "Amount":
                    fmt = "$#,##0.00" if Decimal(str(v.raw)) % 1 else "$#,##0"
                terms.put(r, 2, raw, fmt=fmt, color=input_font, align="left")
                define(name, cell)
            elif isinstance(v, RStr) and path in CALC_FORMULA:
                formula, name, fmt = CALC_FORMULA[path]
                terms.put(r, 2, formula, fmt=fmt, align="left")
                if name:
                    define(name, cell)
            elif isinstance(v, RStr) and path == "calc.total_interest" and has_schedule:
                terms.put(r, 2, "=TotalInterest", fmt="$#,##0.00", align="left")
            elif isinstance(v, RStr) and path == "calc.total_paid" and has_schedule:
                terms.put(r, 2, "=TotalPaid", fmt="$#,##0.00", align="left")
            elif isinstance(v, RStr) and v.fmt == "money" and v.raw is not None:
                terms.put(r, 2, _num(v.raw), fmt="$#,##0.00" if Decimal(str(v.raw)) % 1 else "$#,##0", align="left")
            elif isinstance(v, RStr) and v.fmt == "percent" and v.raw is not None:
                terms.put(r, 2, _num(v.raw), fmt="0.00%", align="left")
            elif isinstance(v, RStr) and v.fmt == "date" and v.raw is not None:
                terms.put(r, 2, dt.date.fromisoformat(v.raw), fmt="mmmm d, yyyy", align="left")
            elif isinstance(v, RStr) and v.fmt is None and isinstance(v.raw, (int, float)) and not isinstance(v.raw, bool):
                terms.put(r, 2, v.raw, align="left")
            else:
                terms.put(r, 2, str(v))
            if row.get("name") and row["name"] not in named:
                define(row["name"], cell)
            terms.line(r, 2)
            terms.r += 1
        if b.get("source"):
            terms.put(terms.r, 1, f"Source: {b['source']}", size=8, color=col["muted"], italic=True)
            terms.r += 1
        terms.r += 1

    # -- Model inputs the other sheets need and the spec's rows did not already provide
    needs_fee = any(isinstance(r["value"], RStr) and r["value"].path == "calc.fee" for b in blocks if b["type"] == "terms" for r in b["rows"])
    wanted = {"Amount", "Rate", "TermMonths", "FirstPayment"} | ({"OriginationFee"} if needs_fee else set())
    missing = [(p, n, f) for p, (n, f) in INPUT_PATHS.items() if n in wanted and n not in named]
    if missing or "Payment" not in named:
        terms.heading("Model inputs")
        terms.header(["Input", "Value"])
        for path, name, fmt in missing:
            raw = resolve_path(data, path)
            val = dt.date.fromisoformat(raw) if name == "FirstPayment" else _num(raw)
            r = terms.r
            terms.put(r, 1, name, color=col["muted"])
            terms.put(r, 2, val, fmt=fmt, color=input_font, align="left")
            define(name, f"$B${r}")
            terms.line(r, 2)
            terms.r += 1
        if "Payment" not in named:
            r = terms.r
            terms.put(r, 1, "Monthly payment", color=col["muted"])
            terms.put(r, 2, CALC_FORMULA["calc.payment"][0], fmt="$#,##0.00", align="left")
            define("Payment", f"$B${r}")
            terms.line(r, 2)
            terms.r += 1
        terms.r += 1

    # -- Schedule
    sched_total_row = None
    for b in [b for b in blocks if b["type"] == "schedule"]:
        s = Sheet(wb, "Schedule", brand)
        s.title(str(b["title"]), "Payment, interest and balance for every month. Inputs are on the Terms sheet.")
        s.widths([6, 18, 18, 16, 16, 16, 18])
        hdr = s.header(["#", "Payment date", "Opening balance", "Payment", "Interest", "Principal", "Closing balance"], ["center", "left", "right", "right", "right", "right", "right"])
        n = len(b["rows"])
        first = s.r
        for k in range(1, n + 1):
            r = s.r
            fill = col["page"] if k % 2 == 0 else None
            s.put(r, 1, k, align="center", fill=fill)
            s.put(r, 2, f"=EDATE(FirstPayment,A{r}-1)", fmt="mmm d, yyyy", align="left", fill=fill)
            s.put(r, 3, "=Amount" if k == 1 else f"=G{r - 1}", fmt="$#,##0.00", fill=fill)
            s.put(r, 5, f"=ROUND(C{r}*Rate/12,2)", fmt="$#,##0.00", fill=fill)
            s.put(r, 4, f"=IF(A{r}=TermMonths,C{r}+E{r},Payment)", fmt="$#,##0.00", fill=fill)
            s.put(r, 6, f"=D{r}-E{r}", fmt="$#,##0.00", fill=fill)
            s.put(r, 7, f"=ROUND(C{r}-F{r},2)", fmt="$#,##0.00", fill=fill)
            s.r += 1
        last = s.r - 1
        r = s.r
        s.put(r, 1, "Total", bold=True)
        for j, colL in ((4, "D"), (5, "E"), (6, "F")):
            c = s.put(r, j, f"=SUM({colL}{first}:{colL}{last})", fmt="$#,##0.00", bold=True)
            c.border = Border(top=Side(style="medium", color=col["text"]))
        s.ws.cell(row=r, column=1).border = Border(top=Side(style="medium", color=col["text"]))
        for j in (2, 3, 7):
            s.ws.cell(row=r, column=j).border = Border(top=Side(style="medium", color=col["text"]))
        s.name("TotalPaid", f"$D${r}")
        s.name("TotalInterest", f"$E${r}")
        s.name("FinalPayment", f"$D${last}")
        s.r += 2
        s.put(s.r, 1, "Closing balance after the last payment", color=col["muted"])
        s.put(s.r, 7, f'=IF(ABS(G{last})<0.005,"OK","CHECK")', bold=True, align="right")
        s.name("ScheduleCheck", f"$G${s.r}")
        s.ws.freeze_panes = f"A{first}"
        s.ws.print_title_rows = f"{hdr}:{hdr}"
        s.ws.page_setup.fitToWidth, s.ws.page_setup.fitToHeight = 1, 0
        s.ws.sheet_properties.pageSetUpPr.fitToPage = True
        sched_total_row = r

    # -- Covenants
    for b in [b for b in blocks if b["type"] == "covenants"]:
        s = Sheet(wb, "Covenants", brand)
        s.title(str(b["title"]), (str(b["text"]) if b.get("text") else "Tests run on the financial inputs below and the loan on the Terms sheet."))
        s.widths([34, 42, 16, 16, 14, 16])
        fin = data["financials"]
        s.heading(f"Financial inputs ({fin.get('year', '')})")
        s.header(["Input", "Meaning", "Value"], ["left", "left", "right"])
        for nm, key, meaning in (("EBITDA", "ebitda", "Earnings before interest, tax, depreciation, amortization"), ("ExistingDebtService", "existing_debt_service", "Annual payments on existing debt"),
                                 ("TotalDebt", "total_debt", "Existing debt before this loan"), ("NetWorth", "net_worth", "Owners' equity"), ("Cash", "cash", "Unrestricted cash on hand")):  # fmt: skip
            r = s.r
            s.put(r, 1, nm, color=col["muted"]).alignment = Alignment(vertical="center")
            s.put(r, 2, meaning, size=9, color=col["muted"]).alignment = Alignment(wrap_text=True, vertical="center")
            s.ws.row_dimensions[r].height = 28 if len(meaning) > 44 else 15
            s.put(r, 3, _num(fin[key]), fmt="$#,##0", color=input_font, align="right")
            s.name(nm, f"$C${r}")
            s.line(r, 3)
            s.r += 1
        s.r += 1
        s.heading("Tests")
        s.header(["Covenant", "How it is measured", "Required", "Pro forma", "Headroom", "Result"], ["left", "left", "right", "right", "right", "center"])
        first = s.r
        formulas = {"dscr": ("=EBITDA/(ExistingDebtService+Payment*12)", "DSCR", '0.00"x"'), "leverage": ("=(TotalDebt+Amount)/NetWorth", "Leverage", '0.00"x"'), "liquidity": ("=Cash", "Liquidity", "$#,##0")}
        for c in b["rows"]:
            r = s.r
            fml, nm, fmt = formulas[c["metric"]]
            s.put(r, 1, c["name"], bold=True).alignment = Alignment(vertical="center")
            # Wrapped in a narrow column: a column wide enough for the longest sentence shrinks the whole sheet when it is printed.
            s.put(r, 2, C.COVENANT_METRICS[c["metric"]], size=9, color=col["muted"]).alignment = Alignment(wrap_text=True, vertical="center")
            s.ws.row_dimensions[r].height = 28
            s.put(r, 3, _num(c["threshold"]), fmt=fmt, color=input_font, align="right")
            s.put(r, 4, fml, fmt=fmt, align="right")
            s.name(nm, f"$D${r}")
            up = c["op"] in (">=", ">")
            s.put(r, 5, f"=(D{r}-C{r})/C{r}" if up else f"=(C{r}-D{r})/C{r}", fmt="0.0%", align="right")
            s.put(r, 6, f'=IF(D{r}{c["op"]}C{r},"Pass","Fail")', bold=True, align="center")
            s.line(r, 6)
            s.r += 1
        last = s.r - 1
        s.r += 1
        s.put(s.r, 1, "Overall", bold=True)
        s.put(s.r, 6, f'=IF(COUNTIF(F{first}:F{last},"Fail")=0,"All covenants pass","Covenant breach")', bold=True, align="center")
        s.name("CovenantStatus", f"$F${s.r}")
        s.ws.page_setup.fitToWidth, s.ws.page_setup.fitToHeight = 1, 0
        s.ws.sheet_properties.pageSetUpPr.fitToPage = True
        s.ws.page_setup.orientation = "landscape"

    # -- Checks at the foot of the Terms sheet: what a reviewer reads first
    terms.heading("Checks")
    if has_schedule:
        terms.put(terms.r, 1, "Schedule clears the balance", color=col["muted"])
        terms.put(terms.r, 2, "=ScheduleCheck", bold=True, align="left")
        terms.r += 1
        terms.put(terms.r, 1, "Total interest over the term", color=col["muted"])
        terms.put(terms.r, 2, "=TotalInterest", fmt="$#,##0.00", align="left")
        terms.r += 1
    if has_cov:
        terms.put(terms.r, 1, "Covenants", color=col["muted"])
        terms.put(terms.r, 2, "=CovenantStatus", bold=True, align="left")
        terms.r += 1
    terms.ws.page_setup.fitToWidth, terms.ws.page_setup.fitToHeight = 1, 0
    terms.ws.sheet_properties.pageSetUpPr.fitToPage = True

    # -- Tables
    for b in [b for b in blocks if b["type"] == "table"]:
        title = re.sub(r"[\[\]:*?/\\]", " ", str(b["title"]))[:31]
        s = Sheet(wb, title, brand)
        s.title(str(b["title"]))
        n = len(b["items"])
        s.widths([40] + [18] * (n - 1))
        rows, total = K.table_with_total(b["items"], b["rows"], cur)
        s.header(list(b["items"]), ["right" if total and total[j] and total[j] != "Total" else "left" for j in range(n)])
        first = s.r
        for raw_row in b["rows"]:
            r = s.r
            for j, v in enumerate(raw_row, 1):
                if isinstance(v, RStr) and v.fmt == "money" and v.raw is not None:
                    s.put(r, j, _num(v.raw), fmt="$#,##0.00" if Decimal(str(v.raw)) % 1 else "$#,##0", align="right")
                else:
                    s.put(r, j, str(v))
            s.line(r, n)
            s.r += 1
        last = s.r - 1
        if total:
            r = s.r
            for j, t in enumerate(total, 1):
                if t == "Total":
                    s.put(r, j, "Total", bold=True)
                elif t:
                    s.put(r, j, f"=SUM({L(j)}{first}:{L(j)}{last})", fmt="$#,##0.00" if "." in t else "$#,##0", bold=True, align="right")
                s.ws.cell(row=r, column=j).border = Border(top=Side(style="medium", color=col["text"]))
            s.r += 1
        if b.get("source"):
            s.put(s.r + 1, 1, f"Source: {b['source']}", size=8, color=col["muted"], italic=True)

    wb.properties.title, wb.properties.creator = doc["title"], data["lender"]["name"]
    wb.calculation.fullCalcOnLoad = True  # Excel computes every formula on open; the file carries no cached results
    out.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out)
    return out


def resolve_path(data: dict, path: str):
    cur = data
    for k in path.split("."):
        cur = cur[k]
    return cur
