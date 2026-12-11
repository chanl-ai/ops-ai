# Deck html

Converts HTML slides (one section per slide, one deck.css) to an editable .pptx with dom-to-pptx 2.1.3. A prototype in the risk team lab; no product code imports it.

Full write-up: [docs/background/risk-team-lab/deck-html.md](../../../../docs/background/risk-team-lab/deck-html.md).

Run from this folder:

    (cd ../.. && npm ci)     # dom-to-pptx and playwright-core, pinned in experiments/risk-team/package.json
    node build.mjs --out out
