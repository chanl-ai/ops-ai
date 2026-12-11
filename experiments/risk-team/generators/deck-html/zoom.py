"""Side by side crop of one slide region (1920x1080 coordinates), browser left and pptx right, scaled up.
    python -B zoom.py <slide> x0 y0 x1 y1 [scale] [--out out]"""
import sys
from pathlib import Path
from PIL import Image
a = [x for x in sys.argv[1:] if not x.startswith("--")]
out = Path(__file__).parent / (sys.argv[sys.argv.index("--out") + 1] if "--out" in sys.argv else "out")
if "--out" in sys.argv:
    a = [x for x in a if x != sys.argv[sys.argv.index("--out") + 1]]
sid, (x0, y0, x1, y1) = a[0], map(int, a[1:5])
scale = float(a[5]) if len(a) > 5 else 2
box = (x0, y0, x1, y1)
l = Image.open(out / f"browser-{sid}.png").convert("RGB").crop(box)
r = Image.open(out / f"pptx-{sid}.png").convert("RGB").resize((1920, 1080)).crop(box)
w, h = int((x1 - x0) * scale), int((y1 - y0) * scale)
s = Image.new("RGB", (w * 2 + 20, h), (255, 0, 255))
s.paste(l.resize((w, h), Image.LANCZOS), (0, 0))
s.paste(r.resize((w, h), Image.LANCZOS), (w + 20, 0))
dest = out / f"zoom-{sid}.png"
s.save(dest)
print(dest)
