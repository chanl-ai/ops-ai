"""Word-level drift between the browser render (dom-words.json) and the LibreOffice PDF of the pptx: for every word, the
shift of its left edge and vertical centre in 1920x1080 px. Groups by the element's CSS class so a systematic offset
(for example pill text) stands out.
    python3 -B drift.py [--out out]"""
import json
import statistics as st
import sys
from collections import defaultdict
from pathlib import Path

import pdfplumber

HERE = Path(__file__).parent
out = HERE / (sys.argv[sys.argv.index("--out") + 1] if "--out" in sys.argv else "out")
ORDER = ["cover", "gap", "capabilities", "platform", "a-chat"]
dom = json.loads((out / "dom-words.json").read_text())
allb = defaultdict(list)
with pdfplumber.open(out / "deck.pdf") as pdf:
    for i, sid in enumerate(ORDER):
        pw = [dict(w=w["text"], x=w["x0"] * 2, cy=(w["top"] + w["bottom"]) * 1.0, used=False) for w in pdf.pages[i].extract_words(keep_blank_chars=False)]
        dys, dxs, missing = [], [], []
        for d in dom[sid]:
            cands = [p for p in pw if not p["used"] and p["w"] == d["w"]]
            if not cands:
                missing.append(d["w"]); continue
            cy = (d["y"] + d["b"]) / 2
            p = min(cands, key=lambda p: abs(p["cy"] - cy) + abs(p["x"] - d["x"]))
            p["used"] = True
            dys.append(p["cy"] - cy); dxs.append(p["x"] - d["x"])
            allb[d["cls"]].append((p["cy"] - cy, p["x"] - d["x"]))
        # strip the constant font-metric offset by comparing with the slide median
        print(f"{sid:13s} words {len(dom[sid])} matched {len(dys)} | dy median {st.median(dys):+.1f}px (max {max(dys, key=abs):+.1f}) | dx median {st.median(dxs):+.1f}px (max {max(dxs, key=abs):+.1f}) | unmatched {missing[:6]}")
print("\nper CSS class (n, median dy, median dx), sorted by |dy|:")
rows = sorted(allb.items(), key=lambda kv: -abs(st.median(v[0] for v in kv[1])))
for cls, v in rows:
    print(f"  {cls or '(bare)':10s} n={len(v):3d} dy {st.median(x[0] for x in v):+5.1f}  dx {st.median(x[1] for x in v):+5.1f}")
