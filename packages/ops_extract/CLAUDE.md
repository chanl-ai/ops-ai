# ops_extract: working rules

Status: current.

The checks applied to fields read from a document. A field's confidence comes from signals this package verifies (the
quote is on the page it cites, the value is a valid value of its type, OCR pages count for less), never from the model.
It also holds the file layout model, document type classification, cross-field rules, layout templates read with no
model call, and the workspace floor. Package rules and test commands: [../CLAUDE.md](../CLAUDE.md); repo-wide rules:
[../../CLAUDE.md](../../CLAUDE.md#folder-guides).

## What it owns

| Module | What it is |
|---|---|
| `checks` | Scoring: a field needs a person when its confidence is under the highest of its own threshold, the schema's and the workspace floor, or when it is always reviewed |
| `layout` | A file's layout as a view of its reading (`ops_ingest.reading`): pages, blocks and table cells with ids, boxes as page fractions, reading order, words with confidence |
| `pages` | A parsed document as one text per page, the text quotes are checked against |
| `boxes` | Where on the page each field came from: one box per line and the layout block ids |
| `classify` | Which of the team's document types a file is; under the floor or unknown goes to a person |
| `rules` | Cross-field checks declared on a document type version (`sum`, `before` and the other fixed kinds) |
| `templates` | A known form read from its zones; a skewed scan misses and goes to the model |
| `floor` | The workspace's `extractionFloor` policy, read per extraction |
| `page_images` | Page and field crops a read may show the model; the caller decides whether any is sent |
| `prompt`, `result` | What the model is asked and how its answer is checked; the scored result in the shape workflows read |

## Contract with callers

- Pure functions: the caller parses the file and calls the model, then hands the answers here.
- The floor is read with the caller's own service token for the tenant. A floor that cannot be read stops the step;
  it never falls back to a default (`src/ops_extract/floor.py`).
- Document types, their rules and templates are data on a document type version; no field, category or form is
  written in code (root rule "Use cases are configuration").

Depends on `ops_contracts` (field value types), `ops_identity` and `ops_ingest`. Its callers in code are
documents-service (`ops_documents.extraction`, `layouts`, `document_types`); agents-service and the engine never import
it (a scan in `scripts/tests/test_no_cross_service_imports.py` fails them). The one rule both services apply, what
counts as a filled required field, lives in `ops_contracts.field_values` (`has_value`, `required_empty`), so Approve
and Confirm count a filled field the same way. The module docstrings in
`src/ops_extract/__init__.py:1` and `checks.py` name files-service's extraction API and the engine's Extract step as
callers; extraction moved to documents-service, so those docstrings are out of date.

## Run and test

| Task | Command |
|---|---|
| The suite (no database, no model) | `make test PKG=packages/ops_extract` |
| One file | `make test PKG=packages/ops_extract T=tests/test_checks.py` |
| Lint, format, types | `uv run ruff check packages/ops_extract`, `uv run ruff format --check packages/ops_extract`, `uv run pyright packages/ops_extract` |

Gap: no pool job in `make verify` runs this suite ([../CLAUDE.md](../CLAUDE.md#what-make-verify-runs-for-packages)); it
runs when the package changes.

## Known traps

- A quote that backs a true-or-false value by any word it holds ("Policy No. 4471" for false, "Box not checked" for true) => read it through `_boolean_meanings` in `checks.py` (whole words, "No" before a number skipped, a "not" before a meaning word turns it round, a quote saying both yes and no backs neither value); the second read's doubts use `in_quote` too, never a text search for the value
- A money or number cell in a list row given as a note with no digit ("see attached") passes the schema and the row reads as empty with nobody asked => `checks.unread_amounts` finds it through the `_AmountCell` class in the schema, and `prompt._failures` reports it with its row and column; never give the schema a `pattern` for amounts, since documents print (1,234.56), 12.5%, 1'234.50 and N/A, and a refused right row costs a repair ask, or a second reader's whole answer
- A word printed where an amount goes (Free, Included, Waived, TBD) refused as a row error, or saved as 0 outside a list row or for TBD => `checks.AMOUNT_WORDS` are not notes; in a list row `score(in_row=True)` saves `ZERO_AMOUNT_WORDS` (Free, Included, Waived) as 0 with the word in `extractedValue`, backed when the quote prints the word, and TBD (price not set) and any word outside a row keep no value and go to review; a new word meaning a zero amount goes in `ZERO_AMOUNT_WORDS`, and only text with no digit, no amount word and no empty marker stays a row error
- A rule agents-service or the engine needs from a read (what counts as a filled field) => put it in `ops_contracts.field_values`; importing `ops_extract` there fails `test_no_cross_service_imports.py`, and agents-service does not depend on this package

## Reference docs

- [docs/services/documents-service/design.md](../../docs/services/documents-service/design.md) and [overview.md](../../docs/services/documents-service/overview.md)

## Engineering standards

The rules the code in this folder is held to, each with a real example from this repository and the check that
enforces it: [layers and ownership](../../docs/architecture/standards/layers.md) (`LY1` to `LY10`), [configuration](../../docs/architecture/standards/configuration.md) (`CF1` to `CF6`). The index of every rule is
[engineering standards](../../docs/architecture/engineering-standards.md); a review cites the rule id.
