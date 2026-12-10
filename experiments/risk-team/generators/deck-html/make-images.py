"""Generates the placeholder PNGs the slides use (icons and screen mocks). Run once:
    python3 make-images.py"""

from pathlib import Path

from PIL import Image, ImageDraw

OUT = Path(__file__).parent / "slides" / "img"
OUT.mkdir(parents=True, exist_ok=True)
GREEN, DARK, PALE, LINE = (0, 96, 42), (14, 35, 24), (227, 242, 230), (215, 224, 217)


def icon(name: str, shape: str) -> None:
    s = 144
    im = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    if shape == "doc":
        d.rounded_rectangle((34, 20, 110, 124), 10, outline=GREEN, width=10)
        for y in (54, 78, 102):
            d.line((50, y, 94, y), fill=GREEN, width=8)
    elif shape == "vault":
        d.rounded_rectangle((20, 30, 124, 114), 12, outline=GREEN, width=10)
        d.ellipse((52, 50, 92, 94), outline=GREEN, width=10)
    elif shape == "memo":
        d.rounded_rectangle((26, 26, 118, 118), 10, outline=GREEN, width=10)
        d.line((46, 98, 70, 66, 90, 82, 108, 48), fill=GREEN, width=9)
    else:
        d.ellipse((24, 24, 120, 120), outline=GREEN, width=10)
        d.line((72, 72, 72, 40), fill=GREEN, width=9)
        d.line((72, 72, 98, 86), fill=GREEN, width=9)
    im.save(OUT / f"{name}.png")


def screen(name: str, w: int, h: int, seed: int) -> None:
    im = Image.new("RGB", (w, h), (245, 247, 244))
    d = ImageDraw.Draw(im)
    d.rectangle((0, 0, w, int(h * 0.09)), fill=DARK)
    d.rectangle((0, int(h * 0.09), int(w * 0.18), h), fill=(31, 58, 44))
    x0, y0 = int(w * 0.22), int(h * 0.15)
    cw = int((w * 0.74 - 2 * 16) / 3)
    for i in range(3):
        x = x0 + i * (cw + 16)
        d.rounded_rectangle((x, y0, x + cw, y0 + int(h * 0.22)), 10, fill=(255, 255, 255), outline=LINE)
        d.rectangle((x + 14, y0 + 16, x + 14 + 40 + 20 * ((i + seed) % 3), y0 + 28), fill=GREEN)
    y = y0 + int(h * 0.3)
    for r in range(6):
        d.rounded_rectangle((x0, y, x0 + int(w * 0.74), y + int(h * 0.075)), 6, fill=(255, 255, 255) if r % 2 else PALE)
        d.rectangle((x0 + 14, y + 12, x0 + 14 + 90 + 30 * ((r + seed) % 4), y + 22), fill=(76, 90, 82))
        y += int(h * 0.095)
    im.save(OUT / f"{name}.png")


icon("i-intake", "doc")
icon("i-vault", "vault")
icon("i-memo", "memo")
icon("i-rates", "clock")
screen("clip-1", 960, 600, 1)
screen("clip-2", 960, 600, 2)
screen("chat", 2304, 1440, 0)
print("wrote", sorted(p.name for p in OUT.glob("*.png")))
