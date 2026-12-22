# kb-service

Status: current, checked 2026-12-22 against commit a2e6a36fe. Component definition page, in the
[definition template](../definitions/template.md); index: [definitions](../definitions/README.md). The knowledge area
it serves is [knowledge](../definitions/knowledge.md). Working rules and known traps: `services/kb-service/CLAUDE.md`
(called `CLAUDE.md` below). Route-by-route facts: [kb-service overview](../../services/kb-service/overview.md).

## What it is

The knowledge service (`ops_kb`, port 8740): knowledge bases, their sources, sync runs, documents and versions,
passages with page and section, the Changes queue, and the one hybrid search every caller uses.

## What works today

Tests named here were read at a2e6a36fe, not run (they need PostgreSQL). Use case status is the page's own line.

| Behaviour | Proof |
|---|---|
| Another team's base answers 404 by id; lists leave it out; a name clash names no team | `tests/test_team_isolation.py::test_another_teams_base_answers_404_by_id`, `::test_the_list_leaves_out_another_teams_base`, `::test_a_name_is_unique_in_a_team_and_another_teams_id_is_refused_unnamed` |
| Every table holds a team to its rows (row security) | `tests/test_kb_isolation.py::test_each_table_holds_a_team_to_its_rows` |
| A person refused search cannot read the base through another route | `tests/test_content_reads.py::test_a_person_refused_search_cannot_read_the_base_another_way` |
| A question nothing answers returns no passage | `tests/test_retrieval.py::test_a_question_nothing_answers_returns_no_passage` |
| Hybrid search: keyword and meaning lanes, each with its own floor, fused | `src/ops_kb/retrieval.py:1-10`; `tests/test_meaning_search.py::test_the_two_lanes_have_their_own_floors`, `::test_a_question_in_other_words_is_found_by_meaning_and_both_lanes_say_they_ran` |
| A down embedding model fails neither the sync nor the search | `tests/test_meaning_search.py::test_a_down_model_neither_fails_the_sync_nor_the_search_and_the_beat_embeds_later` |
| New content under a known name is its next version | `tests/test_written_sources.py::test_new_content_under_a_known_name_is_its_next_version`; `tests/test_tool_sources.py::test_a_changed_article_is_its_next_version` |
| Review mode keeps the old version searchable until approved | `tests/test_sync_settings.py::test_review_mode_leaves_the_old_version_searchable_until_approved` |
| A reading arrives by event or by the schedule, settles once, fails with fixed words | `tests/test_readings.py` (`::test_a_reading_two_workers_settle_at_once_is_indexed_once`, `::test_a_failed_reading_shows_fixed_words_never_the_readers_path`) |
| Source plugins: values checked, incremental changes, deletes, unchanged pages not versioned | `tests/test_source_contract.py` (five tests) |
| Delete one document | `DELETE /v1/items/{id}` at `src/ops_kb/app.py:676`; `tests/test_delete_document.py` |
| Cited answers from uploaded PDFs | `uc-080`, status passing (api) |
| Delete a base and free its files | `uc-676`, status passing (api, sdk, cli, ui) |
| Typed text and pushed items cite the right page | `uc-984`, status red (15 of 18 checks, 2026-12-09): unproven |

## Known broken or missing

| Key | Gap |
|---|---|
| K1 | Search ignores each item's source access list: `store/fulltext.py` and `store/vectors.py` never read it |
| K2 | Search body accepts `settings`, `overrides`, `runtime`, `run_as_id` and ignores them (`src/ops_kb/schemas.py:852-856`) |
| K3 | The search route never reranks (`src/ops_kb/service.py:2762-2766`), so agent searches skip a base's Rerank switch |
| K4 | Keyword lane is English only (`store/fulltext.py:123`) and PostgreSQL only (`store/fulltext.py:213`) |
| K5 | Queries are not logged: usage counts are hard-coded 0 (`src/ops_kb/service.py:845-853`) |
| K6 | `staleAfterDays` and `verified` are stored, read by nothing that ranks or marks |
| K7 | Rebuild schedule test flaky on SQL Server |
| K8 | Failed readings loop and never show a reason |
| K9 | An item without real pages is shown as paged |

The card for each row, by its key, is in the card map kept with the planning board, not in this repository.

## Must not break

| Contract | Who relies on it | Guard |
|---|---|---|
| `POST /v1/knowledge-bases/search` takes `kbIds` and `question`, returns passages with lanes | tools-service `search_knowledge` (`services/tools-service/src/ops_tools/knowledge_tools.py:34-51`), so every agent turn | `services/tools-service/tests/test_knowledge_tool.py`; `tests/test_retrieval_pins.py` |
| `GET /v1/knowledge-bases/refs` lists a team's bases by id and name | tools-service resolves named bases with it | `services/tools-service/tests/test_knowledge_tool.py` |
| Knowledge routes agents-service calls (workflow Knowledge step) | `services/agents-service/src/ops_agents/activities/knowledge.py` | `services/agents-service/tests/api/test_knowledge_on_kb_service.py` |
| Every reply keeps its keys, values and error objects; every body route takes the names callers send | Console (`apps/console/src/lib/types/knowledge.ts`), both SDKs | `tests/test_reply_pins.py` (both tests; `KB_REPIN=1` repins) |
| `openapi.json` matches the routes | Generated SDK layer in both languages | `make openapi-check`; `sdk/generate.py --check` |
| `reading.finished` and `reading.failed` events on `POST /v1/events` | documents-service | `tests/test_readings.py` |
| A team's rows stay the team's; another team's id answers 404 | Every caller | `tests/test_team_isolation.py`, `tests/test_kb_isolation.py` |
| Every `GET` within its statement budget | Console list pages | `tests/test_statement_budget.py::test_every_get_stays_in_its_budget` |
| No import of files-service code; bytes only through `ops_files_client` | files-service boundary | `tests/test_boundary.py::test_kb_service_never_imports_files_service_code` |
| Below the floor nothing is returned, so no citation without a passage | The kernel's withhold rule | `tests/test_retrieval.py::test_a_question_nothing_answers_returns_no_passage` |

## Owns and does not own

| Job | Owner |
|---|---|
| Bases, sources, sync, versions, passages, index units, vectors, Changes queue, search | kb-service |
| File bytes, scanning, retention, legal holds | files-service ([page](files-service.md)) |
| Reading a file into pages, OCR | documents-service ([page](documents-service.md)) |
| Splitting and cleaning | `packages/ops_ingest` |
| Fetching from an outside system | the source's plugin, called through tools-service |
| Embedding and chat model calls | models-service ([page](models-service.md)), through `ops_service_kit.model_calls` |
| Which bases an agent may search; writing the answer and withholding it | agents-service and `packages/ops_agent_kernel` |
| Which named base a gateway call may search | tools-service |
| Audit storage | platform-service, fed by kb's outbox relay |

## Planned

| Key | Change |
|---|---|
| P1 | Search on SQL Server and Azure SQL |
| P2 | A team's own search service or vector store |
| P3 | Quality loop: unanswered list, gap job |
| P4 | Background loops and models client on the shared kit |
| P5 | Per-document retire and restore |
| P6 | Document card served by the API |

The card for each row, by its key, is in the card map kept with the planning board, not in this repository.

## Last checked

Commit a2e6a36fe on `docs/arch-area-and-component-pages`, 2026-12-22. No kb-service test was run for this page.
