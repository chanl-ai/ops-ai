# Knowledge base

Status: current design, 2026-11-11. Code cited at commit 81c9883a. This page covers how content gets into a knowledge
base from many kinds of source, how it is cleaned, split, enriched and embedded, and how agents search it by meaning
and by words, marking what is built and what is not.

Service facts (every route, request field and error code) live in [kb-service](../services/kb-service/overview.md),
and this page links to it instead of repeating them. Table layout is in [data](data.md) and
[data model](data-model.md); the meaning-lane threshold calibration is in
[meaning threshold](../services/kb-service/experiments/meaning-threshold.md).

## Status by part

| Part | Built | Where |
|---|---|---|
| Bases, sources, items, versions, passages, changes, runs; team isolation | Built | `services/kb-service/src/ops_kb/store/knowledge.py`; migrations kb_0001 to kb_0024 |
| Source kinds file, text, push, tool; website sources as plugin sources | Built | `services/kb-service/src/ops_kb/service.py:101`; `source_settings.py:72-73` |
| Source kinds listed by the API, so the console keeps no list of its own | Built | `services/kb-service/src/ops_kb/app.py:617` |
| Settings per source for every stage, validated on save | Built | `source_settings.py`; migration `0015_source_settings.py` |
| OCR mode per source, environment default `auto` | Built | `source_settings.py:36`; `packages/ops_service_kit/src/ops_service_kit/settings.py:236` |
| Every plugin item kept as a `knowledge_snapshot` file before it is read | Built | `services/files-service/src/ops_files/models.py:24` |
| Index units apart from cited passages | Built | migration `0016_index_units.py` |
| Embeddings through models-service, pgvector store, HNSW index | Built | `services/models-service/src/ops_models/app.py:842`; `packages/ops_service_kit/src/ops_service_kit/model_calls.py:122`; migration `0021_unit_vectors.py`; `store/vectors.py` |
| Hybrid search, reciprocal rank fusion, per-lane floors, lanes reported | Built | `retrieval.py:21-23`, `:75-76`; `search.py:35`, `:50-65` |
| Rerank and rewrite around the search | Built | `query_steps.py:18`, `:119` |
| Likely questions and FAQ drafts with approval, estimate and ceilings | Built | `source_settings.py:61`; `service.py:2782`; `app.py:498-509`, `:572-600` |
| One schedule rule for every source kind | Built | `packages/ops_store/src/ops_store/schedule.py:21`, `:92` |
| Health, tombstones, failing alert event | Built | `store/knowledge.py:197`; `service.py:186`; `app.py:489-497` |
| Plugin contract: list, get, changes, deleted, scopes, preview, allowed | Built | `packages/ops_plugin_sdk/src/ops_plugin_sdk/manifest.py:343-345`; the loop in `packages/ops_sources`, kb's state in `tool_sources.py` |
| Contract test any knowledge-source plugin must pass | Built | `packages/ops_plugin_sdk/src/ops_plugin_sdk/testing.py:179` |
| Website, SharePoint and Confluence plugins | Built, not run against a real tenant | pinned in `deploy/plugins.json` |
| An agent searches only its own bases, unless its "all team knowledge bases" option is on; an eval case's bases are cut to the agent's too | Built | `packages/ops_agent_kernel/src/ops_agent_kernel/tool_runner.py` (`_own_knowledge`), `services/agents-service/src/ops_agents/api/agent_test.py` (`_given`) |
| A base's settings in five sections, each patched alone and checked whole; presets fill them all | Built | `schemas.py` (`RetrievalSettings` to `SourceDefaults`); `service.py` (`settings_of`, `settled`, `PRESETS`); migration `0024_base_settings.py` |
| A pushed item's `url`, cited by search | Built | `schemas.py` (`WrittenItemIn.url`); `service.py` (`put_item`) |
| The base's answer settings read by the kernel | Built | every search answer carries each base's `answer` section; the kernel replaces an uncited answer, or a turn that found nothing, with the first withholding base's no-answer message, unless a system call brought a result in the same turn, the person attached a file whose text the turn holds, or the answer is told from an earlier system call that this request sends again with its result: every number in it stands in such a call (an amount by its value, so 212 is $212.00), and either such a call is the last thing an earlier reply read (no reply since cited a passage, found one or made a call whose result is not sent) while this turn made no call and the request holds no passage, or the answer gives an id or amount of four digits or more that a call returned and that is in no passage and in nothing a call was given (`packages/ops_agent_kernel/src/ops_agent_kernel/kernel.py` `_base_withholds`, `_from_earlier_call`; `answer_check.py` `from_records`). The end check asks for no citation by the same rule. It asks for one, once and without withholding anything, when the turn's passages are the only thing it read, also when it wrote in the same turn (a call with access `write`; any other call counts as a read). Beside a write it asks only when the reply tells something from a passage that the person, an earlier result and an open document do not hold: an id or amount, a count with its unit, or a run of words of 18 characters (`answer_check.py` `tells_from`); a passages-only base never withholds; a chat message made up only of greetings, thanks or goodbyes (`services/agents-service/src/ops_agents/graphs/greetings.py`) asks nothing, so no search runs for it and its reply needs no source, unless a file is attached or the agent's last reply asked something; an agent's guardrails check the answer first, so a blocked topic gets the guardrail's message and the base's message only replaces an answer a guardrail let through |
| The base's sync settings applied by syncs, the strictest of the bases a source feeds winning | Built: a changed version held for review, removed items kept and flagged, the failing alert turned off | `service.py` (`sync_rules`, `_hold`, `_apply_held`, `settle_run`); `tool_sources.py` (`_flag_removed`) |
| Stale after a number of days read by freshness | Designed, not built yet | stored and served, but not shown in Settings until freshness reads it; freshness still follows the schedule |
| A new source copies its base's source defaults | Built | `service.py` (`create_source`, `_base_split`) |
| JavaScript pages rendered in a headless browser worker | Designed, not built yet | |
| An answer with no cited passage withheld, on by default | Built | on in the Answers with sources and Fewer, safer answers presets, off in Passages only; applies whether or not the agent's own end check is on |
| Test sheet: the base's own written answer with its citations, an agent's answer from a kernel turn, the passages used with scores, the search trace, one collection, the base's no-answer message | Built | `apps/console/src/components/knowledge/test-sheet.tsx`; `schemas.py` (`QueryIn.collection`, `PlaygroundAnswer.answer_skipped`); `service.py` (`query`, `_written`), `query_steps.py` (`ModelsQuery.answer`) |
| Documents table filtered and faceted by origin (uploaded or synced), source, status, collection, type, freshness, sensitivity and tag | Built | `store/document_list.py` (`document_page`, `feed_of`); each facet counts over the rows the other filters keep |
| Refresh one document | Built as a sync of its source | no per-document route; a synced row's Refresh syncs the source it came from, and an uploaded file is uploaded again |
| Retire one document, and bring it back | Built | `PUT` and `DELETE /v1/items/{id}/retired` (`app.py`); a retired document stays and answers nothing |
| Filters on collection, source, tags and metadata applied to search, each base its own, in both lanes; a per-request collection | Built | `retrieval.py` (`Scope`); `store/scope.py` (`in_scope`); `store/vectors.py` (`nearest`); `schemas.py` (`SearchIn.collection`) |
| Filters from conversation variables; freshness and trust boosts | Designed, not built yet | |
| Keyword search, one per database | Built | PostgreSQL's full-text index (`store/fulltext.py`) and, on SQL Server, the word table `kb_unit_words` (`store/word_search.py`). A measurement of both on PostgreSQL decides which one stays; the shared `ops_store.dialect.full_text` is not used, since it returns no rank |
| Search on SQL Server | Built, not proven | The keyword lane reads `kb_unit_words` (`store/word_search.py`) and the meaning lane `kb_unit_vectors` (`store/vectors.py`), comparing every vector the caller may read. kb-service's whole suite has not passed on SQL Server yet, and the speed on a large base is not measured |
| Unprintable characters in a list | Known limit | A value that holds a NUL character is left out of a list sent to the database, so it matches nothing (`ops_store.dialect`) |
| Questions to fix, several bases | Known limit | When one base in a search is still waiting to be searched by word, the question is listed for none of them, including the bases that were fully searched |
| Questions to fix, model service out of reach | Known limit | The error table has no row for `models_unreachable` and `models_timeout`. A code it does not hold counts as passing, so such a search does not list its question |
| Who-can-see enforced per item | Designed, not built yet | stored, not enforced |
| Questions to fix: what a base could not answer, and answers marked wrong | Built | `kb_unanswered`, `questions.py`, `GET /v1/knowledge-bases/{id}/unanswered` |
| Query log, gap job, evals over retrieval | Designed, not built yet | |
| Draft then publish for knowledge content | Designed, not built yet | |
| Schedules on the shared job runner | Built | a pass each minute queues every due source in `kb_jobs` (`schedule.py`), and `ops_store.job_runner` works the queue (`jobs.py`) |

## The pipeline

Every source kind follows one path. Only the first two steps differ between a web page, a SharePoint file and an
upload.

```
source → fetch → snapshot → read → clean → split → enrich → embed → index → search → answer
```

| Stage | What happens | Owner |
|---|---|---|
| Source | A team says what to bring in, how often, and how to treat it | kb-service `kb_sources`, with a settings column |
| Fetch | Get each item's bytes, or learn it has not changed | the source's plugin, called through tools-service (egress check and call log apply) |
| Snapshot | Keep the fetched bytes once, as a file | files-service, purpose `knowledge_snapshot` |
| Read | Turn a file into pages, text, headings, tables and form fields. On a web page, a comparison drawn with boxes becomes a table, answers the page publishes for its folded questions are read, and a copy shown only on phones is left out | documents-service reading step; kb-service parses no bytes |
| Clean | Drop page furniture, boilerplate and repeats; normalise text | `ops_ingest` clean strategy, applied per source |
| Split | Cut the reading into passages a search can return | `ops_ingest.split`, applied per source |
| Enrich | Write likely questions per passage; draft question-and-answer pairs | `ops_ingest.split` AI steps, through `ops_service_kit.model_calls` |
| Embed | Turn each index unit into a vector | models-service, through `model_calls` |
| Index | Store what is searched, pointing at what is cited | kb-service `kb_units`, `kb_unit_vectors`, `kb_unit_words` |
| Search | Find the best passages for a question | kb-service, behind the Retriever port |
| Answer | Write the answer from the passages, with citations, or withhold it | the agent kernel |

Because every item has a snapshot, a re-index never fetches from the web or the app again.

## Data model

| Table | What it holds | Built |
|---|---|---|
| `kb_bases` | A knowledge base, its owner, team and retrieval settings | Yes |
| `kb_sources` | A source, its kind, `settings` (every stage's settings) and health | Yes |
| `kb_base_sources` | Which bases read which sources | Yes |
| `kb_items`, `kb_item_versions` | Items and their versions; `indexed_with` is the digest of the settings an item was built under, and `page_readers` how each page of a read file was read, which a citation shows without asking documents-service (null for items indexed before 2026-12-07, which ask it until their next index) | Yes |
| `kb_chunks` | Passages, the unit a search returns and an answer cites | Yes |
| `kb_units` | Index units of a passage: its own text with context header, its children, its likely questions, its approved FAQ pairs; full-text vector | Yes |
| `kb_unit_words` | Each unit's words, stemmed as English, with how often each is in the heading and in the text. On SQL Server it is stored with the unit, the keyword lane reads it, and the `kb_words` background process fills units stored before the table. On PostgreSQL nothing reads it, so it stays empty unless `OPS_KB_WORD_TABLE` is on | Yes |
| `kb_unit_vectors` | Each unit's embedding, with the model and width it was made with (pgvector on PostgreSQL, `VECTOR(1536)` padded with zeros on SQL Server) | Yes |
| `kb_changes` | Version replacements and FAQ drafts awaiting review | Yes |
| `kb_runs` | Each sync or rebuild run with counts and model spend | Yes |
| `kb_outbox` | Audit entries and events, delivered by a relay | Yes |
| `kb_jobs` | Queued and running syncs, rebuilds and clean-ups, one row per job | Yes |
| `kb_unanswered` | Questions a base could not answer and answers marked wrong, masked, one row per question with a count and no asker; expires 90 days after it was last asked | Yes |
| `kb_item_flags` | A person's note that a document is outdated or needs a check, open until resolved or dismissed | Yes |
| `kb_queries` | Each question, masked: rewrite, lanes run, top score, answered or withheld and why, passages cited; kept 90 days | No |

## Settings of a base

A base's settings are five sections. `PATCH /v1/knowledge-bases/{id}` takes any of them; the keys sent change and the
rest of that section and the other sections stay. A key a section does not keep, or a value out of range, is 400
`invalid_settings`, so no caller saves a value nothing reads. Retrieval sits in the base's `retrieval` column, the
other four in its `settings` column (kb_0024); null reads as the defaults.

| Section | Holds | Default | Who reads it |
|---|---|---|---|
| `retrieval` | Mode, weight, rerank, rewrite and its instruction and model, passages returned and passages per document, keyword and meaning floors (with rerank on, a passage under its floor returns only when scored 6 or more), the higher floors at which a passage answers, the lowest rank score; the scope (`scopeCollections`, `scopeSourceIds`), `tagsInclude`, `tagsExclude`, `includeUntagged`, metadata `filters` | Hybrid, 0.6, 8 passages, 3 per document, floors 0.5 and 0.38, answer floors 0.65 and 0.45, lowest rank score 1, no scope | The search: both lanes keep each base's passages within its scope (`store/scope.py` `in_scope`) |
| `answer` | `shape` (`answer_with_citations` or `chunks`), `withholdUncited`, `declineOtherSubjects`, `noAnswerMessage` | An answer with citations, withheld when uncited; a question naming a subject no cited passage mentions declined (`declineOtherSubjects`, `query_steps.py` `names_absent`; it reads English nouns, so a base in another language turns it off) | The query route: with `answer_with_citations` a chat model (the base's `queryModel`, else the environment's `kb_query_alias`) writes the answer from the passages, held to the kernel's rule (`BaseAnswer.withheld`); when no model can, the passages come back as `chunks` with `answerSkipped` (`no_query_model`, `timeout`, `model_unavailable: <code>`, where `provider_unreachable` reads as an unreachable provider and `provider_timeout`, `models_timeout` and `timeout` as a slow one, `unreadable_answer`). The agents kernel, from `answers` in each search answer |
| `sync` | `changes` (`apply` or `review`), `removedAtSource` (`remove` or `keep`), `staleAfterDays`, `notifyOnFailure` | Apply, remove, 365 days, notify | Syncs of every source the base reads; served as `automation` (`act` or `suggest`). `staleAfterDays` is served, not yet read by freshness, so Settings does not show it |
| `access` | `mcp.enabled`, `mcp.toolName` | Off, `search_<slug>` | Nothing yet; the MCP search tool is not built, so Settings does not show either field |
| `sourceDefaults` | How a new source splits: `strategies`, `size`, `overlap`, `childSize`; AI steps are refused here and set per source with their estimate | At headings with context headers, 400 tokens, overlap 40, plus one piece per row for each lookup table where table rows are on (off in every install until set) | A new source created into the base copies the values that differ from the defaults; each source keeps its own copy. A base that saved the steps from before table rows reads as the current default, unless a person turned Table rows off for it (a save naming exactly those steps, kept in the base's settings and not shown); while `OPS_KB_TABLE_ROWS_DEFAULT` is off every base shows the old steps |

A base is searchable by its whole team; no narrower list of people is kept, and `access.members` is always
`{"mode": "all"}`. The model, temperature, length and instructions of an answer belong to the agent, so a base does not
keep them, nor `reranker`, `expandCount`, `asOf`, `structuredTables`, `citationStyle` or `includeChunks`. A base saved
before kb_0024 keeps those keys in its row until its next save; they are left out when read, and its answer shape and
no-answer message carry over into `answer`.

A preset given at create (`balanced`, `precise`, or `raw`, shown as "Answers with sources", "Fewer, safer answers" and "Passages only") fills every section; the values a
create sends override it, and any later patch wins. The base does not record which preset it started from.

| Preset | Passages | Keyword floor | Meaning floor | Gives back | Withholds uncited |
|---|---|---|---|---|---|
| `balanced` | 8 | 0.50 | 0.38 | Answer with citations | Yes |
| `precise` | 5 | 0.65 | 0.45 | Answer with citations | Yes |
| `raw` (Passages only) | 10 | 0.40 | 0.30 | Passages only | No |

When a source feeds several bases, its syncs follow the strictest of their sync settings: review over apply, keep over
remove, the fewest days to stale, and the failing alert sent when any base asks. A held version waits in Changes as a
pending change from the source's sync; search serves the current version until it is approved
(`POST /v1/knowledge-changes/decide`), and the same content found again, waiting or rejected, is not held twice.
A waiting change closes when a sync finds that its source holds another text, the one that answers included.
Approving it settles the document's FAQ pairs as a sync does; when the document changed or was deleted meanwhile, nothing
is indexed and the answer is 409 `document_changed`. A
removed item that is kept stays searchable and carries a warning saying its source removed it.

A pushed item (`POST /v1/sources/{id}/items`) may carry the `url` it lives at, such as a web page's address; the item
and every passage cut from it cite that `url`.

## Settings per stage

Each setting lives in the source's settings, is validated when saved (400 `invalid_settings`), and is applied by the
stage that owns it. A changed setting is compared with each item's `indexed_with`, and the re-index table below says
what runs again.

### Fetch, for web pages

The website plugin lives in the plugins repository and is pinned in `deploy/plugins.json`; its code is not in this
repository. Built here means confirmed by the plugin guide (`docs/guide/plugins.md:470-472`) or by kb-service's own
code. Rows marked "In the plugin" are the designed values, which the plugin owns and this page has not checked at
this commit.

| Setting | Options and default | Built |
|---|---|---|
| Start | One URL, a list, or a sitemap; `/sitemap.xml` and robots.txt `Sitemap:` lines found from a start URL; sitemap indexes followed one level | Yes (sitemaps and links) |
| Include and exclude | Path patterns; exclude wins | Yes (kept in the source's `config.values`) |
| Follow links | Off, or depth 1 to 5 (default 2), same host only; linked pages still pass the rules | In the plugin |
| Max pages | 1 to 5,000, default 500; a run says when the cap stopped it | In the plugin |
| robots.txt | Always obeyed for `OpsAI-Knowledge` and `*`; no setting turns it off | Yes |
| Rate | 1 request a second per host, 0.2 to 5; a slower `Crawl-delay` wins; 429 and 503 back off with `Retry-After` | Yes (one a second, crawl delay, resume after a rate limit) |
| Render JavaScript | Off by default, on per source, in a separate browser worker used only by this plugin | No; the preview flags pages that show their text only with JavaScript |
| Sign-in | None, or a header or cookie from the team's connection; secrets stay in tools-service | In the plugin |
| Allowed hosts | The start URLs' hosts only; a new host waits for the Security team under the account's `egressNewHosts` policy (register row E48) (409 `host_waiting`); private and link-local addresses refused unless allowed by name | Yes for host approval (`service.py:1008`); address refusal in the plugin |
| Preview | First 50 matched URLs, pages skipped and why, page count; nothing stored | Yes (`app.py:477`) |

### Read, clean, split, enrich

| Stage | Setting | Default |
|---|---|---|
| Read | OCR: off, auto, always | The environment's `kb_ocr` (`auto`) |
| Clean | Page furniture | On for web and connector sources, off for files |
| Clean | Main content only | On for web |
| Clean | Lines repeated across more than half a site's pages | On for web |
| Clean | Duplicates: flag or skip | Flag: search returns only the newer copy |
| Clean | Normalise (NFKC, invisible characters, whitespace) | Always |
| Clean | Texts a person left out, matched by their words in any document of the source (`cleaning.leaveOut`) | None |
| Clean | Clean with AI: sample data in pictures of a screen (`ai_clean`) | Off; approved with the other AI steps |
| Split | Preset: policy manual, help centre, rate table, email templates, custom | Help centre for web; documents (headings with context headers, and table rows) for files |
| Split | Passage size 100 to 2,000 tokens, overlap below the size | 400 and 40 |
| Split | Parent and child; table rows; context headers; keep as one passage | Per preset |
| Enrich | Likely questions, 1 to 5 per passage | Off; 3 when on |
| Enrich | FAQ drafts, up to 8 pairs per section | Off |
| Enrich | Model | The `bank-standard` alias |
| Enrich | Ceiling | $5 per run (`aiCeiling`, 0.1 to 500); $50 per environment per day (`kb_ai_daily_cap`) |
| Answer | Trust: high, normal or low for the source, and other levels by path or title (`trust`) | Normal, no exceptions |

AI steps write nothing until a person holding `knowledge.decide` in the base's team (Admin and Builder) approves them as chosen; an AI step added later is pending again. The
estimate splits up to 20 items with no model call and scales calls and tokens to the source. Past a ceiling, or with
the model down, the remaining passages are indexed without questions and the run says why. Only passages whose digest
changed are enriched again.

### Re-index

| Setting changed | What runs |
|---|---|
| Retrieval | Nothing |
| Trust | Nothing; it is read when a question is asked and applied after the rerank, to passages scored 6 or more |
| Embedding model or width for the environment | Embed again; read nothing |
| Questions or FAQ drafts turned on, or their model | Enrich and embed the new units only |
| Split | Split again from the stored reading, enrich changed passages, embed |
| Clean | Clean from the stored reading, then as split |
| OCR mode | Read the snapshot again, then as clean |
| A new reader version | Nothing, unless the source's `parsing.readAgain` is on (off by default, since reading a scan costs model calls); then as the OCR mode, at the source's next sync or rebuild. A full sync always reads again |
| Fetch settings | The next sync fetches what the new rules allow and removes what they exclude |

A rebuild runs in the background under the source's lease, reports progress in its counts and can be cancelled
(`app.py:611`).

## Schedules and change tracking

One rule decides when any source is due (`packages/ops_store/src/ops_store/schedule.py:92`), in the schedule's IANA
time zone, UTC when left out.

| Schedule | Default for |
|---|---|
| Manual | Files |
| Every 1, 2, 4, 6 or 12 hours | none |
| Daily at a time | Web, 02:00 UTC (`source_settings.py:109`) |
| Weekly on a day and time | Connectors use their manifest's schedule |

A scheduled source whose last run failed is due earlier: 15 minutes after that run, then 30, then every 60, never later
than the schedule's own time (`KnowledgeService.next_sync`, which also gives the `nextSyncAt` a source shows). A manual
schedule, a paused source, a cancelled run and an account that must be signed in again are not tried early. Only a run
moves a source's last sync and its failures: a document whose reading finishes after the run leaves both as they are.

| Source | Change check, cheapest first | Cost of an unchanged item |
|---|---|---|
| Web with a sitemap | The sitemap's lastmod against the stored one | No page request |
| Web, every page | Conditional request with ETag or If-Modified-Since | One 304 answer |
| Web, no headers | Fetch, read, clean, compare the cleaned digest | One fetch and read; no split, no model call |
| Connector | The contract's `changes` with a cursor | Not listed |
| Any item | The passage digest after splitting | Unchanged passages keep their questions and vectors |

Deletes: a web item that answers gone on two syncs in a row, or that leaves the sitemap and the rules, is removed and
its address tombstoned so a link elsewhere does not bring it back; a person can lift a tombstone. Connectors report
deletes through `deleted`, with a weekly full listing as a safety net. A removed item leaves search at once; its
snapshot is released and files-service keeps it 30 days more unless a legal hold keeps it longer.

Health per source: last good sync, days failing, runs failing in a row, needs reconnect, tombstone count, and
degraded while any of its documents failed to index (the base's rule; the state is kept, so a source can be healthy
and degraded at once); a status and reason per item; each run's trigger, counts and model spend. A reading that ends
after its sync moves that sync's counts: the item keeps the run that left it reading (`kb_items.reading_run`), so a
late failure shows Failed 1, Reading 0 on that run and on no other. The second failed run in a row writes
`knowledge.source.failing`, which agents-service records. No workflow starts from it and nobody is messaged.

## Source plugin contract

A connector is a plugin; a new one needs no kb-service code. kb-service owns the sync loop, snapshots, versions,
deletes and the schedule; a plugin owns only how to talk to its system.

| Role | Manifest tool | Returns | Required |
|---|---|---|---|
| List | `list` | Items with id, title, url, modified time, folder path and a version tag, paged by cursor | Yes |
| Fetch | `get` | Bytes, type, metadata and allowed principals; or `unchanged` when the version tag matches | Yes |
| Changes since | `changes` | Items added or changed since a cursor, and the next cursor | No; without it each sync lists everything |
| Deleted | `deleted` | Ids removed since a cursor | No; without it the weekly full listing finds deletes |
| Who can see | `allowed` on each fetched item | User and group ids from the source system | No; stored per item version, not enforced while access is team-wide |
| Pickers | `scopes` | Sites and libraries, or spaces, searched by name, for Add source | No |
| Preview | `preview` | What a source would take in; nothing stored | No |

| Plugin | Lists | Changes since | Who can see |
|---|---|---|---|
| `opsai.web` | Sitemaps, start URLs and links, after rules and robots.txt | Sitemap lastmod and conditional requests | None (public, or one sign-in) |
| SharePoint and OneDrive | Picked sites, libraries and folders through Microsoft Graph | Graph delta query per drive | Item permissions from Graph |
| Confluence Cloud and Data Center | Picked spaces' pages and attachments | CQL lastmodified after the cursor | Space and page restrictions |

## Retrieval

One search in kb-service serves every caller: grounding on each turn, the `search_knowledge` tool, the workflow
Knowledge step, the console's Test sheet and the query route. The base's retrieval settings decide how many passages return; a
caller's `limit` only caps it (`service.py:2850-2866`).

| Part | How it works | Default | Built |
|---|---|---|---|
| Keyword lane | A unit scored by the share of the question's terms it holds, with at least two shared terms when the question has two | Floor 0.5 | Yes, PostgreSQL only |
| Meaning lane | The question embedded with the environment's model, compared by cosine similarity: in pgvector with an iterative HNSW scan, on SQL Server against every vector in scope | Floor 0.38 (0.45 precise, 0.30 raw) | Yes |
| Fusion | Reciprocal rank, k = 60, weighted toward meaning; a lane that returned nothing is not fused | Weight 0.6 | Yes |
| Units to passages | A matching child, question or FAQ unit returns its passage once, naming the unit that matched | Always | Yes |
| Limit | Passages per answer, and passages of one document (`chunksPerDocument`, 1 to 5) | 8 and 3 | Yes |
| Lanes reported | Lanes asked, run and skipped with the reason (`no_embedding_model`, `no_vector_store`, `no_vectors`, `no_candidates`, `embedding_unavailable`, `no_full_text`, `words_not_ready`); `/health` counts units not embedded | Always | Yes |
| Rewrite | A model rewrites the question with the base's instruction; before and after returned | Off | Yes, with an instruction; templates with variables not built |
| Rerank | A model scores the top 20 fused passages from 0 to 10, on the query route only (the search route's callers wait 5 s and scoring took 3 to 4 s); past 6 s the fused order stands | On | Yes |
| Filters | Collection, source, tags in and out, untagged, metadata conditions (`is`, `is_not`, `one_of`, `before`, `after`, `exists`, compared as text, by code point; an empty `one_of` matches nothing), in both lanes, per base; a request may add one collection; later from conversation variables | None | Yes |
| Freshness and trust | A verified item raised a little; an item from a source failing 7 days or more lowered a little; nothing excluded | On | No |

Several bases in one search each keep their own lanes, floors, weight and limits; the call returns at most its `limit`,
else the largest base's.
Rerank and rewrite run through models-service on the base's `queryModel` alias or the environment's `kb_query_alias`
(`bank-standard`); a step whose model cannot answer leaves the search as it would have been and says why, so a search
never fails because a model did.

Embedding settings, one alias per environment (models-service resolves it to a model per account):

| Setting | Default | Rule |
|---|---|---|
| `OPS_EMBEDDING_ALIAS` | `bank-embed` | Every unit embedded with it |
| `OPS_EMBEDDING_WIDTH` | 1536 | Refused at start above 1,998 (`settings.py:39`, `:483-488`), the pgvector HNSW limit; above 1,536 on SQL Server, the width of its column |

models-service creates the alias at start-up when it is missing (`write_embedding_alias` in `shared_default.py`), on the shared connection with `OPS_PROVIDER_EMBEDDING_MODEL_ID`'s model, priced from the catalogue's `embeddings` section. models-service resolves the alias per account, so the embedder keeps, per account, the model of that account's last reply (`served` in `embedding.py`, read with `model_of_account`) and never one model for the process. Each refusal of the alias is kept per account on the embedder (`refused` in `embedding.py`) until a call answers; while nothing is embedded, search skips the meaning lane with `embedding_unavailable: <code>` rather than `no_vectors`, and the base's `embedding.refusal` carries the code for its Settings tab. A source's AI step and the query steps name `bank-standard`, which only development defines; both fall back to `default` on `alias_not_found` (`model_calls.py`).

Search and card settings, also per environment:

| Setting | Default | Rule |
|---|---|---|
| `OPS_KB_RERANK_TIE` | 0.5 | Rerank scores less than this below the best are one fit, ordered by fused score (`order_by_band`) |
| `OPS_KB_WORD_TABLE` | false | Whether PostgreSQL fills `kb_unit_words`, for measuring the two keyword searches; SQL Server always fills it |
| `OPS_KB_SCORES_KEPT_DAYS` | 30 | Cached rerank scores older than this are deleted by the knowledge schedule |
| `OPS_KB_CARD__PIECES`, `__CHARS`, `__CLAIMS`, `__MAX_TOKENS` | 12, 6000, 8, 4000 | What the card's model reads and how many claims a card keeps (`cards.py`) |

A model or width change embeds every unit again and reads no file again, in the background. Vectors record the model that served them (models-service names it in each embeddings reply), so a new version of the alias on another model (Settings, Model aliases) counts as a change too; the first search or embedding pass of an account after the move gets a reply naming the new model for that account (another account's reply changes nothing for it), and the next `kb_embed` beat embeds that account's units again. Vectors stored before replies named the model are keyed by the alias name and are embedded again at the first beat (or reseed). Units a sync could not embed are picked up
by the `kb_embed` background process (`embed_all` in `embedding.py`).

Answers are written by the kernel. While a search runs, the kernel sends a `retrieving` status
(`kernel.py:977`) that voice and chat agents speak as "checking our documents". Every caller gets one passage shape:
heading path, page, version, url, verified, the snapshot's file id, and "read by OCR" when the page's OCR confidence
is low. The designed grounding rule withholds an answer with no passage above the threshold or with no citation, and
shows the reason; it is not built.

## FAQs

| | Likely questions | FAQ drafts |
|---|---|---|
| What the model writes | 1 to 5 questions a passage answers | Question-and-answer pairs per section, up to 8, each quoting the exact words it came from; a pair quoting text not in its section is dropped |
| Stored as | `kb_units` of kind `question`, pointing at the passage | A change with origin `generated_faq`; on approval a unit of kind `faq` of the passage holding its quote |
| Review | None; questions help search and never reach the answer | Approve, edit or reject, one or many, in the Changes queue beside the source passage |
| Search returns and cites | The passage | The source passage, with the approved question as its best match |
| When it runs | At sync, for passages whose digest changed | At sync, for sections whose text changed; their pending drafts are superseded and approved pairs marked `source_changed` |

The Changes queue is the one place knowledge content is reviewed; FAQ drafts are one origin there.

## Quality loop

The list of questions to fix is built (`kb_unanswered`); the other parts are designed, not built yet.

| Part | What it does | Owner |
|---|---|---|
| Query log | `kb_queries`, kept 90 days | kb-service |
| Stats | Answer rate, withheld rate, use per source and per item, on the base's Overview | kb-service |
| Questions to fix | Built: questions that found nothing, withheld answers and answers marked wrong, one row per base and question with a count. Grouping by meaning is not built | kb-service |
| Gap job | Nightly, per group: a new item, an edit, a duplicate to merge, or a contradiction, each as a draft in the Changes queue | a job on the one schedule rule |
| Evals | A question set per base with expected items: hit at 5, mean reciprocal rank and faithfulness per settings version; the judge sees each turn's question and the passages used | the platform eval runner |

## Adding data in the console

A base opens on Documents, which lists every document as Uploaded or Synced. Sources lists what keeps feeding the
base: websites, apps and pushes. kb-service decides which is which, by the kind of source (`feed_of` in
`store/document_list.py`), and sends it as `feed` on each document and source.

One Add data source menu, on Documents and on Sources, opens what exists for each kind
(`apps/console/src/components/knowledge/add-data-source.tsx`):

| Menu item | Opens |
|---|---|
| Files, A folder | Add files: FileUpload with its folder option; a file that cannot be read is listed and the rest go in |
| Website or sitemap, Pushed by API | Add source at step 2 with that kind chosen |
| From your apps | Add source at step 1 |
| Typed text | Add page |
| Attach an existing source | Attach sources |

Files and folders dropped anywhere on the Documents tab open Add files with them listed
(`components/shared/page-drop-target.tsx`); dropped folders are walked to the files inside. A member sees the table
and Test only.

## Add source in the console

Three steps at one width, with the footer pinned while the body scrolls: Source (with an inline connect when the app
is not connected), What to include (scope, include and exclude rules, live preview), and Review (schedule, the
questions and FAQ drafts switches with the cost estimate, the defaults, an Edit link per section, and Create and
sync). There is no Save draft; closing with changes asks first. Reading, cleaning, splitting and metadata take their
preset's defaults and are changed later on the source's Settings. After Create and sync a toast offers View source,
the first sync starts at once and its progress shows on the Sources tab.

## Scale and cost

Basis: 300 new or changed documents a day, 8 pages each, so 2,400 pages; 700 to 1,500 tokens a page; 400-token
passages, so 4,800 to 9,600 passages a day; 500 to 5,000 questions a day. Prices are list prices and need a check before
budgeting.

| Item | Billed or used | Low a day | High a day |
|---|---|---|---|
| Embeddings | Model tokens | $0.04 | $0.60 |
| Likely questions, on for every source | Model tokens | $0.53 | $11.50 |
| FAQ drafts, on for every source | Model tokens | $0.35 | $10.80 |
| Rerank | Model tokens per answered question; an estimate of $0.04 to $0.25 per 100 questions, not yet measured | $0.50 | $35 |
| Query embedding and rewrite | Model tokens per question | under $0.01 | $0.40 |
| Crawl, plain pages | Service CPU; a 2,000-page site checked daily at 1 request a second takes about 33 minutes | $0 | $0 |
| Crawl, rendered pages | 2 to 6 seconds and 200 to 300 MB per page; shows as machine size | $0 | $0 |
| Snapshots | Storage: 20 to 200 KB a page, 0.5 to 5 MB an attached document | 6 MB | 600 MB |
| Vectors | 1,536 dimensions at 4 bytes, before the HNSW index (1.5 to 2 times more) | 30 MB | 240 MB |

With every switch on, model spend is about $1.40 to $58 a day; with the defaults (questions and drafts off, rerank on),
about $0.05 to $1 a day. Each run records its real spend.
