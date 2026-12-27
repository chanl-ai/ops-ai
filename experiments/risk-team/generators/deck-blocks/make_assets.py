"""Builds the files the sample deck needs, once:

  assets/icons/<name>.png     Lucide icons (ISC licence) as black-on-transparent masks, recoloured per brand at build time.
                              Source: the lucide-react package already installed under ops-ai (node_modules), drawn
                              by icons.py with PIL (this Mac has no SVG rasteriser).
  assets/screenshot.png       A PIL-drawn stand-in for an app screenshot (the 'media' block's picture).
  assets/logo-harbor*.png     A made-up logo in two colourways, to prove the optional brand logo.

    python make_assets.py --fonts-dir $FONTS
"""

from __future__ import annotations

import argparse
import glob
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from icons import render_mask

HERE = Path(__file__).parent
ASSETS = HERE / "assets"
ICONS = ["landmark", "scale", "calculator", "folder-open", "gauge", "bell-ring", "file-text", "shield-check", "database", "lock", "cpu",
         "server", "mail", "users", "search", "zap", "book-open", "message-square", "badge-check", "clipboard-check", "trending-up",
         "building-2", "scroll-text", "file-search", "file-pen-line", "file-spreadsheet", "briefcase", "hand-coins", "refresh-cw",
         "triangle-alert", "circle-check", "pen-line"]


def lucide_dir() -> Path:
    hits = glob.glob(str(Path(__file__).resolve().parents[4] / "node_modules/.pnpm/lucide-react@*/node_modules/lucide-react/dist/esm/icons"))
    if not hits:
        raise SystemExit("lucide-react not found under ops-ai/node_modules; run pnpm install there or pass --lucide-dir")
    return Path(sorted(hits)[-1])


def make_icons(src: Path) -> None:
    out = ASSETS / "icons"
    out.mkdir(parents=True, exist_ok=True)
    for n in ICONS:
        render_mask(src, n).save(out / f"{n}.png")
    print(f"wrote {len(ICONS)} icon masks to {out}")


def font(fonts_dir: Path | None, name: str, size: int) -> ImageFont.ImageFont:
    if fonts_dir and (fonts_dir / name).is_file():
        return ImageFont.truetype(str(fonts_dir / name), size)
    return ImageFont.load_default()


def make_screenshot(fonts_dir: Path | None) -> None:
    S = 2
    w, h = 1152 * S, 720 * S
    im = Image.new("RGB", (w, h), "#EEF1F5")
    d = ImageDraw.Draw(im)
    f = lambda n, s: font(fonts_dir, n, s * S)  # noqa: E731
    reg, bold = "PublicSans-Regular.ttf", "PublicSans-Bold.ttf"
    d.rectangle([0, 0, w, 52 * S], fill="#FFFFFF")
    for i, c in enumerate(("#F0645A", "#F2B84B", "#58C16A")):
        d.ellipse([(20 + i * 24) * S, 18 * S, (34 + i * 24) * S, 32 * S], fill=c)
    d.rounded_rectangle([140 * S, 12 * S, 620 * S, 40 * S], radius=14 * S, fill="#EEF1F5")
    d.text((158 * S, 17 * S), "lending.example.org / covenants", font=f(reg, 15), fill="#6B7684")
    d.rectangle([0, 52 * S, 232 * S, h], fill="#1B2A41")
    d.text((26 * S, 78 * S), "Commercial lending", font=f(bold, 17), fill="#FFFFFF")
    for i, label in enumerate(("Portfolio", "Covenants", "Agreements", "Exceptions", "Audit log")):
        y = 130 + i * 46
        if label == "Covenants":
            d.rounded_rectangle([14 * S, y * S - 6 * S, 218 * S, (y + 34) * S], radius=8 * S, fill="#2C4468")
        d.text((34 * S, (y + 4) * S), label, font=f(reg, 16), fill="#DDE5F0")
    d.text((262 * S, 76 * S), "Covenant monitor", font=f(bold, 28), fill="#1B2A41")
    d.text((262 * S, 116 * S), "42 active facilities, tested monthly", font=f(reg, 16), fill="#6B7684")
    for i, (num, lab, col) in enumerate((("36", "In compliance", "#2E7D4F"), ("4", "Watch list", "#B7791F"), ("2", "Breach", "#B3261E"))):
        x = 262 + i * 200
        d.rounded_rectangle([x * S, 150 * S, (x + 184) * S, 236 * S], radius=12 * S, fill="#FFFFFF")
        d.text(((x + 18) * S, 160 * S), num, font=f(bold, 34), fill=col)
        d.text(((x + 18) * S, 204 * S), lab, font=f(reg, 15), fill="#6B7684")
    d.rounded_rectangle([262 * S, 258 * S, 1110 * S, 690 * S], radius=12 * S, fill="#FFFFFF")
    heads = (("Borrower", 284), ("Covenant", 560), ("Actual", 760), ("Status", 900))
    for lab, x in heads:
        d.text((x * S, 276 * S), lab.upper(), font=f(bold, 13), fill="#8A94A3")
    rows = (("Cedar Mill Hardware LLC", "DSCR at least 1.25x", "1.41x", "OK", "#2E7D4F", "#E3F3E8"),
            ("Larkspur Dental Group", "Leverage at most 3.0x", "2.8x", "OK", "#2E7D4F", "#E3F3E8"),
            ("Northgate Freight Co.", "DSCR at least 1.20x", "1.22x", "Watch", "#B7791F", "#FBF0D9"),
            ("Tidewater Marine Supply", "Current ratio at least 1.5", "1.31", "Breach", "#B3261E", "#FBE4E1"),
            ("Pinecrest Bakery Inc.", "Leverage at most 3.5x", "3.1x", "OK", "#2E7D4F", "#E3F3E8"),
            ("Quarry Lane Properties", "DSCR at least 1.15x", "1.08x", "Breach", "#B3261E", "#FBE4E1"))
    for i, (b_, c_, a_, s_, col, bg) in enumerate(rows):
        y = 310 + i * 62
        d.line([284 * S, (y - 10) * S, 1088 * S, (y - 10) * S], fill="#E6EAF0", width=S)
        d.text((284 * S, y * S), b_, font=f(bold, 16), fill="#1B2A41")
        d.text((560 * S, y * S), c_, font=f(reg, 16), fill="#3D4757")
        d.text((760 * S, y * S), a_, font=f(reg, 16), fill="#3D4757")
        d.rounded_rectangle([900 * S, (y - 4) * S, 996 * S, (y + 26) * S], radius=15 * S, fill=bg)
        d.text((918 * S, (y + 1) * S), s_, font=f(bold, 15), fill=col)
    im.save(ASSETS / "screenshot.png")
    print("wrote", ASSETS / "screenshot.png")


def make_logos(fonts_dir: Path | None) -> None:
    for name, mark, word, wave in (("logo-harbor.png", "#14457A", "#0B1F3A", "#F2A93B"), ("logo-harbor-light.png", "#F2A93B", "#FFFFFF", "#0B1F3A")):
        S, hh = 4, 64
        ft = font(fonts_dir, "Lato-Bold.ttf", 30 * S)
        text = "HARBORLINE"
        tw = int(ImageDraw.Draw(Image.new("RGB", (1, 1))).textlength(text, font=ft)) + len(text) * 3 * S
        w = hh * S + 16 * S + tw
        im = Image.new("RGBA", (w, hh * S), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        d.rounded_rectangle([0, 0, hh * S - 1, hh * S - 1], radius=14 * S, fill=mark)
        for k, y in enumerate((26, 40)):
            pts = [(x * S, (y + (5 if (x // 8) % 2 else -5)) * S) for x in range(8, 57, 8)]
            d.line(pts, fill=wave, width=5 * S, joint="curve")
        x = hh * S + 16 * S
        for ch in text:
            d.text((x, hh * S // 2), ch, font=ft, fill=word, anchor="lm")
            x += d.textlength(ch, font=ft) + 3 * S
        im = im.resize((w // S, hh), Image.LANCZOS)
        im.save(ASSETS / name)
        print("wrote", ASSETS / name)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--fonts-dir", type=Path)
    ap.add_argument("--lucide-dir", type=Path)
    ap.add_argument("--only", choices=("icons", "screenshot", "logos"))
    a = ap.parse_args()
    ASSETS.mkdir(exist_ok=True)
    if a.only in (None, "icons"):
        make_icons(a.lucide_dir or lucide_dir())
    if a.only in (None, "screenshot"):
        make_screenshot(a.fonts_dir)
    if a.only in (None, "logos"):
        make_logos(a.fonts_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
