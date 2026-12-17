"""Brand-driven slide blocks for native, editable .pptx files (python-pptx).

Authoring units follow the reference deck's CSS: a 1920x1080 px canvas, 144 px per inch (13.333 x 7.5 in slide) and
font px / 2 = pt. Every coordinate in this file is in those px; `emu()` and `pt()` are the only converters, so a block
reads like the stylesheet it was copied from.

Blocks take a drawing context `c` (slide + brand + text metrics) and a dict of content. They read colours and fonts
from the brand only (`c.brand.accent`, `c.brand.font("mono")`); a hex literal inside a block fails
`prove.py` (see `check_no_hex_in_blocks`).
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass
from pathlib import Path

from lxml import etree
from PIL import Image, ImageFont
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.dml import MSO_LINE
from pptx.enum.shapes import MSO_CONNECTOR, MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE, PP_ALIGN
from pptx.opc.constants import RELATIONSHIP_TYPE as RT
from pptx.oxml.ns import qn
from pptx.util import Emu, Pt

W, H, MARGIN, CONTENT_W = 1920, 1080, 128, 1664
EMU_PER_PX = 6350  # 914400 EMU per inch / 144 px per inch
HEAD_BOTTOM = 295  # light pages: 72 top padding + the 223 px fixed-height head
FOOT_TOP = 992  # footer row: 24 px mono text ending 56 px above the bottom edge
CONTENT_BOTTOM = 972  # nothing but the footer may sit below this
WRAP_SAFETY = 0.975  # wrap at 97.5% of the box so a renderer that kerns slightly wider does not add a line
NO_STYLE_TABLE = "{2D5ABB26-0587-4C30-8999-92F81FD0307C}"  # "No Style, No Grid": every fill and border is explicit


def emu(px: float) -> Emu:
    return Emu(round(px * EMU_PER_PX))


def pt(px: float) -> float:
    return px / 2


class BuildError(Exception):
    """A content or layout problem that names the slide and field."""


# --------------------------------------------------------------------------------------------------- brand
def _rgb(h: str) -> tuple[float, float, float]:
    h = h.lstrip("#")
    return tuple(int(h[i : i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]


def _hex(t) -> str:
    return "%02X%02X%02X" % tuple(max(0, min(255, round(v))) for v in t)


def mix(a: str, b: str, t: float) -> str:
    """Colour t of the way from a to b."""
    ra, rb = _rgb(a), _rgb(b)
    return _hex([x + (y - x) * t for x, y in zip(ra, rb)])


REQUIRED_COLORS = ("dark", "panel", "accent", "brand", "page", "card", "border", "text", "muted")
# Optional tokens, derived from the nine required ones when a brand file leaves them out. Order matters.
DERIVED = (
    ("on_dark", lambda c: mix(c["dark"], "FFFFFF", 0.92)),  # text on dark pages
    ("on_dark_muted", lambda c: mix(c["on_dark"], c["dark"], 0.15)),
    ("on_dark_dim", lambda c: mix(c["on_dark"], c["dark"], 0.35)),  # footers and labels on dark pages
    ("dark_border", lambda c: mix(c["panel"], c["accent"], 0.22)),
    ("accent_deep", lambda c: mix(c["accent"], c["dark"], 0.35)),  # the quieter second accent
    ("tint", lambda c: mix(c["card"], c["brand"], 0.12)),  # pale brand wash: icon circles, chips
    ("frame", lambda c: mix(c["dark"], c["panel"], 0.5)),  # picture frame on dark pages
    ("on_brand", lambda c: "FFFFFF"),  # text on a brand-coloured fill
    ("on_accent", lambda c: c["dark"]),  # text on an accent-coloured fill
    ("alert", lambda c: "B3261E"),  # status text in tables: failed
    ("warn", lambda c: "8A5A00"),  # status text in tables: watch
)


class Brand:
    """One brand file: nine colour tokens (more are derived), two fonts, radius, footer, optional logo."""

    def __init__(self, data: dict, base: Path | None = None, fallback_fonts: bool = False):
        self.data = data
        self.name = data.get("name", "brand")
        self.base = base or Path(".")
        raw = {k: str(v).lstrip("#").upper() for k, v in data.get("colors", {}).items()}
        missing = [k for k in REQUIRED_COLORS if k not in raw]
        if missing:
            raise BuildError(f"brand {self.name}: missing colours {missing}")
        for key, fn in DERIVED:
            raw.setdefault(key, fn(raw))
        self.colors = raw
        fonts = data.get("fonts", {})
        for k in ("text", "mono"):
            if k not in fonts:
                raise BuildError(f"brand {self.name}: missing fonts.{k}")
        self.fonts = fonts
        self.fallback_fonts = fallback_fonts
        self.radius = float(data.get("radius", 17))
        foot = data.get("footer", {})
        self.footer_text = foot.get("text", "")
        self.show_page_number = bool(foot.get("page_number", True))
        self.logo_path = data.get("logo")
        self.logo_dark_path = data.get("logo_on_dark", self.logo_path)

    def __getattr__(self, k: str) -> str:
        colors = self.__dict__.get("colors", {})
        if k in colors:
            return colors[k]
        raise AttributeError(k)

    def font(self, key: str) -> str:
        """Font name written into the file: the brand font, or its named fallback when built with fallback fonts."""
        if self.fallback_fonts:
            return self.fonts.get(f"{key}_fallback") or ("Arial" if key == "text" else "Courier New")
        return self.fonts[key]

    def blend(self, fg: str, bg: str, alpha: float) -> str:
        """Solid colour for fg at `alpha` over bg. The reference uses CSS opacity; solid fills render the same everywhere."""
        return mix(bg, fg, alpha)

    def logo(self, on_dark: bool) -> Path | None:
        p = self.logo_dark_path if on_dark else self.logo_path
        if not p:
            return None
        p = Path(p)
        return p if p.is_absolute() else self.base / p


# ------------------------------------------------------------------------------------------------- metrics
class Metrics:
    """Text widths from the real font files (PIL), so boxes are sized from content the way the reference's CSS does.
    Without the files it falls back to an average-width estimate and says so (`exact` is False)."""

    BASE = 200

    def __init__(self, brand: Brand, fonts_dir: Path | None):
        self.faces: dict[tuple[str, bool], ImageFont.FreeTypeFont] = {}
        if fonts_dir:
            for key in ("text", "mono"):
                for bold in (False, True):
                    fam = brand.fonts[key].replace(" ", "")
                    f = Path(fonts_dir) / f"{fam}-{'Bold' if bold else 'Regular'}.ttf"
                    if f.is_file():
                        self.faces[(key, bold)] = ImageFont.truetype(str(f), self.BASE)
        self.exact = len(self.faces) == 4
        self.warnings: list[str] = []  # fit checks that could not be proved without the font files

    def width(self, s: str, key: str, bold: bool, size: float, spc: float = 0.0) -> float:
        face = self.faces.get((key, bold))
        if face:
            return face.getlength(s) * size / self.BASE + spc * len(s)
        per = 0.60 if key == "mono" else (0.50 if bold else 0.48)  # measured on the sample text: 0.44-0.47 regular, 0.45-0.48 bold
        return len(s) * size * per + spc * len(s)

    def ascent_descent(self, key: str, bold: bool) -> tuple[float, float]:
        face = self.faces.get((key, bold))
        if face:
            a, d = face.getmetrics()
            return a / self.BASE, d / self.BASE
        return (0.95, 0.25) if key == "text" else (1.025, 0.275)

    def count_lines(self, runs: list[tuple[str, bool]], key: str, size: float, width: float, spc: float = 0.0) -> int:
        limit = width * WRAP_SAFETY
        lines, cur, first = 1, 0.0, True
        space = self.width(" ", key, False, size, spc)
        for text, bold in runs:
            for word in text.split():
                w = self.width(word, key, bold, size, spc)
                if first:
                    cur = w
                elif cur + space + w > limit:
                    lines += 1
                    cur = w
                else:
                    cur += space + w
                first = False
                while cur > limit:  # one word longer than the box breaks across lines
                    lines += 1
                    cur -= limit
        return lines


# --------------------------------------------------------------------------------------------- text engine
def norm_paras(paras) -> list[dict]:
    """str | list[str | list[run] | dict] -> list of {"runs": [(text, style)], "bullet": bool}. A run is str or (str, style)."""
    if isinstance(paras, (str, dict)):
        paras = [paras]
    out: list[dict] = []
    for p in paras:
        if isinstance(p, dict):
            runs = p.get("runs") or [(p.get("text", ""), {})]
            out.append({**p, "runs": [(r, {}) if isinstance(r, str) else (r[0], r[1]) for r in runs]})
        elif isinstance(p, str):
            for line in p.split("\n"):
                out.append({"runs": [(line, {})]})
        else:
            out.append({"runs": [(r, {}) if isinstance(r, str) else (r[0], r[1]) for r in p]})
    return out


def _sub(parent, tag: str, **attrs):
    el = etree.SubElement(parent, qn(tag))
    for k, v in attrs.items():
        el.set(k, str(v))
    return el


def _rpr(parent, tag: str, size: float, color: str, font: str, bold: bool, italic: bool, spc: float, pitch: int = 34):
    rpr = _sub(parent, tag, lang="en-US", sz=round(pt(size) * 100), b=int(bold), i=int(italic), dirty=0)
    if spc:
        rpr.set("spc", str(round(pt(spc) * 100)))
    fill = _sub(rpr, "a:solidFill")
    _sub(fill, "a:srgbClr", val=color)
    # pitchFamily tells a machine without the brand font which kind to substitute: 49 fixed-pitch modern, 34 variable-pitch swiss
    _sub(rpr, "a:latin", typeface=font, pitchFamily=pitch, charset=0)
    return rpr


ALIGN = {"l": PP_ALIGN.LEFT, "c": PP_ALIGN.CENTER, "r": PP_ALIGN.RIGHT}
ANCHOR = {"t": MSO_ANCHOR.TOP, "ctr": MSO_ANCHOR.MIDDLE, "b": MSO_ANCHOR.BOTTOM}


def write_paras(tf, paras: list[dict], *, size, color, font, bold, italic, lh, align, spc, gap, anchor, bullet_color,
                slide_no=None, pitch: int = 34) -> None:
    """Fill a text frame: exact line spacing in pt, explicit font and colour on every run, no inherited styling."""
    tf.word_wrap = True
    tf.auto_size = MSO_AUTO_SIZE.NONE
    tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = 0
    tf.vertical_anchor = ANCHOR[anchor]
    for i, para in enumerate(paras):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.alignment = ALIGN[align]
        p.line_spacing = Pt(pt(size * lh))
        if i and gap:
            p.space_before = Pt(pt(gap))
        pp = p._p.get_or_add_pPr()
        if para.get("bullet"):
            ind = size * 0.95
            pp.set("marL", str(int(emu(ind))))
            pp.set("indent", str(-int(emu(ind))))
            _sub(_sub(pp, "a:buClr"), "a:srgbClr", val=bullet_color)
            _sub(pp, "a:buChar", char="•")
        else:
            _sub(pp, "a:buNone")
        if para.get("field") == "slidenum":
            fld = _sub(p._p, "a:fld", id="{B6F15528-21DE-4FAA-801E-634DDDAF4B2B}", type="slidenum")
            _rpr(fld, "a:rPr", size, color, font, bold, italic, spc, pitch)
            _sub(fld, "a:t").text = str(slide_no or 1)
            continue
        for text, st in para["runs"]:
            r = _sub(p._p, "a:r")
            _rpr(r, "a:rPr", size, st.get("color", color), font, st.get("bold", bold), st.get("italic", italic), spc, pitch)
            _sub(r, "a:t").text = text


# ---------------------------------------------------------------------------------------------------- ctx
class Ctx:
    """One slide being drawn."""

    def __init__(self, prs, slide, brand: Brand, metrics: Metrics, n: int, total: int, block: str):
        self.prs, self.slide, self.brand, self.m, self.n, self.total, self.block = prs, slide, brand, metrics, n, total, block
        self.dark = False
        self.icon_dir: Path | None = None
        self.warnings: list[str] = []

    # -- errors
    def fail(self, field: str, msg: str, soft: bool = False):
        """Raise a problem naming slide and field. A `soft` problem is a fit check: with estimated text widths (no font
        files) it is only recorded in `warnings`, because the estimate cannot prove the text does not fit."""
        text = f"slide {self.n} ({self.block}) {field}: {msg}"
        if soft and not self.m.exact:
            self.warnings.append(text)
            return
        raise BuildError(text)

    def need(self, d: dict, *keys: str):
        for k in keys:
            v = d.get(k)
            if v in (None, "", []):
                self.fail(k, "missing")

    # -- page
    def page(self, dark: bool) -> None:
        self.dark = dark
        fill = self.slide.background.fill
        fill.solid()
        fill.fore_color.rgb = RGBColor.from_string(self.brand.dark if dark else self.brand.page)

    # -- measuring
    def measure(self, paras, w: float, size: float, *, font="text", bold=False, lh=None, spc=0.0, gap=0.0, bullet=False):
        """(height, total lines) a block of paragraphs needs at width w."""
        lh = lh or (1.3 if font == "mono" else 1.2)
        total, h = 0, 0.0
        for i, p in enumerate(norm_paras(paras)):
            bl = p.get("bullet", bullet)
            runs = [(t, st.get("bold", bold)) for t, st in p["runs"]]
            n = self.m.count_lines(runs, font, size, w - (size * 0.95 if bl else 0), spc)
            total += n
            h += n * size * lh + (gap if i else 0)
        return h, total

    def dy(self, font: str, size: float, lh: float, bold: bool) -> float:
        """Shift that puts the first baseline where CSS would. CSS centres the font's ascent+descent in the line box;
        PowerPoint/LibreOffice exact spacing keeps the descent and trims or adds above."""
        a, d = self.m.ascent_descent(font, bold)
        line = size * lh
        css = (line - (a + d) * size) / 2 + a * size
        exact = line - d * size
        return css - exact

    # -- shapes
    def _clean(self, shp, name: str):
        st = shp._element.find(qn("p:style"))
        if st is not None:
            shp._element.remove(st)  # theme line/fill/shadow/white-text references: never inherit them
        shp.name = name

    def box(self, x, y, w, h, *, fill=None, line=None, lw=1.0, radius=0.0, kind="rect", dash=False, name="shape"):
        """Rectangle, rounded rectangle, ellipse, arrow or top-rounded head. Border sits inside the box like CSS."""
        inset = lw / 2 if line else 0
        x, y, w, h = x + inset, y + inset, w - 2 * inset, h - 2 * inset
        shape_type = {
            "rect": MSO_SHAPE.ROUNDED_RECTANGLE if radius else MSO_SHAPE.RECTANGLE,
            "ellipse": MSO_SHAPE.OVAL,
            "arrow": MSO_SHAPE.RIGHT_ARROW,
            "top": MSO_SHAPE.ROUND_2_SAME_RECTANGLE,
        }[kind]
        s = self.slide.shapes.add_shape(shape_type, emu(x), emu(y), emu(w), emu(h))
        self._clean(s, name)
        if kind in ("rect", "top") and radius:
            s.adjustments[0] = min(0.5, radius / min(w, h))
            if kind == "top":
                s.adjustments[1] = 0.0
        if fill:
            s.fill.solid()
            s.fill.fore_color.rgb = RGBColor.from_string(fill)
        else:
            s.fill.background()
        if line:
            s.line.color.rgb = RGBColor.from_string(line)
            s.line.width = emu(lw)
            if dash:
                s.line.dash_style = MSO_LINE.DASH
        else:
            s.line.fill.background()
        s.shadow.inherit = False
        return s

    def hline(self, x1, y1, x2, y2, color, lw=1.0, name="rule"):
        ln = self.slide.shapes.add_connector(MSO_CONNECTOR.STRAIGHT, emu(x1), emu(y1), emu(x2), emu(y2))
        self._clean(ln, name)
        ln.line.color.rgb = RGBColor.from_string(color)
        ln.line.width = emu(lw)
        return ln

    def text(self, x, y, w, paras, *, size, color, font="text", bold=False, italic=False, lh=None, align="l",
             anchor="t", h=None, spc=0.0, name="text", shape=None, gap=0.0, max_lines=None, bullet=False,
             field=None, nudge=True):
        """Place text. Returns (shape, needed_height). The box is `h` high (default: exactly what the text needs);
        text that needs more than `h`, or more lines than `max_lines`, fails the build instead of overflowing."""
        lh = lh or (1.3 if font == "mono" else 1.2)
        paras = norm_paras(paras) if field is None else [{"runs": [("", {})], "field": field}]
        if bullet:
            for p in paras:
                p.setdefault("bullet", True)
        need, lines = self.measure(paras, w, size, font=font, bold=bold, lh=lh, spc=spc, gap=gap) if field is None else (size * lh, 1)
        if max_lines and lines > max_lines:
            self.fail(name, f"wraps to {lines} lines (max {max_lines}) at {size}px in {w:.0f}px: {paras[0]['runs'][0][0][:60]!r}", soft=True)
        if h is not None and need > h + 1:
            self.fail(name, f"needs {need:.0f}px, box is {h:.0f}px: {paras[0]['runs'][0][0][:60]!r}", soft=True)
        box_h = h if h is not None else need
        yy = y + (self.dy(font, size, lh, bold) if nudge else 0)
        if shape is None:
            shape = self.slide.shapes.add_textbox(emu(x), emu(yy), emu(w), emu(box_h))
        else:
            shape.left, shape.top, shape.width, shape.height = emu(x), emu(yy), emu(w), emu(box_h)
        shape.name = name
        write_paras(shape.text_frame, paras, size=size, color=color, font=self.brand.font(font), bold=bold, italic=italic,
                    lh=lh, align=align, spc=spc, gap=gap, anchor=anchor, bullet_color=self.brand.accent if self.dark else self.brand.brand,
                    slide_no=self.n, pitch=49 if font == "mono" else 34)
        return shape, need

    def kicker(self, text: str, y: float, *, size=24, spc=4.0, bold=None, color=None, x=MARGIN, w=CONTENT_W):
        bold = (not self.dark) if bold is None else bold
        color = color or (self.brand.accent if self.dark else self.brand.brand)
        return self.text(x, y, w, text.upper(), size=size, color=color, font="mono", bold=bold, spc=spc, max_lines=1, name="kicker")

    def title(self, x, y, w, text, *, size, color, bold=True, lh=1.12, max_lines=2, h=None, align="l", spc=0.0):
        return self.text(x, y, w, text, size=size, color=color, bold=bold, lh=lh, max_lines=max_lines, h=h, align=align,
                         spc=spc, shape=self.slide.shapes.title, name="title")

    def head(self, kicker: str, title: str) -> float:
        """Light pages: kicker over title inside a fixed-height head so titles do not move between slides."""
        self.kicker(kicker, 72)
        self.title(MARGIN, 72 + 31 + 20, CONTENT_W, title, size=52, color=self.brand.text)
        return HEAD_BOTTOM

    def icon(self, name: str | None, x, y, size, color: str, fallback: str = "?"):
        """Lucide icon recoloured to `color` from its stored alpha mask; a one-letter badge when the icon is absent."""
        mask = (self.icon_dir / f"{name}.png") if (name and self.icon_dir) else None
        if mask and mask.is_file():
            px = max(64, round(size * 2))
            alpha = Image.open(mask).convert("RGBA").split()[-1].resize((px, px), Image.LANCZOS)
            img = Image.new("RGBA", (px, px), "#" + color)
            img.putalpha(alpha)
            buf = io.BytesIO()
            img.save(buf, "PNG")
            buf.seek(0)
            pic = self.slide.shapes.add_picture(buf, emu(x), emu(y), emu(size), emu(size))
            pic.name = f"icon {name}"
            pic._element.nvPicPr.cNvPr.set("descr", name or "")
            return pic
        self.text(x, y, size, fallback[:1].upper(), size=size * 0.7, color=color, font="mono", bold=True, align="c",
                  anchor="ctr", h=size, name="icon letter")

    def icon_circle(self, name, cx, cy, d, label: str, *, fill=None, color=None):
        fill = fill or self.brand.tint
        color = color or self.brand.brand
        self.box(cx, cy, d, d, fill=fill, kind="ellipse", name="icon circle")
        self.icon(name, cx + d * 0.27, cy + d * 0.27, d * 0.46, color, fallback=label)

    def footer(self, note: str | None) -> None:
        b = self.brand
        note = b.footer_text if note is None else note
        col = b.on_dark_dim if self.dark else b.muted
        logo = b.logo(self.dark)
        right = MARGIN + CONTENT_W
        pn_w = 100
        if b.show_page_number:
            self.text(right - pn_w, FOOT_TOP, pn_w, "", size=24, color=col, font="mono", align="r", anchor="b", h=32,
                      name="pagenum", field="slidenum", nudge=False)
        lw_ = 0.0
        if logo and logo.is_file():
            im = Image.open(logo)
            lh_ = 34.0
            lw_ = lh_ * im.width / im.height
            lx = right - (pn_w + 28 if b.show_page_number else 0) - lw_
            pic = self.slide.shapes.add_picture(str(logo), emu(lx), emu(FOOT_TOP + 32 - lh_), emu(lw_), emu(lh_))
            pic.name = "logo"
            pic._element.nvPicPr.cNvPr.set("descr", f"{b.name} logo")
            lw_ += 28
        if note:
            self.text(MARGIN, FOOT_TOP, CONTENT_W - pn_w - lw_ - 40, note, size=24, color=col, font="mono", anchor="b", h=32,
                      max_lines=1, name="footnote", nudge=False)


# ------------------------------------------------------------------------------------------------- blocks
def _chunks(seq, n):
    return [seq[i : i + n] for i in range(0, len(seq), n)]


def cover(c: Ctx, d: dict) -> None:
    """Dark opening page: kicker, big title, subtitle, and a stack of labelled blocks and bands on the right."""
    b = c.brand
    c.need(d, "kicker", "title", "subtitle")
    c.page(True)
    logo = b.logo(True)
    if logo and logo.is_file():
        im = Image.open(logo)
        lh_ = 64.0
        pic = c.slide.shapes.add_picture(str(logo), emu(MARGIN), emu(96), emu(lh_ * im.width / im.height), emu(lh_))
        pic.name = "logo"
        pic._element.nvPicPr.cNvPr.set("descr", f"{b.name} logo")
    c.kicker(d["kicker"], 252, size=26, spc=6, bold=True)
    _, th = c.title(MARGIN, 252 + 34 + 38, 1066, d["title"], size=100, color=b.on_dark, lh=0.95, max_lines=3)
    c.text(MARGIN, 252 + 34 + 38 + th + 69, 1008, d["subtitle"], size=36, color=b.on_dark_muted, lh=1.25, max_lines=4, name="subtitle")
    m = d.get("motif")
    if m:
        x0, y0 = 1260, 274
        tag = m.get("tag", "")
        c.box(x0, y0, 122, 110, fill=b.accent, radius=10, name="block 1")
        c.text(x0, y0, 122, tag, size=24, color=b.on_accent, font="mono", bold=True, align="c", anchor="ctr", h=110, max_lines=1, name="block tag")
        c.box(x0 + 146, y0, 122, 110, fill=b.blend(b.accent_deep, b.dark, 0.75), radius=10, name="block 2")
        c.box(x0 + 292, y0, 122, 110, fill=b.blend(b.accent_deep, b.dark, 0.5), radius=10, name="block 3")
        c.box(x0 + 438, y0, 122, 110, line=b.accent, lw=3, radius=10, dash=True, name="block slot")
        bands = m.get("bands", [])
        y = y0 + 110 + 24
        for label in bands:
            c.box(x0, y, 560, 56, fill=b.panel, radius=8, name="band")
            c.text(x0 + 22, y, 520, label, size=24, color=b.on_dark_muted, font="mono", anchor="ctr", h=56, max_lines=1, name="band label")
            y += 68
        if m.get("highlight"):
            c.box(x0, y, 560, 56, fill=b.accent, radius=8, name="band highlight")
            c.text(x0 + 22, y, 520, m["highlight"], size=24, color=b.on_accent, font="mono", bold=True, anchor="ctr", h=56, max_lines=1, name="band label")
    c.footer(d.get("footer"))


def stat(c: Ctx, d: dict) -> None:
    """Dark page: one huge number, the statement that explains it, an optional quote, and a dot chart on the right."""
    b = c.brand
    c.need(d, "kicker", "number", "statement")
    c.page(True)
    c.kicker(d["kicker"], 79, bold=False)
    c.text(MARGIN, 200, 900, d["number"], size=240, color=b.accent, bold=True, lh=1.0, h=240, max_lines=1, name="number")
    _, sh = c.title(MARGIN, 502, 864, d["statement"], size=48, color=b.on_dark, bold=False, lh=1.15, max_lines=4)
    q = d.get("quote")
    if q:
        _, qh = c.text(MARGIN, 502 + sh + 44, 864, f"“{q['text']}”", size=32, color=b.on_dark_muted, italic=True, lh=1.3, max_lines=3, name="quote")
        c.text(MARGIN, 502 + sh + 44 + qh + 14, 864, q["by"], size=24, color=b.accent, font="mono", max_lines=2, name="quote by")
    ch = d.get("chart")
    if ch:
        x0 = 1152
        c.text(x0, 166, 560, ch["label"], size=24, color=b.on_dark_dim, font="mono", max_lines=1, name="chart label")
        style = {
            "full": dict(fill=b.accent),
            "run": dict(fill=b.blend(b.accent_deep, b.dark, 0.55)),
            "not": dict(line=b.dark_border, lw=2),
        }
        dots = [g["style"] for g in ch["groups"] for _ in range(int(g["count"]))]
        per_row = 6
        for i, st in enumerate(dots):
            r, k = divmod(i, per_row)
            c.box(x0 + k * 95, 232 + r * 95, 66, 66, kind="ellipse", name=f"dot {st}", **style[st])
        rows = -(-len(dots) // per_row)
        y = 232 + (rows - 1) * 95 + 66 + 30
        for g in ch["groups"]:
            c.box(x0, y + 2, 26, 26, kind="ellipse", name="legend dot", **style[g["style"]])
            _, lh_ = c.text(x0 + 42, y, 518, f"{g['label']} ({g['count']})", size=24, color=b.on_dark_muted, lh=1.2, max_lines=2, name="legend")
            y += max(30, lh_) + 14
        if y > CONTENT_BOTTOM:
            c.fail("chart", f"legend ends at {y:.0f}px, below the footer line", soft=True)
    c.footer(d.get("footer"))


def tiles_stats(c: Ctx, d: dict) -> None:
    """Light page: a row of tiles in one or two bracketed groups (some tiles highlighted), three stat cards, a takeaway."""
    b = c.brand
    c.need(d, "kicker", "title", "groups", "stats")
    c.page(False)
    top = c.head(d["kicker"], d["title"])
    groups = d["groups"]
    n_tiles = sum(len(g["tiles"]) for g in groups)
    gap_g, gap_t = 47, 47
    tw = (CONTENT_W - gap_g * (len(groups) - 1) - gap_t * (n_tiles - len(groups))) / n_tiles
    x = MARGIN
    for g in groups:
        gx = x
        for t in g["tiles"]:
            hi = bool(t.get("highlight"))
            c.box(x, top, tw, 209, fill=b.brand if hi else b.card, line=b.brand if hi else b.border, radius=b.radius, name="tile")
            # label and sub-label differ in size, so they are two boxes centred as a pair
            lab_h = 52 * 1.2
            sub_h, _ = c.measure(t["sub"], tw - 24, 26, lh=1.2)
            y0 = top + (209 - (lab_h + 12 + sub_h)) / 2
            c.text(x + 12, y0, tw - 24, t["label"], size=52, color=b.on_brand if hi else b.text, bold=True, align="c", max_lines=1, name="tile label")
            c.text(x + 12, y0 + lab_h + 12, tw - 24, t["sub"], size=26, color=b.tint if hi else b.muted, align="c", max_lines=2, name="tile sub")
            x += tw + gap_t
        gw = x - gap_t - gx
        hi_g = bool(g.get("highlight"))
        c.hline(gx, top + 209 + 26, gx + gw, top + 209 + 26, b.brand if hi_g else b.muted, 2)
        c.text(gx, top + 209 + 26 + 10, gw, g["label"], size=24, color=b.brand if hi_g else b.muted, font="mono", bold=True, align="c", max_lines=1, name="group label")
        x += gap_g - gap_t
    sy = top + 209 + 26 + 10 + 31 + 83  # tiles, bracket gap, bracket label, then the stat row's 83 px margin
    n = len(d["stats"])
    sw = (CONTENT_W - 43 * (n - 1)) / n
    for i, s in enumerate(d["stats"]):
        sx = MARGIN + i * (sw + 43)
        c.box(sx, sy, sw, 223, fill=b.card, line=b.border, radius=b.radius, name="stat card")
        c.text(sx + 43, sy + 40, sw - 86, s["value"], size=60, color=b.brand, bold=True, lh=1.2, max_lines=1, name="stat value")
        c.text(sx + 43, sy + 40 + 72 + 10, sw - 86, s["label"], size=28, color=b.muted, lh=1.2, h=223 - 40 - 72 - 10 - 28, name="stat label")
    if d.get("takeaway"):
        c.text(MARGIN, sy + 223 + 36, CONTENT_W, d["takeaway"], size=28, color=b.text, max_lines=2, name="takeaway")
    c.footer(d.get("footer"))


def list_card(c: Ctx, d: dict) -> None:
    """Light page: mono labels with text rows and divider lines on the left, a dark card with pill rows on the right."""
    b = c.brand
    c.need(d, "kicker", "title", "rows", "card")
    c.page(False)
    top = c.head(d["kicker"], d["title"])
    y = top
    for i, r in enumerate(d["rows"]):
        pad_t = 0 if i == 0 else 17
        if i:
            c.hline(MARGIN, y, MARGIN + 1030, y, b.border, 1)
        lh_, _ = c.measure(r["label"], 300, 24, font="mono", bold=True)
        th, _ = c.measure(r["text"], 730, 28, lh=1.25)
        c.text(MARGIN, y + pad_t, 300, r["label"].upper(), size=24, color=b.brand, font="mono", bold=True, max_lines=2, name="row label")
        c.text(MARGIN + 300, y + pad_t, 730, r["text"], size=28, color=b.text, lh=1.25, h=th, name="row text")
        y += pad_t + max(lh_, th) + 17
    if y > CONTENT_BOTTOM:
        c.fail("rows", f"list ends at {y:.0f}px, below the footer line", soft=True)
    card = d["card"]
    cw, cx = 433, MARGIN + CONTENT_W - 433
    inner = cw - 100
    kh, _ = c.measure(card["kicker"].upper(), inner, 24, font="mono", bold=True, spc=1)
    th, _ = c.measure(card["text"], inner, 28, lh=1.25)
    pills = card["pills"]
    need = 43 + kh + 18 + th + 50 + len(pills) * 79 + (len(pills) - 1) * 22 + 43
    ch = max(670, need)
    if top + ch > CONTENT_BOTTOM:
        c.fail("card", f"card needs {need:.0f}px; only {CONTENT_BOTTOM - top:.0f}px fit (shorten the text or drop a pill)", soft=True)
    c.box(cx, top, cw, ch, fill=b.dark, radius=b.radius, name="card")
    c.text(cx + 50, top + 43, inner, card["kicker"].upper(), size=24, color=b.accent, font="mono", bold=True, spc=1, max_lines=2, name="card kicker")
    c.text(cx + 50, top + 43 + kh + 18, inner, card["text"], size=28, color=b.on_dark, lh=1.25, name="card text")
    py = top + 43 + kh + 18 + th + 50
    for p in pills:
        c.box(cx + 50, py, inner, 79, fill=b.panel, line=b.dark_border, radius=40, name="pill")
        c.icon(p.get("icon"), cx + 50 + 28, py + 20, 39, b.accent, fallback=p["label"])
        c.text(cx + 50 + 28 + 39 + 20, py, inner - 28 - 39 - 20 - 20, p["label"], size=28, color=b.on_dark, bold=True, anchor="ctr", h=79, max_lines=1, name="pill label")
        py += 79 + 22
    c.footer(d.get("footer"))


def flow_hub(c: Ctx, d: dict) -> None:
    """Light page: source cards, arrow, dark hub card, arrow, output cards."""
    b = c.brand
    c.need(d, "kicker", "title", "sources", "hub", "outputs")
    c.page(False)
    top = c.head(d["kicker"], d["title"])
    rowh, gap = 622, 16
    colw, hubw, arrw = 540, 440, 56
    outx = MARGIN + colw + 16 + arrw + 16 + hubw + 16 + arrw + 16
    outw = MARGIN + CONTENT_W - outx
    src = d["sources"]
    sh = (rowh - gap * (len(src) - 1)) / len(src)
    for i, s in enumerate(src):
        y = top + i * (sh + gap)
        c.box(MARGIN, y, colw, sh, fill=b.card, line=b.border, radius=b.radius, name="source card")
        c.icon_circle(s.get("icon"), MARGIN + 24, y + (sh - 64) / 2, 64, s["name"])
        tw = colw - 24 - 64 - 20 - 24
        nh, _ = c.measure(s["name"], tw, 26, bold=True)
        dh, _ = c.measure(s["desc"], tw, 24, lh=1.2)
        if nh + 4 + dh > sh - 8:
            c.fail(f"sources[{i}]", f"text needs {nh + 4 + dh:.0f}px, card is {sh:.0f}px", soft=True)
        y0 = y + (sh - nh - 4 - dh) / 2
        c.text(MARGIN + 24 + 64 + 20, y0, tw, s["name"], size=26, color=b.text, bold=True, max_lines=1, name="source name")
        c.text(MARGIN + 24 + 64 + 20, y0 + nh + 4, tw, s["desc"], size=24, color=b.muted, lh=1.2, name="source desc")
    hx = MARGIN + colw + 16 + arrw + 16
    c.box(MARGIN + colw + 16, top + rowh / 2 - 14, arrw, 28, fill=b.brand, kind="arrow", name="arrow in")
    c.box(hx, top, hubw, rowh, fill=b.dark, radius=b.radius, name="hub")
    hub = d["hub"]
    inner = hubw - 80
    kh, _ = c.measure(hub["kicker"].upper(), inner, 24, font="mono", spc=2)
    tth, _ = c.measure(hub["title"], inner, 40, bold=True, lh=1.1)
    bullets = hub["bullets"]
    bh, _ = c.measure(bullets, inner, 26, lh=1.3, gap=16, bullet=True)
    total = kh + 16 + tth + 28 + bh
    if total > rowh - 80:
        c.fail("hub", f"hub text needs {total:.0f}px, card has {rowh - 80}px", soft=True)
    y0 = top + (rowh - total) / 2
    c.text(hx + 40, y0, inner, hub["kicker"].upper(), size=24, color=b.accent, font="mono", spc=2, max_lines=2, name="hub kicker")
    c.text(hx + 40, y0 + kh + 16, inner, hub["title"], size=40, color=b.on_dark, bold=True, lh=1.1, name="hub title")
    c.text(hx + 40, y0 + kh + 16 + tth + 28, inner, bullets, size=26, color=b.on_dark_muted, lh=1.3, gap=16, bullet=True, name="hub bullets")
    c.box(hx + hubw + 16, top + rowh / 2 - 14, arrw, 28, fill=b.brand, kind="arrow", name="arrow out")
    outs = d["outputs"]
    oh = (rowh - gap * (len(outs) - 1)) / len(outs)
    for i, o in enumerate(outs):
        y = top + i * (oh + gap)
        c.box(outx, y, outw, oh, fill=b.card, line=b.border, radius=b.radius, name="output card")
        tw = outw - 56
        nh, _ = c.measure(o["name"], tw, 26, bold=True)
        dh, _ = c.measure(o["desc"], tw, 24, lh=1.2)
        if nh + 6 + dh > oh - 8:
            c.fail(f"outputs[{i}]", f"text needs {nh + 6 + dh:.0f}px, card is {oh:.0f}px", soft=True)
        y0 = y + (oh - nh - 6 - dh) / 2
        c.text(outx + 28, y0, tw, o["name"], size=26, color=b.text, bold=True, max_lines=1, name="output name")
        c.text(outx + 28, y0 + nh + 6, tw, o["desc"], size=24, color=b.muted, lh=1.2, name="output desc")
    c.footer(d.get("footer"))


def columns(c: Ctx, d: dict) -> None:
    """Light page: three columns, each a dark header band over rows with a name, a status chip and a description."""
    b = c.brand
    c.need(d, "kicker", "title", "columns")
    c.page(False)
    top = c.head(d["kicker"], d["title"])
    cols = d["columns"]
    cw = (CONTENT_W - 43 * (len(cols) - 1)) / len(cols)
    inner = cw - 52
    laid = []
    for col in cols:
        rows, y = [], 0.0
        for r in col["rows"]:
            chip_w = c.m.width(r["chip"], "text", False, 24) + 28 + 2 if r.get("chip") else 0
            nw = inner - (chip_w + 12 if chip_w else 0)
            nh, _ = c.measure(r["name"], nw, 26, bold=True)
            dh, _ = c.measure(r["desc"], inner, 24, lh=1.2)
            top_h = max(nh, 33 if chip_w else 0)
            rh = 14 + top_h + 4 + dh + 14
            rows.append((r, chip_w, nw, nh, top_h, dh, rh))
            y += rh
        laid.append((col, rows, y))
    # rows line up across columns: row i is as tall as the tallest row i in any column
    row_hs = [max(rows[i][6] for _, rows, _ in laid) for i in range(max(len(rows) for _, rows, _ in laid))]
    body = sum(row_hs)
    total = 100 + body
    if top + total > CONTENT_BOTTOM:
        c.fail("columns", f"columns need {total:.0f}px; only {CONTENT_BOTTOM - top:.0f}px fit", soft=True)
    for ci, (col, rows, _) in enumerate(laid):
        x = MARGIN + ci * (cw + 43)
        c.box(x, top, cw, total, fill=b.card, line=b.border, radius=b.radius, name="column card")
        c.box(x, top, cw, 100, fill=b.dark, radius=b.radius, kind="top", name="column head")
        ix = x + 26
        if col.get("icon"):
            c.icon(col["icon"], ix, top + 17, 32, b.accent, fallback=col["title"])
            ix += 46
        c.text(ix, top + 14, cw - 52, col["title"], size=32, color=b.on_dark, bold=True, lh=1.2, max_lines=1, name="column title")
        c.text(x + 26, top + 14 + 38 + 2, cw - 52, col["sub"], size=24, color=b.on_dark_muted, lh=1.2, max_lines=1, name="column sub")
        y = top + 100
        for ri, (r, chip_w, nw, nh, top_h, dh, rh) in enumerate(rows):
            if ri:
                c.hline(x, y, x + cw, y, b.border, 1)
            c.text(x + 26, y + 14 + (top_h - nh) / 2, nw, r["name"], size=26, color=b.text, bold=True, name="row name")
            if chip_w:
                filled = r.get("chip_style", "filled") == "filled"
                cx = x + cw - 26 - chip_w
                c.box(cx, y + 14 + (top_h - 33) / 2, chip_w, 33, fill=b.tint if filled else None, line=None if filled else b.muted,
                      radius=16.5, name="chip")
                c.text(cx, y + 14 + (top_h - 33) / 2, chip_w, r["chip"], size=24, color=b.brand if filled else b.muted, align="c",
                       anchor="ctr", h=33, max_lines=1, name="chip text")
            c.text(x + 26, y + 14 + top_h + 4, inner, r["desc"], size=24, color=b.muted, lh=1.2, name="row desc")
            y += row_hs[ri]
    c.footer(d.get("footer"))


def media(c: Ctx, d: dict) -> None:
    """Dark page: framed picture on the left, numbered points on the right."""
    b = c.brand
    c.need(d, "kicker", "title", "image", "points")
    c.page(True)
    c.kicker(d["kicker"], 79, bold=False)
    fy = 79 + 31 + 68
    c.box(MARGIN, fy, 1172, 740, fill=b.frame, line=b.dark_border, lw=2, radius=16, name="frame")
    img_path = Path(d["image"])
    if not img_path.is_absolute():
        img_path = c.deck_dir / img_path
    if not img_path.is_file():
        c.fail("image", f"{img_path} not found")
    im = Image.open(img_path)
    s = min(1152 / im.width, 720 / im.height)
    iw, ih = im.width * s, im.height * s
    pic = c.slide.shapes.add_picture(str(img_path), emu(MARGIN + 10 + (1152 - iw) / 2), emu(fy + 10 + (720 - ih) / 2), emu(iw), emu(ih))
    pic.name = "picture"
    pic._element.nvPicPr.cNvPr.set("descr", d.get("alt", d["title"]))
    colx, colw = MARGIN + 1172 + 42, 446
    th, _ = c.measure(d["title"], colw, 40, bold=True, lh=1.15)
    pts = d["points"]
    ph, heights = 0.0, []
    for p in pts:
        h_, _ = c.measure(p, 380, 25, lh=1.3)
        heights.append(max(46, h_))
    ph = sum(heights) + 40 * (len(pts) - 1)
    note = d.get("note")
    nh = 31 if note else 0
    free = 740 - th - ph - nh
    if free < 40:
        c.fail("points", f"title + points + note need {th + ph + nh:.0f}px of the 740px column", soft=True)
    gap = free / (2 if note else 1)
    c.title(colx, fy, colw, d["title"], size=40, color=b.on_dark, lh=1.15, max_lines=6)
    y = fy + th + (gap if note else free / 2)
    for i, p in enumerate(pts):
        c.box(colx, y, 46, 46, fill=b.accent, kind="ellipse", name="point dot")
        c.text(colx, y, 46, str(i + 1), size=24, color=b.on_accent, font="mono", bold=True, align="c", anchor="ctr", h=46, name="point number")
        c.text(colx + 66, y, 380, p, size=25, color=b.on_dark_muted, lh=1.3, name="point text")
        y += heights[i] + 40
    if note:
        c.text(colx, fy + 740 - 31, colw, note, size=24, color=b.accent, font="mono", max_lines=1, name="media note")
    c.footer(d.get("footer"))


def table(c: Ctx, d: dict) -> None:
    """Light page: native table, dark header row, banded rows. Row heights are measured, so the footer is never reached."""
    b = c.brand
    c.need(d, "kicker", "title", "columns", "rows")
    c.page(False)
    top = c.head(d["kicker"], d["title"])
    cols, rows = d["columns"], d["rows"]
    n = len(cols)
    pad_x, pad_y = 20, 14

    def cell_text(v):
        return v["text"] if isinstance(v, dict) else str(v)

    if d.get("widths"):
        tot = float(sum(d["widths"]))
        widths = [CONTENT_W * w / tot for w in d["widths"]]
    else:
        nat = [max(c.m.width(cell_text(r[i]), "text", False, 24) for r in rows + [cols]) + 2 * pad_x + 12 for i in range(n)]
        scale = CONTENT_W / sum(nat)
        widths = [w * scale for w in nat]
    aligns = d.get("align", ["l"] * n)
    tone = {"alert": b.alert, "warn": b.warn, "ok": b.brand, "muted": b.muted, None: b.text}

    def row_h(r, bold=False):
        hs = [c.measure(cell_text(v), widths[i] - 2 * pad_x, 24, bold=bold or (isinstance(v, dict) and v.get("bold", False)), lh=1.3)[0]
              for i, v in enumerate(r)]
        return max(hs) + 2 * pad_y

    heights = [row_h(cols, True)] + [row_h(r) for r in rows]
    total = sum(heights)
    src_h = 24 + 31 if d.get("source") else 0
    if top + total + src_h > CONTENT_BOTTOM:
        c.fail("rows", f"table needs {total + src_h:.0f}px; only {CONTENT_BOTTOM - top:.0f}px fit (fewer rows, or split the slide)", soft=True)
    gf = c.slide.shapes.add_table(len(rows) + 1, n, emu(MARGIN), emu(top), emu(CONTENT_W), emu(total))
    gf.name = "table"
    tbl = gf.table
    tblPr = tbl._tbl.tblPr
    tblPr.set("firstRow", "1")
    tblPr.set("bandRow", "0")
    sid = tblPr.find(qn("a:tableStyleId"))
    if sid is None:
        sid = _sub(tblPr, "a:tableStyleId")
    sid.text = NO_STYLE_TABLE
    for i, wd in enumerate(widths):
        tbl.columns[i].width = emu(wd)
    for j, hh in enumerate(heights):
        tbl.rows[j].height = emu(hh)
    allrows = [cols] + rows
    for j, r in enumerate(allrows):
        header = j == 0
        fill = b.dark if header else (b.card if j % 2 else b.page)
        for i, v in enumerate(r):
            cell = tbl.cell(j, i)
            st = v if isinstance(v, dict) else {}
            write_paras(cell.text_frame, norm_paras(cell_text(v)), size=24, color=b.on_dark if header else tone.get(st.get("tone"), b.text),
                        font=b.font("text"), bold=header or st.get("bold", False), italic=False, lh=1.3, align=aligns[i], spc=0, gap=0,
                        anchor="ctr", bullet_color=b.brand)
            tc = cell._tc
            tcPr = tc.get_or_add_tcPr()
            for k, v_ in (("marL", pad_x), ("marR", pad_x), ("marT", pad_y), ("marB", pad_y)):
                tcPr.set(k, str(int(emu(v_))))
            tcPr.set("anchor", "ctr")
            for ch in list(tcPr):
                tcPr.remove(ch)
            for side in ("a:lnL", "a:lnR", "a:lnT"):
                _sub(_sub(tcPr, side, w=0), "a:noFill")
            lnb = _sub(tcPr, "a:lnB", w=int(emu(1)), cap="flat", cmpd="sng", algn="ctr")
            _sub(_sub(lnb, "a:solidFill"), "a:srgbClr", val=b.dark if header else b.border)
            _sub(lnb, "a:prstDash", val="solid")
            _sub(_sub(tcPr, "a:solidFill"), "a:srgbClr", val=fill)
    if d.get("source"):
        c.text(MARGIN, top + total + 24, CONTENT_W, d["source"], size=24, color=b.muted, max_lines=1, name="source")
    c.footer(d.get("footer"))


def divider(c: Ctx, d: dict) -> None:
    """Dark section break: kicker, title, and a wrapping row of outlined pills."""
    b = c.brand
    c.need(d, "kicker", "title")
    c.page(True)
    c.kicker(d["kicker"], 317, size=26, spc=4, bold=False)
    _, th = c.title(MARGIN, 317 + 34 + 40, CONTENT_W, d["title"], size=88, color=b.on_dark, lh=1.1, max_lines=2)
    x, y = MARGIN, 317 + 34 + 40 + th + 70
    for label in d.get("pills", []):
        w = c.m.width(label, "text", False, 24) + 52 + 4
        if x + w > MARGIN + CONTENT_W:
            x, y = MARGIN, y + 60 + 22
        c.box(x, y, w, 60, line=b.dark_border, radius=30, name="pill")
        c.text(x, y, w, label, size=24, color=b.on_dark_muted, align="c", anchor="ctr", h=60, max_lines=1, name="pill label")
        x += w + 22
    c.footer(d.get("footer"))


BLOCKS = {f.__name__: f for f in (cover, stat, tiles_stats, list_card, flow_hub, columns, media, table, divider)}


# ------------------------------------------------------------------------------------------- presentation
def _theme_patch(prs, brand: Brand) -> None:
    """Theme fonts and colours follow the brand, so text typed into the deck later starts in the brand font and the
    colour picker offers the brand colours."""
    part = prs.slide_master.part.part_related_by(RT.THEME)
    root = etree.fromstring(part.blob)
    ns = {"a": "http://schemas.openxmlformats.org/drawingml/2006/main"}
    for tag, key in (("majorFont", "text"), ("minorFont", "text")):
        root.find(f".//a:{tag}/a:latin", ns).set("typeface", brand.font(key))
    scheme = {"dk1": brand.text, "lt1": brand.card, "dk2": brand.dark, "lt2": brand.page, "accent1": brand.brand,
              "accent2": brand.accent, "accent3": brand.panel, "accent4": brand.muted, "accent5": brand.border,
              "accent6": brand.accent_deep, "hlink": brand.brand, "folHlink": brand.muted}
    clr = root.find(".//a:clrScheme", ns)
    for k, v in scheme.items():
        el = clr.find(f"a:{k}", ns)
        for ch in list(el):
            el.remove(ch)
        etree.SubElement(el, qn("a:srgbClr")).set("val", v)
    part._blob = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


def new_presentation(brand: Brand, title: str = "") -> tuple:
    """16:9 deck with one 'Brand page' layout (Title Only) whose title sits where the blocks put it."""
    prs = Presentation()
    old_w = prs.slide_width
    prs.slide_width, prs.slide_height = emu(W), emu(H)
    scale = prs.slide_width / old_w
    keep = next(lay for lay in prs.slide_layouts if lay.name == "Title Only")
    for lay in list(prs.slide_layouts):
        if lay is not keep:
            prs.slide_layouts.remove(lay)
    keep._element.cSld.set("name", "Brand page")
    for holder in (prs.slide_master, keep):
        for shp in holder.shapes:
            if shp.is_placeholder:
                l, t, w, h = shp.left, shp.top, shp.width, shp.height
                shp.left, shp.top, shp.width, shp.height = int(l * scale), t, int(w * scale), h
    for shp in keep.placeholders:
        if shp.placeholder_format.type is not None and "TITLE" in str(shp.placeholder_format.type):
            shp.left, shp.top, shp.width, shp.height = emu(MARGIN), emu(123), emu(CONTENT_W), emu(117)
    ts = prs.slide_master._element.find(qn("p:txStyles")).find(qn("p:titleStyle")).find(qn("a:lvl1pPr"))
    ts.set("algn", "l")
    d = ts.find(qn("a:defRPr"))
    d.set("sz", str(round(pt(52) * 100)))
    d.set("b", "1")
    _theme_patch(prs, brand)
    prs.core_properties.title = title
    prs.core_properties.author = brand.name
    return prs, keep


def add_slide(prs, layout, brand: Brand, metrics: Metrics, d: dict, n: int, total: int, deck_dir: Path, icon_dir: Path | None,
              transition: str | None = None) -> Ctx:
    name = d.get("block")
    if name not in BLOCKS:
        raise BuildError(f"slide {n}: unknown block {name!r} (have: {', '.join(BLOCKS)})")
    slide = prs.slides.add_slide(layout)
    c = Ctx(prs, slide, brand, metrics, n, total, name)
    c.deck_dir = deck_dir
    c.icon_dir = icon_dir
    BLOCKS[name](c, d)
    if transition == "fade":
        # <p:transition> sits after <p:clrMapOvr> in the slide; python-pptx has no API for it
        tr = etree.Element(qn("p:transition"))
        tr.set("spd", "med")
        etree.SubElement(tr, qn("p:fade"))
        slide._element.find(qn("p:clrMapOvr")).addnext(tr)
    elif transition:
        raise BuildError(f"slide {n}: unknown transition {transition!r} (have: fade)")
    if d.get("notes"):
        slide.notes_slide.notes_text_frame.text = d["notes"]
    return c
