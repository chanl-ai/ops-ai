"""Side-by-side images: the reference deck's screenshot (left) and our render of the same layout (right), same height.

    python compare.py [--refs out/reference] [--render out/sample-forest-pngs]

Reference screenshots are named ref-<layout>.jpg in the refs folder (see README)."""

from __future__ import annotations

import argparse
from pathlib import Path

from render import compare

HERE = Path(__file__).parent
LAYOUTS = {"cover": 1, "tiles_stats": 3, "list_card": 4, "flow_hub": 5}  # layout -> slide number in deck-sample.json


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--refs", type=Path, default=HERE / "out" / "reference")
    ap.add_argument("--render", type=Path, default=HERE / "out" / "sample-forest-pngs")
    a = ap.parse_args()
    for layout, n in LAYOUTS.items():
        ref = a.refs / f"ref-{layout}.jpg"
        ours = a.render / f"slide-{n:02d}.png"
        out = HERE / "out" / f"compare-{layout}.png"
        compare(ours, ref, out)
        print("wrote", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
