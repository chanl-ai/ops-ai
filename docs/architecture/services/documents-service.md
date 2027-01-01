# documents-service: owner, contracts, invariants, traps

Status: current. Facts come from the code and docs cited on each line. Working rules:
[services/documents-service/CLAUDE.md](../../../services/documents-service/CLAUDE.md); `CLAUDE.md` below is that file.

## Owner

| What | Source |
|---|---|
| What is read from a file: readings (once per team, shared), extractions with value, confidence, page and quote, corrections, classification, document types with versions, samples and templates | `CLAUDE.md:5-10`; `docs/architecture/service-map.md:25` |
| Downloads of written documents: the Word file of one version, made as a queued job for the person who asked. PDF is not offered yet | `services/documents-service/src/ops_documents/exports.py` |
| Never file bytes | `CLAUDE.md:10-12` |

## Contracts

| Contract | Fact | Source |
|---|---|---|
| Files | Reads bytes through files-service as the caller's team; a file the team cannot see is 404, an unscanned one refused | `CLAUDE.md:10-12`; `docs/architecture/service-map.md:48` |
| Acting for a person | A download job asks platform-service for a 60-second acting-for token for Files and reads the document, its pictures and hands the file back as that person | `exports.py`; [roles and permissions](../roles-and-permissions.md) |
| Models | Classify, extract and the one re-read of failed fields through models-service on its own key | `docs/architecture/service-map.md:49` |
| Platform | Reads the workspace floor and the team's `pageImages` policy live; unreadable counts as off | `docs/architecture/service-map.md:50` |
| Events out | `extraction.corrected`, `extraction.finished`, `extraction.read`, `reading.finished`, `reading.failed`, `split.finished` | `docs/architecture/service-map.md` (events table); `docs/services/documents-service/overview.md` (`extraction.finished`) |
| Events in | `file.deleted` removes the derived layout, extractions and samples | `docs/architecture/service-map.md:51` |

## Invariants that must hold

| Invariant | Source |
|---|---|
| Bytes are read through files-service on every request; nothing is copied to a second store | `CLAUDE.md:60` |
| A value carries its page, quote and confidence; a field below the floor goes to a person | `CLAUDE.md:61` |
| A document type is a versioned record, never code | `CLAUDE.md:62` |
| Fixture documents are synthetic, never a real customer's | `CLAUDE.md:63` |

## Known traps

| Trigger | What to do | Source |
|---|---|---|
| A migration that makes SQL Server team functions | Name `ops_documents_system` | `CLAUDE.md:67` |
| A queue that reads in the background | Hold `supervisor()` in the lifespan | `CLAUDE.md:68` |
| A cancelled or unreadable extraction | Settle it as failed so a retry runs | `CLAUDE.md:69` |
| A list route that accepts `search` | Pass the search columns to `list_page` | `CLAUDE.md:70` |
| A reply that gains a field | Update `tests/fixtures/reply-pins.json` and read the diff | `CLAUDE.md:71` |
| A fixture script that needs byte-stable PDFs | Pass `invariant=1` to its `Canvas` | `CLAUDE.md:73` |
| A new `GET` route | Add its `budgets.toml` row | `CLAUDE.md:72` |
