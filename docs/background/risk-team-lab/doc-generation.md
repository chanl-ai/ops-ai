# Document generation prototype

Status: prototype, moved into `experiments/risk-team/generators/doc-generation/` on 2026-12-07. Written by an agent; no product code imports it.

It answers one question: can Ops AI make a loan agreement (Word, with a PDF copy) and a short deck (PowerPoint) from
structured data, and where would that live. Short answer: yes with the libraries `ops-ai` already pins.

## Prior art, in one paragraph

Template-merge services all work the same way: a person authors a template file with placeholders and
repeat/condition tags, structured JSON goes in, a Word or PDF file comes out, and a headless office suite does any
PDF conversion. [Google Docs](https://developers.google.com/workspace/docs/api/how-tos/merge) copies the template
and runs `replaceAllText` per `{{field}}`, adding table rows through separate row requests;
[docxtpl](https://docxtpl.readthedocs.io/) puts Jinja2 tags inside the Word file (`{%tr for ... %}` repeats a row,
`{%p if ... %}` drops a paragraph); [Adobe](https://developer.adobe.com/document-services/docs/overview/document-generation-api/templatetags)
and Foxit take a Word template plus JSON; [PDFMonkey](https://pdfmonkey.io/llms.txt) uses HTML and Liquid instead of
Word; Docupilot is described by third-party listings as Word and Google Docs templates (its own docs were not
read). Anthropic's [docx and pptx skills](https://github.com/anthropics/skills/tree/main/skills/docx) take the other
route: the model writes code per request (docx-js, PptxGenJS), edits existing files by unzipping and changing the
XML, then renders with LibreOffice and `pdftoppm` and looks at the pages. Their licence is source-available, so only
the approach was read. For a regulated contract the template-merge route fits better, because the template is
approved once and every output differs only by data. The render-and-look step from the skills is what `prove.py` copies.

## What is here

| File | Job |
|---|---|
| `docfill.py` | The filler: `{{ path \| filter }}`, repeating table rows, `{% if %}` spans, amounts in words, PDF conversion |
| `generate_loan_agreement.py` | CLI: loan JSON + `templates/loan-agreement.docx` to `.docx` (+ `.pdf` with `--pdf`) |
| `generate_deck.py` | CLI: deck JSON + `templates/portfolio-deck.pptx` to `.pptx` with native table and chart |
| `make_templates.py` | Builds both templates (placeholders split across runs on purpose) |
| `prove.py` | 43 checks; reads every output back with `ops_ingest.reading.read`; renders PNGs; `--mutate` shows a check going red |
| `loan.json`, `loan-awkward.json`, `portfolio-review.json` | Fictional sample data |
| `out/` | Generated sample files and page images |

Run (the repo venv already has python-docx 1.2.0 MIT and python-pptx 1.0.2 MIT, pinned by
`ops-ai/packages/ops_ingest/pyproject.toml:10-11`; no new venv was needed):

    PY=python3
    $PY -B generate_loan_agreement.py loan.json --standard-terms --pdf
    $PY -B generate_deck.py portfolio-review.json --pdf
    $PY -B prove.py

PDF conversion uses `soffice` on PATH, else a one-shot `docker run --rm --network none` of the product's own
`ops-ai-converter:dev` image (LibreOffice 7.4 with Carlito, so Calibri keeps its metrics). With neither, the CLI
prints `pdf skipped: ...` and still writes the Word file. This Mac has no `soffice`; the container was used.

## What works (43 of 43 checks pass)

| Awkward case | Result |
|---|---|
| Missing, null or blank field | Pass. Exit 2, every field listed by path (`covenants[1].requirement`, `loan.amount`, `borrower.address`), no file written |
| Special characters: `& < > "`, accents, curly quotes, `{{ not a field }}` inside a value | Pass. Exact text read back; XML escaped; the braces in a value are not filled again (one pass) |
| 40-clause optional section by flag | Pass. On: clauses 1-40, "General" numbered 4 and 5. Off: section, heading and markers gone, "General" still 4 and 5 (checked in the PDF text). Placeholders inside a dropped section are not required |
| Long borrower name wraps | Pass. Wraps in the parties paragraph, the terms table cell and the signature cell; nothing past the margins (`out/loan-awkward-p1.png`) |
| `$250,000 (two hundred fifty thousand dollars)` | Pass, plus cents (`...dollars and fifty cents`), zero, singular, GBP/EUR, 12 digits; negatives, 3 decimals, text, true/false and unknown currency are refused |
| Placeholder split across 3 runs; in a table cell; in header and footer; in a repeating row | Pass. The test first proves the template really splits the token |
| Broken placeholder in the template (`{{ x }`) | Pass. Refused with the paragraph text |
| Control character, non-ISO date, non-numeric rate, `NaN`, `Infinity`, `1e500`, path-like loan number | Pass. Refused with the field named, never a traceback |
| Empty or non-list `covenants` | Pass. Refused, because a repeat row with no items prints a header-only table that looks finished |
| Placeholder whose run sits inside a tracked insertion or a content control | Pass. Filled. Collecting runs only from the paragraph and its hyperlinks left the raw braces in the contract; found by review, fixed, now checked |
| Deck: missing `columns`, 8 bullets, 200-char bullet, text in a chart series | Pass. All four named by path (`slides[3].columns`), nothing written |
| Deck: special characters, 11-row table, long titles, 80-char table cell | Pass. Table continues on a second slide by estimated height; text stays on the slide |
| Template without the named layout | Pass. Refused, names the layout |

Mutation check: with `lookup()` patched to fill missing keys with a blank, `prove.py --mutate` fails
`C (mutated) missing field is named`. That run also exposed a real bug (the `pct` filter raised
`decimal.InvalidOperation` as a traceback on non-numeric input); it is fixed and now has its own check.

## What the pages look like

Images are in `out/`. Looked at by eye; Microsoft Word and PowerPoint were not available, so only LibreOffice's
drawing was seen.

| Image | What it shows |
|---|---|
| `out/loan-agreement-p1.png` | Header with the split placeholder filled, parties paragraph, terms table, collateral, covenants table (3 rows from the record), numbered clauses. Reads like a form a bank would send |
| `out/loan-awkward-p1.png` | 147-character borrower name wrapping in three places, `<Supply>` and quotes intact, braces printed literally, a two-line purpose, cents in words |
| `out/deck-slide1.png` | Title slide, plain white, left aligned |
| `out/deck-slide5-table.png` | Native table, right-aligned numbers, default PowerPoint blue theme |
| `out/deck-slide6-chart.png` | Native column chart, axis from 0, data labels |
| `out/deck-long-title-slide1.png`, `out/deck-long-table-slide5.png` | A 100-character title on two lines; a long cell wrapping in a wide first column |

Problems found while looking, all fixed in the prototype: LibreOffice ignored table cell widths until the table grid
widths were set too (columns came out equal); the title slide's subtitle landed on the title (a placeholder-type
check matched `SUBTITLE` as a title); the chart axis started at 350 and made 371 to 412 look like a tripling; a
single-series chart printed its series name as a chart title; one long table cell starved the other columns and broke
"Loans" mid-word. Still wrong: the signature block sits alone on page 3 when the 40 clauses are on (no
keep-together); the deck uses the default blue table theme, not a house style; python-pptx does not shrink text, so
fit is guarded by limits (6 bullets, 140 characters, 80-character cells) and a title size step-down, not by
autofit.

## What does not work or is untested

- Not opened in Word or PowerPoint, and no OOXML schema validation (Anthropic's docx skill runs one). The files
  reopen in python-docx, read back through `ops_ingest`, and convert in LibreOffice.
- Every placeholder is required. There is no `default` filter; an optional value needs an `{% if %}` span.
- `{% if %}` works on body-level paragraphs only (no `else`, no `if` inside a table cell). Repeats work on one
  table row, one level deep. No images, no nested loops, no Word fields (page numbers, table of contents) beyond
  what LibreOffice computes. Text inside content controls, tracked insertions and hyperlinks is filled (checked);
  text boxes are reached but not tested.
- A filled value takes the formatting of the run where its `{{` starts.
- Amount words are English with US spelling; a customer's house style (`Two Hundred Fifty Thousand and 00/100`) is a
  filter change.
- PDF needs the converter, which is optional and off by default (`ops-ai/docs/deploy/converter.md:3-4`, compose
  `deploy/compose/app.yaml:184-192`) and "not yet run on a client's servers".
- Not measured: size limits, speed under load, templates with tracked changes or macros.

## Where it would live in Ops AI

Checked against the `ops-ai` repository on 2026-12-05; code paths are relative to its root.

| Option | Verdict | Why (file:line) |
|---|---|---|
| Code tool in the sandbox | No | The sandbox runs standard-library Python only, no pip packages or C extensions (`docs/services/runner-service/overview.md:3`, `:91`) and has no files (`services/runner-service/CLAUDE.md:7`). python-docx and python-pptx need lxml, and a run returns JSON, so it cannot write a file. It can still compute values (an amortisation table) that a render tool receives |
| Built-in plugin with a Python function tool | Templates only | A function runs in tools-service (`services/tools-service/src/ops_tools/plugins/executor.py:230`, `:237`) with a context that only holds settings and an egress-filtered HTTP client (`executor.py:3-5`), so it cannot write to Files. Plugins and team packs are the right carrier for template files, through the same route as document-type templates (`services/documents-service/src/ops_documents/templates.py:1-12`) |
| New workflow step "Render document" | Not needed first | "Call a tool" already runs any granted tool (`packages/ops_engine/src/ops_engine/node_types.py:1144`), and a review step then a send tool is the path for anything that must wait for a person (`node_types.py:1217-1230`, `:1607`) |
| Files-service action | No | files-service stores, scans and serves bytes (`services/files-service/src/ops_files/app.py:3-4`). Templates and rendering belong with documents-service, which owns document types and the converter client (`services/documents-service/src/ops_documents/renditions.py:1-8`) |
| Platform tool beside `read_file` and `read_document`, rendering in documents-service | Recommended | Same seam the design page names. Declared with the file tools (`services/tools-service/src/ops_tools/modules/seed.py:140-171`), dispatched at `services/tools-service/src/ops_tools/tools.py:130-133`, behind the gateway so grants, call log and write rules apply (`file_tools.py:1-8`). The FilesClient there holds only `files:view` (`__main__.py:270`); it needs `files:create` or the render route in documents-service does the write |

Recommended shape: `make_document(template, data)` as an `access: write` platform tool. It calls a new
documents-service route that loads the live template version, validates the data against the template's fields
(the filler's problem list becomes the missing-values form, which chat already draws), renders with python-docx,
asks the converter for the PDF when one is configured (client at `renditions.py`), and writes both through Files.
The same tool serves workflows. python-docx and lxml then live in documents-service, next to `ops_ingest`, and not
in tools-service or the sandbox.

### How the output becomes a file a person can download

- Files has no purpose for a made document (`services/files-service/src/ops_files/models.py:16-32`; `export` exists
  but defaults to the strictest sensitivity, `tenant_files.py:126`). Add `generated_document` at `confidential`,
  allow docx, pdf and pptx, and give it a retention class (`services/files-service/src/ops_files/__main__.py:40-59`).
- The write route takes the person as `uploadedBy` for a service caller (`files-service/.../app.py:503-526`), which
  the email trigger and forms already use. Download is `POST /v1/files/{id}/download-url` (`app.py:475`) or the
  proxy `GET /{id}/content` (`app.py:485`). A file that is not scanned clean is refused with 423 (`app.py:314`), so
  the chat card must wait for the scan.
- Chat has a `viewer` card that draws a stored PDF or image (`apps/console/src/lib/types/widgets.ts:200`) but not
  Word. The PDF copy gives the browser preview that
  decision 4 on the design page deferred.

### What guards a contract before it leaves

- Making the file stays inside Files: confidential, draft, attributed to the person, no approval needed unless the
  team's write rule asks for one (`services/tools-service/policy/gateway.rego:44-55`).
- Sending is a write, and a write needs an approval token bound to the sha256 of its exact input
  (`gateway.rego:63-66`; minted only in `approvals.py:1-14`; renewal re-checks the same hash,
  `services/agents-service/src/ops_agents/api/approval_renewal.py:35`). For this to cover the contract, the send
  input must carry the file id and the file version's digest, so an edited file asks again. This is the design page's
  plan; the send step takes neither today (`node_types.py:1217-1230` says it "sends with no approval").
- A plugin tool can cap its `amount` input (`packages/ops_plugin_sdk/src/ops_plugin_sdk/manifest.py:323`), and
  registry operations carry an `amount_max` field (`services/tools-service/src/ops_tools/modules/seed.py:414`, default
  none). Whether a built-in platform tool can set it was not checked. If it can, a send tool for agreements over a
  limit can be refused outright. `send_check.py:1-6` judges a send that carries no approval
  against the team's sending policy.

## Effort for a first shippable slice at real size

Builder days, my estimate from this prototype, not a plan. The design page's "about ten builder-weeks" is an upper
bound (one M and seven S) and includes more than rendering.

| Piece | Days |
|---|---|
| Filler to production: field typing from the template record, upload check, per-failure-mode tests, size and zip limits | 6 |
| `make_document` platform tool, new Files purpose and retention, `files:create` scope | 3 |
| Documents-service render route; PDF through the existing converter client, optional | 3 |
| Template record with draft and live versions, upload route, field table (reuse document-type versions) | 8 |
| Missing-values form and file card with Download and Open | 4 |
| File id and digest in the send input, email attachment, audit rows | 5 |
| One end-to-end use case on a stack, docs | 3 |
| Total, Word + PDF + approval | about 32 days (6 to 7 weeks); about 8 days less if templates ship in a pack and the upload page waits |
| Deck generator on the same pattern: layouts per team, table pagination, native charts | 5 more |

The riskiest unknown is the first customer's real template: Word files authored by hand carry content controls,
fields and text boxes this filler does not touch. Budget a day per real template to find out.
