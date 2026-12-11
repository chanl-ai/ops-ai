"""Lucide icons (ISC licence) as PNG alpha masks, rasterised with PIL alone.

Lucide ships each icon as a list of SVG elements inside `lucide-react/dist/esm/icons/<name>.mjs`. This reads that list,
flattens every path (lines, curves, arcs) into polylines and strokes them with round caps and joins, the way the
24x24, 2 px stroke icons are drawn. No SVG rasteriser is needed, so no container call is involved.
"""

from __future__ import annotations

import math
import re
from pathlib import Path

from PIL import Image, ImageDraw

NUM = r"-?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?"


def read_node(src: Path, name: str) -> list[tuple[str, dict[str, str]]]:
    text = (src / f"{name}.mjs").read_text()
    alias = re.search(r"export \{ default \} from '\./([\w-]+)\.mjs'", text)
    if alias:  # renamed icons re-export the current file
        return read_node(src, alias.group(1))
    node = text.split("node: [", 1)[1].split("\n  ]\n};", 1)[0]
    out = []
    # prettier wraps long elements over several lines, so the pattern spans newlines
    for tag, attrs in re.findall(r'\[\s*"(\w+)",\s*\{(.*?)\}\s*\]', node, re.DOTALL):
        out.append((tag, dict(re.findall(r'(\w+): "([^"]*)"', attrs))))
    return out


def arc_points(x1, y1, rx, ry, phi_deg, fa, fs, x2, y2) -> list[tuple[float, float]]:
    """SVG elliptical arc (endpoint form) as points; the standard endpoint-to-centre conversion."""
    if rx == 0 or ry == 0 or (x1 == x2 and y1 == y2):
        return [(x2, y2)]
    phi = math.radians(phi_deg)
    cp, sp = math.cos(phi), math.sin(phi)
    dx, dy = (x1 - x2) / 2, (y1 - y2) / 2
    x1p, y1p = cp * dx + sp * dy, -sp * dx + cp * dy
    rx, ry = abs(rx), abs(ry)
    lam = x1p**2 / rx**2 + y1p**2 / ry**2
    if lam > 1:
        s = math.sqrt(lam)
        rx, ry = rx * s, ry * s
    num = rx**2 * ry**2 - rx**2 * y1p**2 - ry**2 * x1p**2
    den = rx**2 * y1p**2 + ry**2 * x1p**2
    co = math.sqrt(max(0.0, num / den)) * (-1 if fa == fs else 1)
    cxp, cyp = co * rx * y1p / ry, -co * ry * x1p / rx
    cx, cy = cp * cxp - sp * cyp + (x1 + x2) / 2, sp * cxp + cp * cyp + (y1 + y2) / 2

    def ang(ux, uy, vx, vy):
        return math.atan2(ux * vy - uy * vx, ux * vx + uy * vy)

    th1 = ang(1, 0, (x1p - cxp) / rx, (y1p - cyp) / ry)
    dth = ang((x1p - cxp) / rx, (y1p - cyp) / ry, (-x1p - cxp) / rx, (-y1p - cyp) / ry)
    if not fs and dth > 0:
        dth -= 2 * math.pi
    elif fs and dth < 0:
        dth += 2 * math.pi
    n = max(8, int(abs(dth) / (math.pi / 40)))
    pts = []
    for i in range(1, n + 1):
        t = th1 + dth * i / n
        pts.append((cp * rx * math.cos(t) - sp * ry * math.sin(t) + cx, sp * rx * math.cos(t) + cp * ry * math.sin(t) + cy))
    return pts


def bezier(p0, p1, p2, p3, n=24):
    out = []
    for i in range(1, n + 1):
        t = i / n
        u = 1 - t
        out.append((u**3 * p0[0] + 3 * u * u * t * p1[0] + 3 * u * t * t * p2[0] + t**3 * p3[0],
                    u**3 * p0[1] + 3 * u * u * t * p1[1] + 3 * u * t * t * p2[1] + t**3 * p3[1]))  # fmt: skip
    return out


def flatten(d: str) -> list[list[tuple[float, float]]]:
    """Path data to a list of polylines (closed paths repeat their first point). Arc flags may be written without
    separators ("a1.5 1.5 0 00-2.4 -1.5"), so numbers and flags are read by a scanner rather than split on spaces."""
    num_re = re.compile(NUM)
    pos = 0
    x = y = sx = sy = 0.0
    lastc = None  # last cubic/quad control point, for S and T
    subs: list[list[tuple[float, float]]] = []
    cur: list[tuple[float, float]] = []

    def skip():
        nonlocal pos
        while pos < len(d) and d[pos] in " ,\t\r\n":
            pos += 1

    def num() -> float:
        nonlocal pos
        skip()
        m = num_re.match(d, pos)
        if not m:
            raise ValueError(f"number expected at {pos} in {d!r}")
        pos = m.end()
        return float(m.group())

    def flag() -> int:
        nonlocal pos
        skip()
        ch = d[pos]
        pos += 1
        return int(ch)

    cmd = ""
    while True:
        skip()
        if pos >= len(d):
            break
        if d[pos].isalpha():
            cmd = d[pos]
            pos += 1
            if cmd in "Zz":
                if cur:
                    cur.append((sx, sy))
                    subs.append(cur)
                cur, x, y, lastc = [], sx, sy, None
                continue
        rel = cmd.islower()
        c = cmd.upper()
        if c == "M":
            nx, ny = num(), num()
            x, y = (x + nx, y + ny) if rel else (nx, ny)
            if cur:
                subs.append(cur)
            cur, sx, sy, lastc = [(x, y)], x, y, None
            cmd = "l" if rel else "L"  # extra pairs after M are implicit lineto
            continue
        if not cur:
            cur = [(x, y)]
        if c == "L":
            nx, ny = num(), num()
            x, y = (x + nx, y + ny) if rel else (nx, ny)
            cur.append((x, y))
            lastc = None
        elif c == "H":
            v = num()
            x = x + v if rel else v
            cur.append((x, y))
            lastc = None
        elif c == "V":
            v = num()
            y = y + v if rel else v
            cur.append((x, y))
            lastc = None
        elif c == "C":
            a = [num() for _ in range(6)]
            if rel:
                a = [a[0] + x, a[1] + y, a[2] + x, a[3] + y, a[4] + x, a[5] + y]
            cur += bezier((x, y), (a[0], a[1]), (a[2], a[3]), (a[4], a[5]))
            lastc, (x, y) = (a[2], a[3]), (a[4], a[5])
        elif c == "S":
            a = [num() for _ in range(4)]
            if rel:
                a = [a[0] + x, a[1] + y, a[2] + x, a[3] + y]
            c1 = (2 * x - lastc[0], 2 * y - lastc[1]) if lastc else (x, y)
            cur += bezier((x, y), c1, (a[0], a[1]), (a[2], a[3]))
            lastc, (x, y) = (a[0], a[1]), (a[2], a[3])
        elif c in "QT":
            if c == "Q":
                a = [num() for _ in range(4)]
                if rel:
                    a = [a[0] + x, a[1] + y, a[2] + x, a[3] + y]
                q, end = (a[0], a[1]), (a[2], a[3])
            else:
                a = [num(), num()]
                end = (a[0] + x, a[1] + y) if rel else (a[0], a[1])
                q = (2 * x - lastc[0], 2 * y - lastc[1]) if lastc else (x, y)
            c1 = (x + 2 / 3 * (q[0] - x), y + 2 / 3 * (q[1] - y))
            c2 = (end[0] + 2 / 3 * (q[0] - end[0]), end[1] + 2 / 3 * (q[1] - end[1]))
            cur += bezier((x, y), c1, c2, end)
            lastc, (x, y) = q, end
        elif c == "A":
            rx, ry, phi = num(), num(), num()
            fa, fs = flag(), flag()
            nx, ny = num(), num()
            if rel:
                nx, ny = nx + x, ny + y
            cur += arc_points(x, y, rx, ry, phi, fa, fs, nx, ny)
            x, y, lastc = nx, ny, None
        else:
            raise ValueError(f"unsupported path command {cmd}")
    if cur:
        subs.append(cur)
    return subs


def element_polylines(tag: str, a: dict[str, str]) -> list[list[tuple[float, float]]]:
    f = lambda k, default=0.0: float(a.get(k, default))  # noqa: E731
    if tag == "path":
        return flatten(a["d"])
    if tag == "line":
        return [[(f("x1"), f("y1")), (f("x2"), f("y2"))]]
    if tag in ("polyline", "polygon"):
        nums = [float(v) for v in re.findall(NUM, a["points"])]
        pts = list(zip(nums[0::2], nums[1::2]))
        return [pts + ([pts[0]] if tag == "polygon" else [])]
    if tag in ("circle", "ellipse"):
        cx, cy = f("cx"), f("cy")
        rx = f("rx") if tag == "ellipse" else f("r")
        ry = f("ry") if tag == "ellipse" else f("r")
        return [[(cx + rx * math.cos(t * math.pi / 90), cy + ry * math.sin(t * math.pi / 90)) for t in range(181)]]
    if tag == "rect":
        x, y, w, h = f("x"), f("y"), f("width"), f("height")
        rx = f("rx", a.get("ry", 0) or 0)
        ry = f("ry", rx)
        rx, ry = min(rx or ry, w / 2), min(ry or rx, h / 2)
        if not rx:
            return [[(x, y), (x + w, y), (x + w, y + h), (x, y + h), (x, y)]]
        pts = [(x + rx, y), (x + w - rx, y)]
        pts += arc_points(x + w - rx, y, rx, ry, 0, 0, 1, x + w, y + ry) + [(x + w, y + h - ry)]
        pts += arc_points(x + w, y + h - ry, rx, ry, 0, 0, 1, x + w - rx, y + h) + [(x + rx, y + h)]
        pts += arc_points(x + rx, y + h, rx, ry, 0, 0, 1, x, y + h - ry) + [(x, y + ry)]
        pts += arc_points(x, y + ry, rx, ry, 0, 0, 1, x + rx, y)
        return [pts]
    raise ValueError(f"unsupported element {tag}")


def render_mask(src: Path, name: str, size: int = 256, stroke: float = 2.0, ss: int = 4) -> Image.Image:
    """RGBA, black with the icon as alpha, `size` px square."""
    big = size * ss
    k = big / 24
    img = Image.new("L", (big, big), 0)
    d = ImageDraw.Draw(img)
    w = max(1, round(stroke * k))
    r = w / 2
    for tag, attrs in read_node(src, name):
        for poly in element_polylines(tag, attrs):
            pts = [(px * k, py * k) for px, py in poly]
            if len(pts) > 1:
                d.line(pts, fill=255, width=w, joint="curve")
            for px, py in (pts if len(pts) < 3 else [pts[0], pts[-1]]):  # round caps (and a dot for a zero-length stroke)
                d.ellipse([px - r, py - r, px + r, py + r], fill=255)
    alpha = img.resize((size, size), Image.LANCZOS)
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.putalpha(alpha)
    return out
