# proposal-spec

Status: prototype, moved into `experiments/risk-team/generators/proposal-spec/` on 2026-12-07. Written by an agent; no product code imports it.

One small YAML file describes a loan proposal for a fictional borrower (Cedar Mill Hardware LLC) and a fictional credit union (Harborline). The tool turns that file into an HTML preview, a PDF, a PowerPoint deck, a Word letter and an Excel workbook. The brand is a setting (`forest` or `harbor`), numbers come from `data/customer.json`, and clause text comes from `data/policy.yaml`. A wrong spec fails with a message that names the block, the field and what to write instead.

## Run it

Needs the Ops AI Python venv, Node with Playwright (for the PDF), and Docker with `ops-ai-converter:dev` (LibreOffice for deck, letter and workbook PDFs). The workbook check also needs Calc, which that image lacks: `make calc-image` builds a throwaway image with it.

| Do | Command | Writes |
|---|---|---|
| Validate | `make validate` | nothing; prints errors, or `0 error(s) ... valid` |
| Preview | `make preview` (add `BRAND=harbor`) | `out/<brand>/proposal.html` |
| Export everything | `make export` or `make export-both` | `out/<brand>/`: html, pdf, deck, letter, workbook, each with a PDF and page PNGs |
| See the five wrong specs | `make errors` | nothing; prints each message |
| Prove it | `make prove` (`make prove-quick` skips rendering) | 39 checks, ends `39 of 39 checks pass` |

`FONTS=<folder>` points at the brand fonts (`<Family>-Regular.ttf` and `-Bold.ttf`; Public Sans, IBM Plex Mono, Lato, Fira Mono, all OFL). The Makefile default is a temporary session folder that will not exist later, so pass your own. Without fonts the HTML falls back to system fonts and the exports are not representative.

## The spec

A spec has a header, a data section and a list of blocks. A block has a `type` and the fields that type allows. Values can hold `{{ path | filter }}` (filters: `money`, `percent`, `date`, `words`, `ratio`), a block or row can carry `when:` and `repeat:`/`as:`, and a `clause` block cites a policy clause id. The block table is in `blockdefs.py`; the JSON Schema (`schema/proposal.schema.json`), the field tables in `ai-prompt.txt` and the output matrix below are all generated from it.

```yaml
spec: proposal/1
brand: forest
data: {customer: data/customer.json, policy: data/policy.yaml}
outputs: [deck, letter, workbook]
blocks:
  - type: cover
    title: "{{ facility.amount | money }} term loan"
    items: ["{{ facility.term_months }} months", "{{ facility.rate | percent }} fixed"]
  - type: stat
    title: Monthly payment
    figure: "{{ calc.payment | money }}"
  - type: clause
    clause: collateral.standard        # text and "Policy: ... section 7.2" come from policy.yaml
```

Full golden file: `proposal.yaml` (14 blocks, 113 lines). `calc.*` values (payment, schedule, ratios, covenant tests) are computed once in `calc.py` with Decimal and fixed rounding, so the printed payment and the workbook's `PMT` formula agree to the cent.

### Which blocks reach which output

| Block | PDF/HTML | Deck | Letter | Workbook |
|---|---|---|---|---|
| `cover` | yes | yes | yes | - |
| `text` | yes | - | yes | - |
| `stat` | yes | yes | - | - |
| `terms` | yes | yes | yes | yes |
| `schedule` | yes | yes | - | yes |
| `covenants` | yes | yes | yes | yes |
| `table` | yes | yes | yes | yes |
| `clause` | yes | - | yes | - |
| `flow` | yes | yes | - | - |
| `signoff` | yes | - | yes | - |

`schedule` and `covenants` look different per output on purpose: the deck, letter and PDF show 5 yearly rows and result chips; the workbook has all 60 monthly rows as formulas and an `IF` pass/fail per covenant.

## Finding: one spec or three

One spec works, as long as blocks name meaning (a facility table, a covenant test, a clause) and each output decides how to draw it. It stops working if a block describes layout. What did not fit one-to-one:

- Length limits belong to the deck (a title is 70 characters, a chip 24). They are checked only when `deck` is in `outputs`; then they apply to the text in every output, because one spec has one text. The validator checks the filled-in text and names the block.
- The deck library needed two extra layouts, `steps` and `figure`; its `stat` could not fit `$4,979.84` at its set width.
- A block that has no sensible form in an output is left out of it (matrix above). The validator rejects `outputs: [workbook]` when no block renders there.
- The workbook adds rules the other outputs do not have: a named cell must hold one number (`TermMonths` cannot hold "60 months"), and names cannot clash with the reserved list in `workbook_names.py`. These surfaced only when the workbook renderer was written, so every output needs a renderer written against the same spec before the spec is declared stable.
- Clauses are the one thing three outputs would have duplicated: the policy text is written once in `policy.yaml` and cited in the HTML, PDF and letter.

## The five wrong specs

`make errors` prints these. Messages are shortened here; the files are in `bad/`.

| File | What is wrong | Message |
|---|---|---|
| `1-unquoted-braces.yaml` | `title: {{ facility.amount \| money }} term loan` | `spec line 9: value starts with {{ but is not in quotes (YAML reads that as a mapping); write: title: "{{ facility.amount \| money }} term loan"` |
| `2-block-types-and-fields.yaml` | `type: tabel`, `heading:` on a stat, no `figure`, 89-character title, one `terms` row, `rows` as text | `block 3 (tabel) line 13: type: tabel is not a block type; did you mean table?` and `block 2 (stat) line 11: unknown field heading; did you mean title?` and `block 2 (stat) line 10: missing figure (The number, already formatted); write: figure: "{{ calc.payment \| money }}"` |
| `3-data-references.yaml` | `loan.amount`, `facility.rate_pct`, `borrower.name \| money`, `guarantor.name` when none, `{{ borrower }}` | `block 2 (terms) line 18: rows[2].value: references facility.rate_pct which is missing; did you mean facility.rate?; available: facility.rate, ...` and `... guarantor is empty (null) in the data ...; add when: guarantor to this block or row` |
| `4-clauses-when-repeat.yaml` | `clause: collateral.std`, `when: guarantr`, `repeat` without `as`, repeat over an object, `workbook` with no workbook block | `block 2 (clause) line 11: collateral.std is not in the policy file; did you mean collateral.standard? Available: ...` and `spec line 6: outputs: workbook is requested but no block renders in it; add one of: terms, schedule, covenants, table` |
| `5-top-level.yaml` | `proposal/2`, brand `forrest`, `policy.yml`, output `powerpoint` | `brand: forrest is not a brand; did you mean forest? Brands: forest, harbor` and `data.policy: ../data/policy.yml does not exist ...; did you mean ../data/policy.yaml?` |

Messages are built in three passes: YAML parse with line numbers (and duplicate keys refused), one JSON Schema per block type chosen by `type`, then a pass over data paths, clause ids, filters, fit limits and Excel names. A failing `when` or `repeat` does not cascade into its block's other fields.

## Test of whether an AI can write it

`ai-prompt.txt` (generated: rules, field tables, data paths, policy clause ids, two worked examples) plus the task "proposal for Cedar Mill Hardware, $250,000 term loan, 60 months, three covenants, include the standard collateral clause".

| Attempt | File | Result |
|---|---|---|
| 1, written without opening any renderer | `attempt-1.yaml` | 5 messages for 4 mistakes at the time (unquoted `{{` in a title; `calc.monthly_payment` instead of `calc.payment`; filter `currency` instead of `money`; `closing:` instead of `text:` on `signoff`, which gave two messages). Today it shows 5 errors because the Excel-name rule (below) was added afterwards and also catches this file's `TermMonths` row. |
| 2, only following the fixed messages | `attempt-2.yaml` | 0 errors when written; 1 error after the Excel-name rule was added (`TermMonths` on "60 months"). |
| 3, attempt 2 with that one fix | `attempt-3.yaml` | 0 errors. |

Message fixes made between attempts (the YAML was not edited to fit): did-you-mean for paths, filters and fields; the replacement text in the message itself; a rename suggestion suppresses the matching "missing field" error. Captured outputs are in `examples/attempts/`.

Caveats: the same model wrote the schema, the prompt and the attempts, so attempt 1 is not a blind test by someone else; the unquoted `{{` is repaired in memory so the other errors are visible in one run, which a person fixing one error at a time would see over several runs. A second author, ideally a different model, is the honest next test.

## Libraries and licences

| Use | Library | Licence |
|---|---|---|
| YAML, JSON Schema | PyYAML 6.0.3, jsonschema 4.26.0 | MIT |
| Deck | python-pptx 1.0.2 via `../deck-blocks` (read only), Lucide icons | MIT, ISC |
| Letter | python-docx 1.2.0 | MIT |
| Workbook | openpyxl 3.1.5, et_xmlfile | MIT |
| XML, images | lxml 6.1.3, Pillow 13.0.0 | BSD-3-Clause, MIT-CMU (HPND-style) |
| Page PNGs and text checks | pdfplumber 0.11.10, pdfminer.six, pypdfium2 | MIT, MIT, BSD-3 or Apache-2.0 |
| HTML to PDF | Playwright 1.64.1 (Chromium) | Apache-2.0 |
| Deck, letter and workbook to PDF, workbook recalculation | LibreOffice 7.4.7 in Docker (not linked) | MPL-2.0 |
| Fonts | Public Sans, IBM Plex Mono, Lato, Fira Mono | OFL |

## What is not at parity or not tested

- Word, PowerPoint and Excel were never opened; everything was rendered and read back through LibreOffice. The letter's XML property order is checked by `prove.py` because Word rejects out-of-order elements and LibreOffice does not.
- python-pptx and python-docx cannot embed fonts. The deck and letter name the brand font; a machine without it substitutes. The PDF and HTML embed the fonts.
- Page breaks differ by output and were set by looking at LibreOffice's pagination; Word may break pages elsewhere (the letter runs the clause list from page 2 onto page 3).
- openpyxl writes no cached values. `xlsx_cache.py` copies results from a LibreOffice recalculation into the file (381 formula cells) so previews and scripts read numbers; Excel recalculates on open (`fullCalcOnLoad`).
- The product's `ops-ai-converter:dev` image has no Calc and cannot open an `.xlsx`; `Dockerfile.calc` adds `libreoffice-calc`.
- Deck text fit is checked by deck-blocks before saving and by looking at LibreOffice's render, not by PowerPoint.

## What the numbers agree on

`prove.py` reads the payment, rate and coverage ratio back out of the `.pptx` (text frames), the `.docx` (tables and paragraphs) and the recalculated `.xlsx`, and compares them. It then changes the rate in `data/customer.json` from 7.25% to 8.00% and rebuilds: all three move to a payment of 5,069.10. The check is shown red on purpose by pairing the 8.00% deck and letter with the old workbook:

```
rate: deck 0.08, letter 0.08, workbook 0.0725
payment: deck 5069.10, letter 5069.10, workbook 4979.84
```

After the workbook is rebuilt from the same `customer.json` the three agree again.

## Turning this into an Ops AI Files feature

- Storage: keep the spec and its two data files as one "proposal" file set in Files, with the spec as the only editable file; `data/customer.json` comes from the customer record and `data/policy.yaml` from a workspace policy file, referenced by id so a changed policy shows up in the next export.
- Rendering: one service-side job (the converter that already runs LibreOffice) takes a spec id and an output name and returns a file; the renderers are the files in this folder, and the converter image needs `libreoffice-calc` added to open a workbook.
- Skill call: a skill reads `ai-prompt.txt` (regenerated from `blockdefs.py`), writes the YAML, calls `validate` and repeats until it has 0 errors, then calls `export`; the validator's messages are written for that loop.
- Brand: a brand is a small file (colours, fonts, logo, lender name) per workspace; the two here are `forest` and `harbor` in the deck-blocks brand format.
- Versioning and review: each export records the spec version, data versions and the check results from `prove.py`'s consistency group, so a reviewer sees that deck, letter and workbook were built from the same numbers.

## Files

| File | Job |
|---|---|
| `blockdefs.py` | The block definitions; generates the schema, field tables, matrix and hints |
| `loader.py`, `bind.py`, `validate.py` | YAML with line numbers, `{{ }}` resolver, the three validation passes |
| `calc.py`, `common.py` | Loan maths, covenant tests, brand loading and number formats |
| `render_html.py`, `html_to_pdf.mjs`, `render_deck.py`, `render_letter.py`, `render_workbook.py` | One renderer per output |
| `export.py`, `lo.py`, `pages.py`, `xlsx_cache.py`, `ooxml_order.py` | Export driver, LibreOffice calls, page images, cached workbook values, Word element order |
| `proposal.py`, `promptgen.py`, `prove.py`, `Makefile` | Command line, prompt generator, proof run |
| `proposal.yaml`, `data/`, `examples/`, `attempt-*.yaml`, `bad/` | The golden spec, data, the two prompt examples, AI attempts, five wrong specs |
