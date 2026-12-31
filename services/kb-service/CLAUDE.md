# kb-service: working rules

Status: current.

The knowledge service (`ops_kb`, :8740) owns department knowledge bases, their sources (uploaded files, pasted
pages, and sources read through a connection's tools), sync runs, documents and their versions, chunks with page and
section, change rows, and cited retrieval. An agent granted a knowledge base cites passages from it by document,
version, page and section. A file source's files are read by documents-service (their reading, OCR on auto by
`kb_ocr`), which kb-service splits with `packages/ops_ingest`; file bytes live in files-service and kb-service holds file
ids, writing bytes itself only for items written into typed text and push sources (`POST /v1/sources/{id}/items`) and
the dev seed.

It does not own agents or their grants: "used by" asks agents-service (`agents.py`). Shared service rules:
[services/CLAUDE.md](../CLAUDE.md). Cross-folder rules: [root guide](../../CLAUDE.md#folder-guides).

## Code

| Path | Holds |
|---|---|
| `src/ops_kb/app.py` | The FastAPI app and every route; models in `schemas.py`, mirroring `apps/console/src/lib/types/knowledge.ts` |
| `src/ops_kb/service.py` | Bases and sources as the console reads them, joined and counted on the server |
| `src/ops_kb/retrieval.py`, `store/fulltext.py` | The `Retriever` port and its one adapter, PostgreSQL full-text search with a score floor |
| `src/ops_kb/query_steps.py` | Rerank and question rewrite around a search, through models-service on a chat-model alias |
| `src/ops_kb/files.py` | Where a source's files are kept, through files-service |
| `src/ops_kb/readings.py` | A file's reading from documents-service and its split; `POST /v1/events` takes `reading.finished` and `reading.failed`, and the knowledge schedule asks again for items still `reading` |
| `src/ops_kb/tool_sources.py`, `schedule.py` | Knowledge read through a connection's tools (the loop is `packages/ops_sources`; this file is its knowledge state and what a fetched item becomes), and the beat that syncs them on schedule and starts the rebuild of sources built under other settings (`rebuild_stale`) |
| `src/ops_kb/jobs_routes.py`, `store/jobs.py` | Sync runs and rebuilds as background jobs (`/v1/jobs`, the shape of `ops_service_kit.jobs`): a read of `kb_runs` limited by tenant and team, a fixed sentence for each failure and never the run's stored text; stop and try again call the existing cancel and sync |
| `src/ops_kb/seed.py`, `seed/` | The banker demo's two knowledge bases (markdown rendered to PDFs), seeded when a dev kb-service starts |
| `src/ops_kb/store/` | All database code; `store/knowledge.py:34` names the tenant role `ops_kb_tenant` |
| `scripts/seed_demo_knowledge.py` | Seeds the demo through the API against a running stack. `--agents` also wires the agents, after setting the bank module up on `--tools` (loopback only; needs the fake bank and its egress allow-list entries) |
| `migrations/` | Its own chain, version table `alembic_version_kb` |
| `tests/` | Bases and sources, sync, retrieval, ownership and write roles, team isolation, a fake files-service (`files_fake.py`) |

## Run, test, lint

From this folder (`make help` lists every target):

| Task | Command |
|---|---|
| Serve in the foreground on :8740 | `scripts/stack.sh stop kb` from the root, then `make run` (this Makefile's `stop` answers "not started") |
| Its tests | `make test`, or from the root `make test PKG=services/kb-service` |
| One test file | `PYTEST_ADDOPTS=tests/test_health.py make test`: this Makefile ignores `T=` |
| Lint, types, OpenAPI | `make lint`, `make typecheck`, `make openapi-check` (`make openapi` to regenerate) |
| Apply the chain | `make migrate` |
| Logs and health | from the root: `make logs SVC=kb FOLLOW=0`, `make health` |

## Try it as a person

```bash
make api GET /v1/knowledge-bases AS=builder SVC=kb
make api GET /v1/sources AS=builder SVC=kb
make chat-kbs AS=james                 # the knowledge bases New chat offers
```

To check a cited answer end to end, attach a base to a chat turn: `make chat AS=james SAY='…' KB=kb_…`. Reference:
[make/CLAUDE.md](../../make/CLAUDE.md).

## Rules for this service

| Rule | Detail |
|---|---|
| Owners | A base is created with an owner; changes are its owner's or an admin's, decided by `can()` |
| One team | A base, its sources and everything under them belong to one team, held by row security; another team's id answers 404 or 409 with no team named |
| Files through files-service | A file added to a source must be the team's and scanned clean; adding it records a reference so files-service keeps it |
| No weak passages | Below the score floor nothing is returned, so an unanswerable question gets no citation |
| Versions | A known name with new content is its next version, written in the transaction that withdraws the old chunks |

## Known traps

- A stored schedule value read in a loop => skip a bad one per source; one strict parse that raises ends the pass for every tenant
- Settling, showing or storing a failed reading (an event, the schedule, an item view) => read it with `reading_now`, since `reading` on a failed one reads the file again and the two services loop; store fixed words per code (`READING_FAILED` in service.py), since the reader's message can name the file or a disk path; a settle write passes `only_if="reading"` so a second worker writes nothing
- A test asserting on a model alias read from Settings => the autouse fixture in tests/conftest.py pins it; make exports the stack's .env into tests
- A reply that gains a field => run once with `KB_REPIN=1`, read the fixture diff, commit it
- A change to the default split steps => keep the old steps in `legacy_key` for items with no `indexed_with`, and read a base's saved copy of the old list as unset in `sections_of` unless the base's `settings` carry `tableRowsOff` (a save that names exactly the old steps sets it, `rows_turned_off`); else old items never rebuild, old bases pin new sources to the old steps, or a base cannot be turned off. `sections_of` takes the kill switch too, so a base's source defaults read the old steps while it is off unless its `settings` carry `tableRowsOn` (a save that names exactly the steps with rows while the switch is off sets it, `rows_turned_on`; a base made while rows were the default holds the same list with no mark), and the label comes from `preset_of(..., table_rows=)` (the old steps read as Documents while it is off and as `custom` while it is on; no preset in `PRESETS` holds them, since two presets with the same steps cannot both be read back)
- A beat step that starts rebuilds => start each with `start_rebuild(..., alone=True)`, so a team has one at a time, leave a source rebuilt from settings in the last hour and one whose stale items keep no file (`rebuild_stale`), and count only items split under other steps (`stale_items(..., reread=False)`): an item that cannot be rebuilt stays stale and would start a run every minute, and one read under another OCR mode would re-read every file of every tenant when `OPS_KB_OCR` changes; a new `tenant_wide` reason also needs its row in `packages/ops_store/tests/test_isolation_sites.py`. A beat step that moves a source's saved steps (`split_upgrade`) must settle each source once, marked in `kb_sources.config` (`tableRowsMoved`, `tableRowsReverted`): mark every source on first sight (a source it leaves alone too, or a later save of the old steps is moved back), and save under the source's lease read again (`upgrade_split`), since a running sync saves its config whole and erases a mark; the beat cannot tell a person's choice of the old steps from the old default. The audit log is no marker: here it is an outbox pruned after 7 days
- A startup probe of files-service => give it a short per-try timeout so a slow neighbour does not hold the start
- Hiding a document because of another one (a copy of its text), or filtering the meaning lane by a subquery => decide it from live rows at search (`scope.last_copy`, and `text_copies` for what pages say); a stored pointer outlives the document it names; put it outside the nearest-first read and its `LIMIT`, then check the plan on a few thousand units at the environment's width: inside it, PostgreSQL drops the HNSW index
- A new route => one that reads a base, a source or a run gets `dependencies=SEARCHERS` and a row in `ROUTES` in `tests/test_content_reads.py`, so a person refused search is refused it too; a `GET` gets a row in `budgets.toml` (`tests/test_statement_budget.py` fails without one) and opens no second transaction in its session check; a list that accepts `search` passes the search columns to `list_page`
- A store change (tables, repositories, migrations, queries) pushed after `make ci-local` alone => ci-local lists `store-mssql` as skipped, so run `deploy/database/mssql_remote.sh test services/kb-service -q <tests>` before the push. A test in `BOTH_DATABASES` that edits rows the API cannot reach writes through `isolation.isolated_tx(engine)` and asserts `rowcount`: a bare `engine.begin()` has no session context, so SQL Server's row filter makes the update match nothing and the test runs on unchanged rows
- A new failed-item class from kb-service (`error_class`, a plain string in the API), or a document whose pages were all looked at and hold no words (a drawing, `_drawing`) => add it to the console's `ErrorClass` and `ERROR_CLASS_LABEL` (`error-class-label.ts`), or its badge and notice read "undefined error."; pages nobody could read text from are `no_text` (`_no_text`), and only a locked or damaged file stays `parse`; a document with no words is no failed item: index it with the plain warning from `_unread(doc, drawing=True)`, never `error`, since a failed item degrades its base for a file nobody can fix; a page nobody looked at (OCR off, an image too large, no text recognition on the server) still fails through `_empty`, because its words may be there
- A question added to `experiments/sample_base/questions.json` => a question with no `sets` joins the 54 every full `make kb-proof` scores; give a table-subset question `sets: ["tables"]` and run `proof.py --check` on a base made by `make_base.py`

## Reference docs

| Doc | Covers |
|---|---|
| [docs/services/kb-service/overview.md](../../docs/services/kb-service/overview.md) | What is built: bases, sources, sync, retrieval, changes, team rules |
| [docs/packages/ops_ingest/](../../docs/packages/ops_ingest/) | Parsing and splitting |
| [docs/usecases/kb-service/](../../docs/usecases/README.md) | Use cases, including cited answers from uploaded PDFs, a website source, and typed text and pushed items |
| [openapi.json](openapi.json) | The API |

## Engineering standards

The rules the code in this folder is held to, each with a real example from this repository and the check that
enforces it: [layers and ownership](../../docs/architecture/standards/layers.md) (`LY1` to `LY10`), [API contracts and models](../../docs/architecture/standards/api-and-models.md) (`AP1` to `AP7`, `MD1` to `MD4`), [data access](../../docs/architecture/standards/data-access.md) (`DA1` to `DA13`), [tenant isolation and access](../../docs/architecture/standards/tenancy-and-access.md) (`TN1` to `TN5`, `AC1` to `AC5`), [errors, logging and observability](../../docs/architecture/standards/observability.md) (`OB1` to `OB6`). The index of every rule is
[engineering standards](../../docs/architecture/engineering-standards.md); a review cites the rule id.
- A `.env` holding OPS_KB_QUERY_ALIAS (copied for a real-model stack) => test_rerank_and_rewrite fails on the default alias; move `.env` aside for that run
- A use case that rerank-searches a base naming no queryModel passes with a `.env` holding OPS_KB_QUERY_ALIAS=default and fails on a clean checkout (the alias is bank-standard) => the page stack sets OPS_KB_QUERY_ALIAS itself; prove a run with `.env` moved aside
- A model forced through a tool call answers without [n] markers => ask it for the numbers it used (`cited`) and add the markers; a base that withholds uncited answers otherwise drops every correct one
- A query or view that reads an item's `status` or `file_id` => both describe the newest file, and the version indexed before it may still answer while that is `reading` or `failed`: whether it answers is `knowledge.ANSWERS` (SQL) or `ItemRow.answers`, never a status compare, and its file is `ItemRow.answering_file_id`
- A test that leaves a document `reading` => the schedule tests ask every tenant's waiting items and fail in the whole suite; end it in the test's teardown
- a test with its own app that asks for a sync => `Serving(app)` without `schedule=False`; otherwise no worker runs it and it answers 202
