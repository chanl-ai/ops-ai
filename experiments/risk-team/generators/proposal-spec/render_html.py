"""HTML renderer: one self-contained page (fonts and logo embedded, brand as CSS variables, print CSS). It is the
preview, and Chromium prints the same file to PDF, so the PDF and the preview cannot drift apart."""

from __future__ import annotations

import base64
from html import escape as e
from pathlib import Path

import common as K
from common import load_brand

FONT_FILES = {"Regular": 400, "Bold": 700}


def _b64(path: Path) -> str:
    return base64.b64encode(path.read_bytes()).decode()


def font_faces(brand, fonts_dir: Path | None) -> str:
    if not fonts_dir:
        return ""
    out = []
    for key in ("text", "mono"):
        fam = brand.fonts[key]
        for style, weight in FONT_FILES.items():
            f = Path(fonts_dir) / f"{fam.replace(' ', '')}-{style}.ttf"
            if f.is_file():
                out.append(f'@font-face{{font-family:"{fam}";font-weight:{weight};font-style:normal;src:url(data:font/ttf;base64,{_b64(f)}) format("truetype")}}')
    return "\n".join(out)


def logo_tag(brand, on_dark: bool, height: int) -> str:
    p = brand.logo(on_dark)
    if not p or not p.is_file():
        return ""
    return f'<img class="logo" alt="{e(brand.name)} logo" style="height:{height}px" src="data:image/png;base64,{_b64(p)}">'


def css(brand, footer_left: str) -> str:
    c = {k: "#" + v for k, v in brand.colors.items()}
    tokens = "".join(f"--{k.replace('_', '-')}:{v};" for k, v in c.items())
    text, mono = brand.fonts["text"], brand.fonts["mono"]
    fb_text, fb_mono = brand.fonts.get("text_fallback", "Arial"), brand.fonts.get("mono_fallback", "Courier New")
    return f"""
:root{{{tokens}--radius:{brand.radius}px;--font-text:"{text}","{fb_text}",system-ui,sans-serif;--font-mono:"{mono}","{fb_mono}",ui-monospace,monospace}}
*{{box-sizing:border-box}}
html{{-webkit-print-color-adjust:exact;print-color-adjust:exact}}
body{{margin:0;background:var(--page);color:var(--text);font-family:var(--font-text);font-size:15px;line-height:1.5}}
.doc{{max-width:880px;margin:0 auto;padding:32px 16px 56px;display:flex;flex-direction:column;gap:20px}}
.mono,.kicker,th,.source,.meta dt,.chip,.step-n{{font-family:var(--font-mono)}}
.hero{{background:var(--dark);color:var(--on-dark);border-radius:var(--radius);padding:40px 44px 36px;break-inside:avoid}}
.hero .logo{{display:block;margin-bottom:28px}}
.kicker{{font-size:12px;letter-spacing:.16em;text-transform:uppercase;color:var(--accent);font-weight:700}}
.hero h1{{font-size:40px;line-height:1.08;margin:14px 0 12px;letter-spacing:-.01em}}
.hero p{{margin:0;font-size:18px;color:var(--on-dark-muted);max-width:42em}}
.chips{{display:flex;flex-wrap:wrap;gap:8px;margin-top:24px}}
.chip{{font-size:12px;border:1px solid var(--dark-border);color:var(--on-dark-muted);border-radius:999px;padding:5px 13px}}
.meta{{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:10px 20px;margin:0;padding:0 4px}}
.meta div{{min-width:0}}.meta dt{{font-size:11px;letter-spacing:.12em;text-transform:uppercase;color:var(--muted)}}
.meta dd{{margin:2px 0 0;font-weight:700;overflow-wrap:anywhere}}
.keep{{break-inside:avoid}}
h2{{font-size:22px;line-height:1.2;margin:0 0 12px;break-after:avoid;color:var(--text)}}
h2::before{{content:"";display:block;width:36px;height:4px;border-radius:2px;background:var(--accent);margin-bottom:10px}}
.card{{background:var(--card);border:1px solid var(--border);border-radius:var(--radius);padding:22px 24px}}
.card p{{margin:0 0 10px}}.card p:last-child{{margin-bottom:0}}
.card ul{{margin:8px 0 0;padding-left:20px}}.card li{{margin:3px 0}}
.lede{{margin:0 0 12px;color:var(--muted)}}
table{{width:100%;border-collapse:collapse;font-size:14px;font-variant-numeric:tabular-nums}}
th{{background:var(--dark);color:var(--on-dark);text-align:left;font-size:11px;letter-spacing:.1em;text-transform:uppercase;padding:10px 14px;font-weight:700}}
thead{{display:table-header-group}}tr{{break-inside:avoid}}
th:first-child{{border-top-left-radius:calc(var(--radius) - 4px)}}th:last-child{{border-top-right-radius:calc(var(--radius) - 4px)}}
td{{padding:10px 14px;border-bottom:1px solid var(--border);vertical-align:top}}
td.r,th.r{{text-align:right}}
tbody tr:nth-child(even) td{{background:color-mix(in srgb,var(--page) 70%,var(--card))}}
tr.total td{{font-weight:700;border-top:2px solid var(--text);border-bottom:0;background:var(--card)}}
td.label{{color:var(--muted);width:34%}}
.tablewrap{{background:var(--card);border:1px solid var(--border);border-radius:var(--radius);overflow:hidden}}
.tablewrap table{{margin:0}}.tablewrap td:first-child,.tablewrap th:first-child{{padding-left:20px}}
.source{{font-size:11px;color:var(--muted);margin:8px 2px 0;letter-spacing:.02em}}
.stat{{background:var(--dark);color:var(--on-dark);border-radius:var(--radius);padding:30px 44px;display:grid;grid-template-columns:auto 1fr;gap:8px 36px;align-items:center;break-inside:avoid}}
.stat .kicker{{grid-column:1/-1}}.stat .fig{{font-size:68px;line-height:1;font-weight:700;color:var(--accent);letter-spacing:-.02em;white-space:nowrap}}
.stat p{{margin:0;font-size:19px;color:var(--on-dark);max-width:24em}}.stat p.source{{grid-column:1/-1;font-size:11px;color:var(--on-dark-dim);margin:6px 0 0;max-width:none}}
.chipcell{{display:inline-block;font-size:11px;font-weight:700;padding:2px 10px;border-radius:999px;font-family:var(--font-mono)}}
.pass{{background:var(--tint);color:var(--brand)}}.fail{{background:#F9DEDC;color:#9F1D17}}
.steps{{display:grid;gap:14px}}@media (max-width:640px){{.steps{{grid-template-columns:1fr!important}}}}
.step{{background:var(--card);border:1px solid var(--border);border-radius:var(--radius);padding:18px 18px 16px;break-inside:avoid}}
.step-n{{display:inline-flex;width:34px;height:34px;border-radius:50%;background:var(--brand);color:var(--on-brand);align-items:center;justify-content:center;font-weight:700;font-size:14px;margin-bottom:10px}}
.step h3{{margin:0 0 4px;font-size:16px}}.step p{{margin:0;font-size:13.5px;color:var(--muted)}}
ol.clauses{{margin:0;padding:0;list-style:none;display:flex;flex-direction:column;gap:12px}}
ol.clauses li{{background:var(--card);border:1px solid var(--border);border-radius:var(--radius);padding:16px 22px 14px 56px;position:relative;break-inside:avoid;counter-increment:cl}}
ol.clauses li::before{{content:counter(cl);position:absolute;left:18px;top:15px;width:28px;height:28px;border-radius:50%;background:var(--tint);color:var(--brand);font:700 13px/28px var(--font-mono);text-align:center}}
ol.clauses h3{{margin:0 0 4px;font-size:16px}}ol.clauses p{{margin:0}}ol.clauses .source{{margin-top:8px}}
.sign{{break-inside:avoid}}.sign .sig{{margin-top:42px;border-top:1px solid var(--text);padding-top:6px;max-width:300px}}
.sign .sigs{{display:flex;gap:48px;flex-wrap:wrap}}.sig b{{display:block}}.sig span{{color:var(--muted);font-size:13px}}
@page{{size:Letter;margin:16mm 15mm 20mm;@bottom-left{{content:"{e(footer_left)}";font:8pt "{mono}","{fb_mono}",monospace;color:#{brand.muted}}}@bottom-right{{content:"Page " counter(page) " of " counter(pages);font:8pt "{mono}","{fb_mono}",monospace;color:#{brand.muted}}}}}
@media print{{body{{background:#fff;font-size:12.5px}}.doc{{max-width:none;padding:0;gap:12px}}.hero{{padding:28px 34px 26px}}.hero h1{{font-size:34px}}
.stat{{padding:20px 34px}}.stat .fig{{font-size:54px}}h2{{font-size:18px;margin-bottom:9px}}h2::before{{margin-bottom:7px}}.card{{padding:14px 20px}}td{{padding:6px 12px}}th{{padding:7px 12px}}table{{font-size:12px}}ol.clauses{{gap:9px}}ol.clauses li{{padding:12px 20px 11px 54px}}ol.clauses li::before{{top:12px}}.step{{padding:14px 16px 12px}}}}
@media (max-width:560px){{.hero{{padding:28px 22px}}.hero h1{{font-size:30px}}.stat{{grid-template-columns:1fr;padding:24px 22px}}.stat .fig{{font-size:52px}}
th,td{{padding:8px 10px}}td.label{{width:auto}}.tablewrap{{overflow-x:auto}}}}
"""


def _table(head: list[str], rows: list[list[str]], aligns: list[str], total: list[str] | None = None, label_first: bool = False, chip_col: int | None = None) -> str:
    th = "".join(f'<th class="{"r" if a == "r" else ""}">{e(h)}</th>' for h, a in zip(head, aligns))
    body = []
    for r in rows:
        tds = []
        for j, (cell, a) in enumerate(zip(r, aligns)):
            if chip_col == j:
                cls = "pass" if cell == "Pass" else "fail"
                tds.append(f'<td><span class="chipcell {cls}">{e(cell)}</span></td>')
            else:
                cls = ("r " if a == "r" else "") + ("label" if (label_first and j == 0) else "")
                tds.append(f'<td class="{cls.strip()}">{e(cell)}</td>')
        body.append("<tr>" + "".join(tds) + "</tr>")
    if total:
        body.append('<tr class="total">' + "".join(f'<td class="{"r" if a == "r" else ""}">{e(c)}</td>' for c, a in zip(total, aligns)) + "</tr>")
    return f'<div class="tablewrap"><table><thead><tr>{th}</tr></thead><tbody>{"".join(body)}</tbody></table></div>'


def _src(b: dict) -> str:
    return f'<p class="source">Source: {e(str(b["source"]))}</p>' if b.get("source") else ""


def block_html(b: dict, doc: dict, brand, state: dict) -> str:
    t, cur, data = b["type"], K.currency(doc), doc["data"]
    h2 = f"<h2>{e(str(b['title']))}</h2>" if b.get("title") else ""
    if t == "cover":
        chips = "".join(f'<span class="chip">{e(str(x))}</span>' for x in b.get("items", []))
        lede = f"<p>{e(str(b['text']))}</p>" if b.get("text") else ""
        meta = []
        pr = data.get("proposal") or {}
        for label, val in (("Prepared for", data["borrower"]["name"]), ("Reference", pr.get("reference")), ("Date", K.long_date(pr["date"]) if pr.get("date") else None),
                           ("Valid until", K.long_date(pr["valid_until"]) if pr.get("valid_until") else None)):
            if val:
                meta.append(f"<div><dt>{label}</dt><dd>{e(str(val))}</dd></div>")
        return (f'<section class="hero keep">{logo_tag(brand, True, 40)}<div class="kicker">{e(data["lender"]["name"])}</div><h1>{e(str(b["title"]))}</h1>{lede}'
                f'<div class="chips">{chips}</div></section><dl class="meta">{"".join(meta)}</dl>')
    if t == "text":
        ul = "<ul>" + "".join(f"<li>{e(str(x))}</li>" for x in b.get("items", [])) + "</ul>" if b.get("items") else ""
        return f'<section class="block keep">{h2}<div class="card"><p>{e(str(b["text"]))}</p>{ul}</div></section>'
    if t == "stat":
        return (f'<section class="stat"><div class="kicker">{e(str(b["title"]))}</div><div class="fig">{e(str(b["figure"]))}</div>'
                f'<p>{e(str(b["text"]))}</p>{_src(b)}</section>')
    if t == "terms":
        rows = [[str(r["label"]), str(r["value"])] for r in b["rows"]]
        return f'<section class="block keep">{h2}{_table(["Term", "Detail"], rows, ["l", "l"], label_first=True)}{_src(b)}</section>'
    if t == "schedule":
        ys = b["yearly"]
        rows = [[f"Year {y['year']}", K.money2(y["payments"], cur), K.money2(y["interest"], cur), K.money2(y["principal"], cur), K.money2(y["close"], cur)] for y in ys]
        total = ["Total", K.money2(sum(y["payments"] for y in ys), cur), K.money2(sum(y["interest"] for y in ys), cur), K.money2(sum(y["principal"] for y in ys), cur), ""]
        lede = f'<p class="lede">{e(str(b["text"]))}</p>' if b.get("text") else ""
        return (f'<section class="block keep">{h2}{lede}{_table(["Year", "Payments", "Interest", "Principal", "Balance at year end"], rows, ["l", "r", "r", "r", "r"], total)}'
                f'{_src(b)}</section>')
    if t == "covenants":
        rows = [[c["name"], K.cov_requirement(c, cur), str(c["frequency"]).capitalize(), K.cov_value(c["metric"], c["actual"], cur), K.pct1(c["headroom"]), "Pass" if c["passes"] else "Fail"]
                for c in b["rows"]]  # fmt: skip
        lede = f'<p class="lede">{e(str(b["text"]))}</p>' if b.get("text") else ""
        return (f'<section class="block keep">{h2}{lede}{_table(["Covenant", "Required", "Tested", "Pro forma", "Headroom", "Result"], rows, ["l", "l", "l", "r", "r", "l"], chip_col=5)}'
                f'{_src(b)}</section>')
    if t == "table":
        rows, total = K.table_with_total(b["items"], b["rows"], cur)
        num = [("r" if total and total[j] and total[j] != "Total" else "l") for j in range(len(b["items"]))]
        return f'<section class="block keep">{h2}{_table(b["items"], rows, num, total)}{_src(b)}</section>'
    if t == "flow":
        cards = "".join(f'<div class="step"><span class="step-n">{i}</span><h3>{e(str(s["title"]))}</h3><p>{e(str(s["text"]))}</p></div>' for i, s in enumerate(b["items"], 1))
        return f'<section class="block keep">{h2}<div class="steps" style="grid-template-columns:repeat({len(b["items"])},1fr)">{cards}</div></section>'
    if t == "signoff":
        sigs = "".join(f'<div class="sig"><b>{e(str(r["label"]))}</b><span>{e(str(r["value"]))}</span></div>' for r in b["rows"])
        return f'<section class="sign keep"><p>{e(str(b["text"]))}</p><div class="sigs">{sigs}</div></section>'
    return ""


def clause_group(items: list[dict], start: int) -> str:
    lis = "".join(f'<li><h3>{e(str(c["title"]))}</h3><p>{e(str(c["text"]))}</p><p class="source">Policy: {e(str(c["source"]))}</p></li>' for c in items)
    head = "<h2>Terms and conditions</h2>" if start == 1 else ""  # the heading stays with the first clause; clauses may split between items
    return f'<section class="block">{head}<ol class="clauses" style="counter-reset:cl {start - 1}">{lis}</ol></section>'


def render(res, brand_name: str, fonts_dir: Path | None = None, fallback_fonts: bool = False) -> str:
    doc, brand = res.doc, load_brand(brand_name, fallback_fonts)
    pr = doc["data"].get("proposal") or {}
    footer_left = f"{doc['data']['lender']['name']}  ·  Proposal {pr.get('reference', '')}".strip()
    parts, n, i = [], 0, 0
    blocks = [b for b in doc["blocks"] if "html" in __import__("blockdefs").BLOCKS[b["type"]]["renders"]]
    while i < len(blocks):
        b = blocks[i]
        if b["type"] == "clause":
            j = i
            while j < len(blocks) and blocks[j]["type"] == "clause":
                j += 1
            parts.append(clause_group(blocks[i:j], n + 1))
            n += j - i
            i = j
            continue
        parts.append(block_html(b, doc, brand, {}))
        i += 1
    title = e(doc["title"])
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>{title}</title><style>{font_faces(brand, fonts_dir)}{css(brand, footer_left)}</style></head><body><main class="doc">{"".join(parts)}</main></body></html>')


def write(res, brand_name: str, out: Path, fonts_dir: Path | None = None, fallback_fonts: bool = False) -> Path:
    out.write_text(render(res, brand_name, fonts_dir, fallback_fonts), encoding="utf-8")
    return out
