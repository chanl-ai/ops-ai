"""Deck JSON + brand JSON -> native .pptx.

    python build_deck.py deck-sample.json --brand brand-forest.json --out out/sample-forest.pptx --fonts-dir $FONTS

Every problem is collected and printed with the slide and field (exit 2); nothing is written when any slide fails."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import blocks
from blocks import Brand, BuildError, Metrics

HERE = Path(__file__).parent


def build(deck: dict, brand: Brand, deck_dir: Path, fonts_dir: Path | None = None, icon_dir: Path | None = None):
    """Returns (presentation, problems, metrics). Problems are strings; the presentation is incomplete when any exist."""
    metrics = Metrics(brand, fonts_dir)
    prs, layout = blocks.new_presentation(brand, deck.get("title", ""))
    slides = deck.get("slides") or []
    problems: list[str] = []
    if not slides:
        problems.append("deck has no slides")
    for n, d in enumerate(slides, 1):
        try:
            ctx = blocks.add_slide(prs, layout, brand, metrics, d, n, len(slides), deck_dir, icon_dir, d.get("transition", deck.get("transition")))
            metrics.warnings += ctx.warnings
        except BuildError as e:
            problems.append(str(e))
        except KeyError as e:
            problems.append(f"slide {n} ({d.get('block')}): missing field {e}")
    return prs, problems, metrics


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("deck", type=Path)
    ap.add_argument("--brand", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--fonts-dir", type=Path, default=Path(os.environ["DECK_FONTS_DIR"]) if os.environ.get("DECK_FONTS_DIR") else None,
                    help="folder with <Family>-Regular.ttf and -Bold.ttf for both brand fonts; used to measure text (env DECK_FONTS_DIR)")
    ap.add_argument("--icons-dir", type=Path, default=HERE / "assets" / "icons")
    ap.add_argument("--fallback-fonts", action="store_true", help="write the brand's named fallback fonts (Arial / Courier New by default)")
    args = ap.parse_args(argv)

    deck = json.loads(args.deck.read_text())
    brand = Brand(json.loads(args.brand.read_text()), args.brand.parent, fallback_fonts=args.fallback_fonts)
    prs, problems, metrics = build(deck, brand, args.deck.parent, args.fonts_dir, args.icons_dir)
    if problems:
        print(f"{len(problems)} problem(s), nothing written:", file=sys.stderr)
        for p in problems:
            print(f"  {p}", file=sys.stderr)
        return 2
    args.out.parent.mkdir(parents=True, exist_ok=True)
    prs.save(args.out)
    mode = "measured with the brand font files" if metrics.exact else "ESTIMATED text widths (no --fonts-dir): wrap checks are approximate"
    print(f"wrote {args.out} ({len(prs.slides)} slides, brand {brand.name}, {mode})")
    for w in metrics.warnings:
        print(f"  warning (estimated widths, check the render): {w}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
