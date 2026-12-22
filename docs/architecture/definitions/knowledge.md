# Knowledge

Status: current, checked 2026-12-22 against commit a2e6a36fe. Area definition page, in the
[definition template](template.md); index: [definitions](README.md). The design, settings and pipeline are on
[knowledge base](../knowledge-base.md); the service is [kb-service](../services/kb-service.md).

## What it is

A team brings in documents (files, typed pages, pushed items, websites and apps) and its agents answer from them with
citations by document, page and passage, or say they cannot answer.

## What works today

Rows come from the launch bar's knowledge area (checked 2026-12-21 at c6c6ef087) and were reopened at a2e6a36fe.

| Behaviour | Proof |
|---|---|
| Upload files, type a page, push items by API; each cites its page or url | `uc-080` passing (api); `services/kb-service/tests/test_written_sources.py`; `uc-984` is red, so page-exact citation for typed and pushed items is unproven |
| Website, SharePoint, Confluence, S3 and Salesforce sources | Built in `builtin-plugins/ops_plugin_{web,sharepoint,confluence,s3,salesforce}/plugin.yaml`; not run against a real tenant: unproven |
| A source syncs on a schedule, says when it fails, and keeps unchanged items | `services/kb-service/tests/test_source_contract.py`; `tests/test_schedule_health.py`; `uc-994` passing (api, cli) |
| Hybrid search with per-lane floors; nothing below the floor | `services/kb-service/tests/test_meaning_search.py::test_the_two_lanes_have_their_own_floors`; `tests/test_retrieval.py::test_a_question_nothing_answers_returns_no_passage` |
| A search that fails or finds nothing makes the agent say so | `packages/ops_agent_kernel/src/ops_agent_kernel/kernel.py` (`_base_withholds`, `KNOWLEDGE_UNAVAILABLE`); built, waiting for acceptance |
| An agent searches only its own bases unless "all team bases" is on | `packages/ops_agent_kernel/src/ops_agent_kernel/kernel.py` (`_own_knowledge`); test not found: unproven |
| One call returns a written answer with its sources | `services/kb-service/tests/test_query_answer.py`; `tests/test_multi_base_answer.py` |
| Changed versions can wait for review; removed items kept or removed | `services/kb-service/tests/test_sync_settings.py::test_review_mode_leaves_the_old_version_searchable_until_approved` |
| Split settings and AI steps with an estimate before they run | `services/kb-service/tests/test_likely_questions.py`, `tests/test_faq_drafts.py` |
| Delete one document; delete a base and free its files | `services/kb-service/src/ops_kb/app.py:676`; `uc-676` passing (api, sdk, cli, ui) |
| A team's knowledge stays in the team | `services/kb-service/tests/test_team_isolation.py`, `tests/test_kb_isolation.py` |

## Known broken or missing

| Key | Gap |
|---|---|
| K1 | Search returns passages a person cannot open at the source |
| K2 | A gateway call (workflow step, MCP, direct) can name any base of the team (`services/tools-service/src/ops_tools/knowledge_tools.py:34-46`) |
| K3 | Retrieve with per-call filters, count and minimum score: fields accepted and ignored |
| K4 | Rerank runs on the query route only, not on agent searches |
| K5 | Other languages: English keyword lane, English decline check |
| K6 | No query log, unanswered list or owner work list; usage shows 0 |
| K7 | Verify and the owner dialog promise a review date and a stale notice that nothing sets |
| K8 | Retire and restore one document |
| K9 | Base offered as its own MCP tool |
| K10 | Search on SQL Server; on the team's own search service |
| K11 | JavaScript pages on website sources |
| K12 | Zendesk, Google Drive, Slack, Box, ServiceNow sources |
| K13 | Attaching a base does not give the agent `search_knowledge` |
| K14 | Personal data is not masked before storage (`ops_pii` unused in kb-service) |
| K15 | Feedback on an answer is not tied to a base or passage; embed refuses feedback |

The card for each row, by its key, is in the card map kept with the planning board, not in this repository.

## Must not break

| Contract | Who relies on it | Guard |
|---|---|---|
| The search route's request and passage shape | tools-service `search_knowledge`, so every agent turn | `services/tools-service/tests/test_knowledge_tool.py`; `services/kb-service/tests/test_retrieval_pins.py` |
| Every passage carries page, section, url and version | Kernel citations, console Test sheet, both SDKs | `services/kb-service/tests/test_retrieval.py::test_a_search_passage_names_its_page_and_where_it_sits_in_the_document` |
| No passage below the floor, so no citation without a source | The kernel's withhold rule | `services/kb-service/tests/test_retrieval.py::test_a_question_nothing_answers_returns_no_passage` |
| A failed search reads as unavailable, never as "nothing matched" | Kernel, agents' answers | `services/tools-service/tests/test_knowledge_tool.py::test_kb_services_outage_is_a_tool_error_not_no_results`; the kernel's later-search case is unguarded until its fix lands |
| Team isolation of every knowledge row | Every caller | `services/kb-service/tests/test_kb_isolation.py` |
| Knowledge replies keep their keys | Console knowledge pages | `services/kb-service/tests/test_reply_pins.py` |

## Owns and does not own

| Job | Owner |
|---|---|
| Bases, sources, sync, versions, search, Changes queue | [kb-service](../services/kb-service.md) |
| File bytes and reading a file | [files-service](../services/files-service.md), [documents-service](../services/documents-service.md) |
| Fetching from an app | the source plugin, through [tools-service](../services/tools-service.md) |
| Writing the answer, withholding it, which bases an agent searches | `packages/ops_agent_kernel`, [agents-service](../services/agents-service.md) |
| Who may search a base at all (`knowledge.view`) | `packages/ops_access` through `can()` |
| The knowledge screens | `apps/console` (`src/components/knowledge/`, `app/data/knowledge/`) |
| SDK and CLI verbs | [Python SDK](python-sdk.md), TypeScript SDK |

## Planned

| Key | Change |
|---|---|
| P1 | Per-source access carried to answers, cards and pages |
| P2 | Quality loop: unanswered questions, sources that disagree, weekly digest |
| P3 | A card per document with cited claims |
| P4 | Section changes per sync |
| P5 | Written pages that wait for approval |
| P6 | SDK and CLI read, add, retrieve and usage verbs with runnable pages |
| P7 | Scored answers on a 46-question sample base |

The card for each row, by its key, is in the card map kept with the planning board, not in this repository.

## Last checked

Commit a2e6a36fe on `docs/arch-area-and-component-pages`, 2026-12-22. No test was run for this page.
