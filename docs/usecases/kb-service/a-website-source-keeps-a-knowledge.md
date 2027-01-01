# A website source keeps a knowledge base current, and answers cite it

Status: current. Id: `uc-675`. Service: `kb-service`. Layers: api, sdk, cli.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A builder adds a website with include and exclude rules, previews what it would fetch, and nothing is stored until it is created | api | 1, 2 | 1 |
| S2 | The first sync takes in the pages the rules and robots.txt allow, and a re-sync fetches only the page that changed | api | 3-5 | 4 |
| S3 | A page deleted at the site leaves search, at once when its sitemap drops it, after a second miss when it still lists it; a site that fails loses none | api | 6, 7 | 7 |
| S4 | Search runs by meaning and keywords and says so; an agent cites a crawled page, and an agent not given the base cannot search it | api | 8-10 | 10 |
| S5 | With likely questions and FAQ drafts approved, an approved pair answers its question and cites the passage it came from | api | 11-13 | 13 |
| S6 | The repo's own docs site, which has no sitemap, is crawled by its links and answers a question (when `OPS_DOCS_SITE_URL` names it running) | api | 14 | 14 |
| S7 | A developer drives the new knowledge routes from the Python and TypeScript SDKs | sdk | 15-20 | 20 |
| S8 | A developer makes a website source with `opsai kb add-source`, and its yes/no and number inputs keep their types | cli | 21-23 | 21 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL with pgvector, and OPA | `make db-up` on the pgvector image (`make db-move-image` moves an older stack), or `OPS_PG_PORT=<port>` naming another pgvector server |
| The website plugin | Built in: `builtin-plugins/ops_plugin_web` of this checkout, the copy every stack ships |
| A help centre to crawl | `docs/usecases/lib/fake_help_site.py`: https as `help.northbank.test` on this machine's private address, with robots.txt refusing `/admin/`, a sitemap index, lastmod dates, ETags, menus and footers around each article |
| Models | models-service's scripted aliases (embeddings on `bank-embed`) and a fake OpenAI with two rules: the questions step and the FAQ drafts step, each answering from the section its prompt names. No provider is called |

Run: `make usecase-test UC=uc-675 LAYER=api`.

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 0a | A builder adds the site, whose host the account has not listed, with sync on; then syncs and previews | The source lists `waitingHosts` help.northbank.test; sync and preview answer 409 `host_waiting` (Waiting for an admin to approve help.northbank.test); the site gets no request |
| 0b | An admin lists the host on the Egress list, then the source syncs | Three pages indexed; `waitingHosts` empty |
| 1 | Preview the site with include `/lending/**`, `/cards/**` and exclude `/archive/**` | Each page with its outcome: the payment holidays page will be fetched, the archive page is excluded by its rule; no source is stored |
| 2 | Create the source into a new knowledge base | `kind` web, `scopeSummary` help.northbank.test |
| 3 | Sync | Three pages indexed; the excluded page and the robots.txt-refused page are never requested |
| 4 | Change one page and its lastmod, sync again | Only that page is requested; one upserted |
| 5 | Ask about the change | The citation quotes the new text |
| 5b | The sitemap answers 500, sync | The run ends partial and says the sitemap answered 500; no page is removed |
| 6 | Delete a page and drop it from the sitemap, sync | It leaves the items and search on that sync |
| 7 | A listed page answers 404 on two syncs | Still there after the first, removed and tombstoned after the second |
| 8 | Read the query's lanes | Keyword and meaning both ran; none skipped |
| 8b | Read the query's passages | At least one passage was found by the meaning lane, also on the scripted embedding model |
| 9 | An agent given the base answers in chat | Its citation names the crawled page |
| 10 | An agent not given the base opens a chat on it | Refused: it cannot search that base |
| 11 | Turn on likely questions and FAQ drafts, read the estimate, approve | The estimate counts calls with no model called; the rebuild that follows records model calls |
| 12 | Read the Changes queue | FAQ drafts wait, each with the passage it quotes as `before` |
| 13 | Approve a draft and search its question | The passage returned is matched by the pair (`faq`), on the page it came from, holding the quote |
| 13a | Approve the same draft again, then reject it | The second approval changes nothing; the rejection is a 409 that names the draft (`details.refused`) |
| 14 | With the docs site running (`npx next dev -p <port>` in `apps/docs`, `OPS_DOCS_SITE_URL=http://127.0.0.1:<port>`), crawl it from `/docs` by links, two deep, at most 25 pages, and ask about it | At least five pages indexed; the answer cites one of them |
| 15 | Python SDK: list source kinds | Files first, with its defaults (a manual schedule) |
| 16 | Python SDK: save a weekly schedule and the FAQ drafts step, read the estimate | The schedule and a next sync time come back; the estimate has calls and its basis |
| 17 | Python SDK: approve the AI steps, edit a draft, approve the drafts in one call | The edit keeps the draft pending; the decision approves them all |
| 17a | Python SDK: reject the drafts just approved | A `Conflict` whose `details` name every one as refused; they stay approved |
| 18 | Python SDK: search the base | Keyword and meaning ran; a passage matched by the approved pair |
| 19 | Python SDK: list the source's tombstones | An empty list |
| 20 | TypeScript SDK (built from `sdk/typescript`): source kinds, a search, the decided drafts | The same answers through the other SDK |
| 21 | `opsai kb add-source "Help site" --kb <base> --plugin opsai.web --source site --value start=<site> --value follow_links=true --value max_pages=2 --value rate=20`, then `opsai kb source` | The source is made; its values hold `follow_links` true, `max_pages` 2 and `rate` 20 as a yes/no and numbers, and `start` as a list |
| 22 | `opsai kb sync <source>`, then `opsai kb items <source>` | The sync follows the site's links and stops at two pages |
| 23 | The same `add-source` with `--value max_pages=many` | Exits non-zero naming `max_pages`; `opsai kb sources` lists no new source |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `kb-service/scripts/test-uc-675-api.py` | passing |
| sdk | `kb-service/scripts/test-uc-675-sdk.py` | passing |
| cli | `kb-service/scripts/test-uc-675-cli.py` | passing |

## Non-vacuous check

Step 7 fails when a page that answers 404 once is removed at once, or never. Step 14 failed while the reader took Tailwind's `[--fd-sidebar-width:0px]` for a sidebar: every docs page cleaned to nothing. Step 1 failed (503 `preview_failed`)
while kb-service called tools-service with the run environment `production`, which tools-service refuses, so every
plugin call of every app source failed: seen red on the first run of this script, then green once kb-service sent
`live`.
