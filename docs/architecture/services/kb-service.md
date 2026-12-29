# kb-service: owner, contracts, invariants, traps

Status: current. Facts come from the code and docs cited on each line. Working rules:
[services/kb-service/CLAUDE.md](../../../services/kb-service/CLAUDE.md); `CLAUDE.md` below is that file and `TRAPS.md` the one beside it.

## Owner

| What | Source |
|---|---|
| Knowledge bases, their sources, sync runs, documents and versions, chunks with page and section, change rows and cited retrieval | `CLAUDE.md:5-8`; `docs/architecture/service-map.md:23` |
| Not agents or their grants: "used by" asks agents-service | `CLAUDE.md:13` |
| Holds file ids, not bytes, except typed-text and push-source items and the dev seed | `CLAUDE.md:11-12` |

## Contracts

| Contract | Fact | Source |
|---|---|---|
| Files | Knowledge uploads are stored as files through `ops_files_client` with `files:write` | `docs/architecture/service-map.md:54` |
| Readings | A file source's files are read by documents-service, then split with `packages/ops_ingest`; kb-service hears `reading.finished` and `reading.failed` | `CLAUDE.md:9-11`; `docs/architecture/service-map.md` (events table) |
| Models | Calls go through models-service | `docs/architecture/service-map.md:59` |
| Audit | Delivered to platform-service through the outbox relay | `docs/architecture/service-map.md:53` |

## Invariants that must hold

| Invariant | Source |
|---|---|
| A base, its sources and all under them belong to one team, held by row security; another team's id answers 404 or 409 without naming a team | `CLAUDE.md:62` |
| A file added to a source is the team's and scanned clean; adding it records a reference | `CLAUDE.md:63` |
| Below the score floor nothing is returned, so an unanswerable question gets no citation | `CLAUDE.md:64` |
| A known name with new content is its next version, written in the transaction that withdraws the old chunks | `CLAUDE.md:65` |

## Known traps

| Trigger | What to do | Source |
|---|---|---|
| A stored schedule value read in a loop | Skip a bad one per source; one raising parse ends the pass for every tenant | `TRAPS.md:3` |
| Settling or showing a reading | Use `reading_now` (`readings.py:30`); `reading` on a failed one re-reads the file and the two services loop | `TRAPS.md:4` |
| Storing why a reading failed | Fixed words per code (`READING_FAILED`, `service.py:377`); a settle write passes `only_if="reading"` | `TRAPS.md:4` |
| A reply that gains a field | `KB_REPIN=1`, read the fixture diff | `TRAPS.md:6` |
| A list route that accepts `search` | Pass the search columns to `list_page` | `TRAPS.md:11` |
| A startup probe of files-service | Short per-try timeout | `TRAPS.md:9` |
| A new `GET` route | Add its `budgets.toml` row | `TRAPS.md:11` |
