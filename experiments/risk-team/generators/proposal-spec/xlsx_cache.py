"""Cached results for the workbook's formulas.

openpyxl writes formulas with no results, so Excel computes them on open but a mail preview, Quick Look or a script
that reads the file sees empty cells. LibreOffice recalculates a copy; this copies its results into the original file as
cached values (`<v>`), leaving every formula in place."""

from __future__ import annotations

import datetime as dt
import zipfile
from pathlib import Path

import openpyxl
from lxml import etree
from openpyxl.utils.datetime import to_excel

NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"


def inject(original: Path, recalculated: Path) -> int:
    """Rewrites `original` with cached values taken from `recalculated`. Returns the number of formula cells filled."""
    values = openpyxl.load_workbook(recalculated, data_only=True)
    order = openpyxl.load_workbook(original).sheetnames  # openpyxl writes sheet1.xml, sheet2.xml ... in this order
    filled = 0
    tmp = original.with_suffix(".tmp")
    with zipfile.ZipFile(original) as zin, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename.startswith("xl/worksheets/sheet") and item.filename.endswith(".xml"):
                idx = int(Path(item.filename).stem.removeprefix("sheet")) - 1
                ws = values[order[idx]]
                root = etree.fromstring(data)
                for c in root.iter(f"{{{NS}}}c"):
                    f = c.find(f"{{{NS}}}f")
                    if f is None:
                        continue
                    v = ws[c.get("r")].value
                    old = c.find(f"{{{NS}}}v")
                    if old is not None:
                        c.remove(old)
                    if v is None:
                        continue
                    ve = etree.SubElement(c, f"{{{NS}}}v")
                    if isinstance(v, bool):
                        c.set("t", "b")
                        ve.text = "1" if v else "0"
                    elif isinstance(v, (int, float)):
                        c.attrib.pop("t", None)
                        ve.text = repr(float(v)) if isinstance(v, float) else str(v)
                    elif isinstance(v, (dt.datetime, dt.date)):
                        c.attrib.pop("t", None)
                        ve.text = str(to_excel(v))
                    else:
                        c.set("t", "str")
                        ve.text = str(v)
                    filled += 1
                data = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
            zout.writestr(item, data)
    tmp.replace(original)
    return filled
