# Deck blocks prototype

Status: prototype, moved into `experiments/risk-team/generators/deck-blocks/` on 2026-12-07. Written by an agent; no product code imports it.

It answers one question: can Ops AI generate a real, editable .pptx that looks as good as a deck built by hand in
Claude's Slides artifact, with a configurable brand and a small library of layouts filled from JSON. Short answer: yes
for the layouts below, with the gaps listed further down. The reference deck's four screenshots and the renders sit side
by side in `out/compare-*.png`.

## What is here

| File | Job |
|---|---|
| `blocks.py` | Brand loader, text measurement, drawing helpers, and nine blocks: `cover`, `stat`, `tiles_stats`, `list_card`, `flow_hub`, `columns`, `media`, `table`, `divider` |
| `build_deck.py` | CLI and `build()`: deck JSON + brand JSON to .pptx. Every problem is listed by slide and field; nothing is written when any exists |
| `brand-forest.json`, `brand-harbor.json` | Two brands. Forest holds the reference deck's tokens; Harbor (navy, amber, other fonts, square corners, a logo) proves the brand is configuration |
| `deck-sample.json` | Nine slides of fictional content for a credit union's commercial lending team |
| `render.py` | .pptx to PDF and per-slide PNGs in the product's converter image, with a font folder mounted |
| `compare.py` | Reference screenshot beside our render, for the four reference layouts |
| `prove.py` | 24 checks, including one that must fail on purpose |
| `make_assets.py`, `icons.py` | Icons (Lucide, drawn with PIL), a stand-in screenshot, a made-up logo |
| `static_public_sans.py` | Cuts static Regular and Bold files out of the variable Public Sans |
| `run_all.sh` | Build both brands, render, compare, prove |
| `out/` | The two decks as .pptx, .pdf and PNGs; `compare-*.png`; `out/fallback/` (see fonts; made by a one-off script, not part of `run_all.sh`); `out/reference/` (the four reference screenshots; they show the reference deck's client name, so keep them out of any commit) |

## Run it

Needs docker with the `ops-ai-converter:dev` image for the PDF step, and the ops-ai venv (python-pptx 1.0.2, Pillow,
pdfplumber). Below, `python` means `ops-ai/.venv/bin/python`; `run_all.sh` uses it by default.

1. Get the fonts into a folder of your choice (all OFL). Public Sans is only published as a variable font, so cut the
   two static files with fontTools (`pip install fonttools`):

        B=https://raw.githubusercontent.com/google/fonts/main/ofl
        curl -LO $B/ibmplexmono/IBMPlexMono-Regular.ttf ; curl -LO $B/ibmplexmono/IBMPlexMono-Bold.ttf
        curl -LO $B/lato/Lato-Regular.ttf ; curl -LO $B/lato/Lato-Bold.ttf
        curl -LO $B/firamono/FiraMono-Regular.ttf ; curl -LO $B/firamono/FiraMono-Bold.ttf
        curl -L -o 'PublicSans[wght].ttf' "$B/publicsans/PublicSans%5Bwght%5D.ttf"
        python3 static_public_sans.py 'PublicSans[wght].ttf'

   File names must be `<Family without spaces>-Regular.ttf` and `-Bold.ttf`; the build reads them to measure text.
2. `python make_assets.py --fonts-dir $FONTS` (once; needs `lucide-react` under `ops-ai/node_modules`).
3. `DECK_FONTS_DIR=$FONTS ./run_all.sh`

Without `DECK_FONTS_DIR` (or without `assets/icons`, which falls back to one-letter badges) the build still works: text
widths are estimated, fit failures become warnings, and the output line says so. Run once with both missing; the render of
that build looked fine, but an estimate cannot prove a fit, so give real fonts for anything you ship.

## Use it

    python build_deck.py deck.json --brand brand-forest.json --out deck.pptx --fonts-dir $FONTS
    python render.py deck.pptx --fonts-dir $FONTS        # PDF and PNGs beside it

A person edits `deck.json` (one object per slide: `block` plus that block's fields, optional `footer` and `notes`) and
picks a brand file. Ops AI would call `build_deck.build(deck, Brand(...), deck_dir, fonts_dir)` from a worker and get
`(presentation, problems, metrics)`. A problem reads `slide 9 (media) media note: wraps to 2 lines (max 1) at 24px in 446px`, which
a model can act on. The deck JSON is what an agent would write; the brand JSON would be one per workspace.

Brand file fields: `colors` (nine required: `dark panel accent brand page card border text muted`; optional
`on_dark on_dark_muted on_dark_dim dark_border accent_deep tint frame on_brand on_accent alert warn`, derived from the nine
when absent, and Harbor leaves most out), `fonts.text` and `fonts.mono` with a named `_fallback` each, `radius`,
`footer.text`, `footer.page_number`, optional `logo` and `logo_on_dark`. Blocks read only these tokens; `prove.py` fails
if a hex colour appears inside a block.

Block fields: see the function docstrings and `deck-sample.json`. Block builders each take `(c, d)`: `c` carries the slide,
the brand and the text metrics.

## What is native and what is not

| Native and editable | Not native |
|---|---|
| Text boxes (title is the real title placeholder, so outline view and accessibility see it), rounded rectangles, ellipses (the dot chart), straight lines, arrow shapes, a dashed outline, a table with explicit fills and borders, a live slide-number field, slide background, speaker notes, fade transition, theme fonts and colours set to the brand | Icons (PNG pictures recoloured per brand), the media picture, the logo |

Verified in the LibreOffice render: both brand fonts reach the PDF (`IBMPlexMono`, `PublicSans`; Harbor shows `FiraMono`,
`Lato`); page numbers are computed (the cached text was blanked and slides still printed 1 to 9); no text sits at the
slide edge; nothing overflows its card in the 18 PNGs, which were looked at over several fix rounds. Text is measured with the real font files and the build refuses text that does not
fit, naming the slide and field.

## Gaps against the reference deck

| Item | State |
|---|---|
| Fonts | Public Sans and IBM Plex Mono are not on most machines and python-pptx cannot embed fonts. Each run names the brand font plus a fixed- or variable-pitch hint, and `--fallback-fonts` writes Arial and Courier New instead. Rendered both ways (`out/fallback/`): no overflow, mono text stays mono, widths shift slightly. A much wider substitute would overflow, because boxes are fixed |
| Icons | Lucide icons as small PNGs, not line shapes. A real source for editable icons is the Lucide SVG set: `lucide-react` is already installed under `ops-ai/node_modules/.pnpm/lucide-react@*/node_modules/lucide-react/dist/esm/icons/*.mjs` (ISC licence). PowerPoint 2016+ accepts an SVG with a PNG fallback; python-pptx has no call for it, so it would be written as XML |
| Shadows | None drawn; the reference cards show none in the screenshots. Theme shadows are switched off on every shape |
| Animations | Only the per-slide fade (`"transition": "fade"`). No build animations; the reference has none visible |
| Video | The reference embeds clips with a poster frame. The `media` block places a picture only. python-pptx has `add_movie` for a clip with a poster frame; not wired in, not tested (no mp4 here) |
| Opacity | CSS opacity is blended into solid colours, so it looks the same everywhere and is not adjustable by transparency |
| Editing after the fact | Text boxes have autofit off and fixed size. Adding words in PowerPoint overflows the card; nothing reflows, and cards are not grouped, so moving a card means moving its text too. Table rows do grow. The guarantee is at build time (the fit check), not after hand edits |
| Line spacing | Exact spacing in points with a baseline nudge computed from the font's metrics. Right in LibreOffice; PowerPoint's first-baseline placement under exact spacing is not verified |
| Bullets | Native bullets. LibreOffice draws them in OpenSymbol; PowerPoint uses the text font |
| Layouts not built | The reference stylesheet has more layouts (step cards, reuse tiles, ask cards, setup grid, source list). Nine blocks cover the four compared layouts plus five more |

## Choice for the library

Recommended: this python-pptx blocks library. The content arrives as JSON from an agent or workflow, the layout set is
small and fixed, and `ops_ingest` already pins python-pptx (`ops-ai/packages/ops_ingest/pyproject.toml:10-11`), so the
documents service gains no Node or browser runtime. The cost showed up as hand-measuring text: every box height comes
from font files, which is why the fit check exists. html2pptx through a browser would let layouts be written as HTML and
CSS, which is how the reference deck is built, and the browser would do the measuring; it needs Chromium and Node in the
converter service and was not tried here. PptxGenJS has the same measure-by-hand problem as python-pptx in a Node
runtime, so it adds a runtime without removing work. Revisit html2pptx if people start asking for free-form slides.

## Fictional content

All names, figures and quotes in `deck-sample.json` are made up. The stand-in screenshot and logo are drawn by
`make_assets.py`.
