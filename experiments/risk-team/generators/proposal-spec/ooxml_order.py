"""Child order of the Word property containers this renderer writes by hand (ECMA-376 sequences). Word refuses or repairs
a file whose property elements are out of order; LibreOffice does not care, so a LibreOffice render cannot show the
mistake. `insert_ordered` puts an element in its place; `prove.py` checks the finished file against the same lists."""

PPR = ["pStyle", "keepNext", "keepLines", "pageBreakBefore", "framePr", "widowControl", "numPr", "suppressLineNumbers", "pBdr", "shd", "tabs", "suppressAutoHyphens", "kinsoku", "wordWrap",
       "overflowPunct", "topLinePunct", "autoSpaceDE", "autoSpaceDN", "bidi", "adjustRightInd", "snapToGrid", "spacing", "ind", "contextualSpacing", "mirrorIndents", "suppressOverlap",
       "jc", "textDirection", "textAlignment", "textboxTightWrap", "outlineLvl", "divId", "cnfStyle", "rPr", "sectPr", "pPrChange"]  # fmt: skip
TCPR = ["cnfStyle", "tcW", "gridSpan", "hMerge", "vMerge", "tcBorders", "shd", "noWrap", "tcMar", "textDirection", "tcFitText", "vAlign", "hideMark"]
TBLPR = ["tblStyle", "tblpPr", "tblOverlap", "bidiVisual", "tblStyleRowBandSize", "tblStyleColBandSize", "tblW", "jc", "tblCellSpacing", "tblInd", "tblBorders", "shd", "tblLayout", "tblCellMar", "tblLook"]

RPR = ["rStyle", "rFonts", "b", "bCs", "i", "iCs", "caps", "smallCaps", "strike", "dstrike", "outline", "shadow", "emboss", "imprint", "noProof", "snapToGrid", "vanish", "webHidden",
       "color", "spacing", "w", "kern", "position", "sz", "szCs", "highlight", "u", "effect", "bdr", "shd", "fitText", "vertAlign", "rtl", "cs", "em", "lang", "eastAsianLayout", "specVanish", "oMath"]  # fmt: skip
LVL = ["start", "numFmt", "lvlRestart", "pStyle", "isLgl", "suff", "lvlText", "lvlPicBulletId", "legacy", "lvlJc", "pPr", "rPr"]
ABSTRACT_NUM = ["nsid", "multiLevelType", "tmpl", "name", "styleLink", "numStyleLink", "lvl"]

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def insert_ordered(parent, child, seq: list[str]) -> None:
    """Insert `child` before the first existing child that must come after it in `seq`; append when there is none."""
    mine = seq.index(child.tag.removeprefix(W))
    for existing in parent:
        name = existing.tag.removeprefix(W)
        if name in seq and seq.index(name) > mine:
            existing.addprevious(child)
            return
    parent.append(child)
