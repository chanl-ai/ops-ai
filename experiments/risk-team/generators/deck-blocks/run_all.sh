#!/usr/bin/env bash
# Build the sample deck with both brands, render PDF + PNGs, make the comparison images, run the proof.
#   ./run_all.sh            (DECK_FONTS_DIR defaults to ../fonts/blocks-container)
# The font folder needs PublicSans, IBMPlexMono, Lato and FiraMono as <Family>-Regular.ttf / -Bold.ttf (see README).
set -euo pipefail
cd "$(dirname "$0")"
PY="${PY:-python3}"
export DECK_FONTS_DIR="${DECK_FONTS_DIR:-$(cd ../fonts/blocks-container && pwd)}"

for brand in forest harbor; do
  "$PY" -B build_deck.py deck-sample.json --brand "brand-$brand.json" --out "out/sample-$brand.pptx"
done
"$PY" -B render.py out/sample-forest.pptx out/sample-harbor.pptx
[ -d out/reference ] && "$PY" -B compare.py
"$PY" -B prove.py
