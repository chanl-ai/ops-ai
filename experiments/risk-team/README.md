# Risk team lab

A prototype for a bank's risk team, with a made-up bank (Harborline) and made-up data: the risk screens, the clickable
prototype, the deck, and four generators that turn a spec or data file into decks, letters, workbooks and Word
documents. Nothing in the product imports it. The full page is `docs/background/risk-team-lab.md`.

| Folder | What |
|---|---|
| `pages/screens/` | The risk screens, built from the console's stylesheet; `source/` rebuilds them |
| `pages/prototype/` | The clickable prototype |
| `pages/deck/` | The deck's slides |
| `generators/` | proposal-spec, deck-blocks, deck-html, doc-generation, risk-deck, and the fonts they embed |
| `lab/` | The server staging runs at `/risk-lab`, its Generate jobs and their tests |

## The flag

Off by default: with `OPS_RISK_LAB_USER` or `OPS_RISK_LAB_KEY` unset, every `/risk-lab` request answers 503. Only
Fly staging sets both; production leaves them unset. See "The flag" in `docs/background/risk-team-lab.md`.

## Run it

```sh
npm ci --ignore-scripts                       # playwright-core and dom-to-pptx, from this folder
OPS_RISK_LAB_USER=risk OPS_RISK_LAB_KEY=pick-one CHROMIUM_PATH=/path/to/chromium uv run python -B experiments/risk-team/lab/server.py
open http://127.0.0.1:8790/risk-lab/     # sign in as risk / pick-one
```

Generate needs LibreOffice (Writer, Impress, Calc) on the PATH; the staging image has it.

## Test it

```sh
uv run pytest -q experiments/risk-team/lab/tests
```
