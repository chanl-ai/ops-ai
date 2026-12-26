# deck-html: HTML slides to an editable .pptx (prototype)

Status: prototype, moved into `experiments/risk-team/generators/deck-html/` on 2026-12-07. Written by an agent; no product code imports it.

All text is fictional (Harborline Credit Union, commercial lending). `deck.css` is a byte-identical copy of the reference.

## Files

| File | Job |
|---|---|
| `deck.css` | The reference stylesheet, unchanged |
| `runtime.css` | What the artifact runtime supplies: 1920x1080 sections, margin resets, hides `aside`, no CSS-counter page number, `.x-ellipse` for `<x-shape kind="ellipse">` |
| `converter-fixes.css` | The only converter-specific CSS (two rules, each commented) |
| `slides/*.html` | Five ported slides: cover, gap, capabilities, platform, a-chat |
| `build.mjs` | Serves the folder, renders PNGs with Playwright's Chromium, runs `dom-to-pptx` in the page, writes `out/deck.pptx` |
| `compare.py` | LibreOffice 7.4 (`ops-ai-converter:dev`) renders the pptx; writes `out/compare-<slide>.png` (browser left, pptx right) |
| `inspect_pptx.py`, `drift.py`, `edit_test.py`, `zoom.py` | python-pptx counts, word-position drift, edit-in-PowerPoint test, crops |
| `out/baseline/` | Export with no fixes. `out/` is the export with fixes |

## Run

Needs: node, docker running with `ops-ai-converter:dev`, the ops-ai checkout (Playwright and its Chromium), and a scratch
folder holding `pkg/node_modules/dom-to-pptx` (`npm install --ignore-scripts --save-exact dom-to-pptx@2.1.3`) and
`fonts/static/` (static Public Sans Regular, Bold, Italic cut from the Google Fonts variable file with fontTools, plus
IBM Plex Mono Regular and Bold; all OFL). dom-to-pptx and playwright-core come from `experiments/risk-team/package.json`; the fonts from `generators/fonts/html/`.

    node build.mjs --out out/baseline --fixes off
    node build.mjs --out out --fixes on
    python3 -B compare.py --out out
    python3 -B inspect_pptx.py --out out

## What had to change for the converter

1. Static font files. LibreOffice 7.4 reads a variable font at its default instance (Public Sans came out Thin).
2. `white-space: pre-wrap` on text elements (`converter-fixes.css`). Without it the converter writes Chromium's line breaks as hard `<a:br/>` and `wrap="none"`.
3. One-line text gets `white-space: nowrap` (prepass in `build.mjs`). With wrapping on, shrink-wrapped labels wrap ("In / concept") when LibreOffice measures a fraction of a pixel wider.
4. A one-sided `border-top` on a container becomes a full-size transparent picture; a 1px `::before` strip exports as a rectangle (`converter-fixes.css`).
5. Markup, not CSS: text directly inside a rounded pill lands 4-5 px right and low (preset text rectangle inset of 0.29 x radius). Put the text in a block child (`<div class="cpin"><p>..</p></div>`).

## Known gaps (judged in LibreOffice 7.4 only; PowerPoint was not available)

- Page number is plain text per slide, not a slide-number field.
- File properties say "PptxGenJS Presentation" for title and author.
- Text boxes are absolutely positioned: a longer edit reflows inside its own box but does not push the boxes below it (`out/edit-test.png`).
- The big display number sits about 12 px high, titles 3-4 px high; dashed borders use longer dashes and are drawn centred on the edge rather than inside it.
