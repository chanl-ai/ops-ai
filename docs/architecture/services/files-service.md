# files-service: owner, contracts, invariants, traps

Status: current. Facts come from the code and docs cited on each line. Working rules:
[services/files-service/CLAUDE.md](../../../services/files-service/CLAUDE.md); `CLAUDE.md` below is that file and `TRAPS.md` the one beside it.

## Owner

| What | Source |
|---|---|
| Every file byte: upload tickets, completion with type sniffing and sha256 dedupe per team, metadata, versions, references, legal holds, downloads, delete, the scan hook, each tenant's storage settings | `CLAUDE.md:5-9`; `docs/architecture/service-map.md:24` |
| Not what is read from a file: that is documents-service | `CLAUDE.md:12` |

## Contracts

| Contract | Fact | Source |
|---|---|---|
| Callers | Other services store and pass `file_id`s, through `packages/ops_files_client` with a service token | `CLAUDE.md:7-9` |
| Events out | `file.deleted`, `file.read_requested`, `watch.checked` to agents-service through its outbox; it calls nobody on delete | `CLAUDE.md:12-14`; `docs/architecture/service-map.md` (events table) |
| Watch checks | Call tools-service `POST /v1/calls` with the team's sign-in; a down tools-service ends the check refused with its place kept | `docs/architecture/service-map.md:55` |
| Backends | Local filesystem, S3, Azure Blob from `packages/ops_storage` | `CLAUDE.md:9-10` |

## Invariants that must hold

| Invariant | Source |
|---|---|
| No other service writes bytes to storage; a new caller uses `ops_files_client` | `CLAUDE.md:61` |
| Every file is the caller's team's; another team's file is missing on every route | `CLAUDE.md:62` |
| `DELETE /v1/files/{id}` is 409 while the file is referenced, held, retained or locked; downloads need a clean scan | `CLAUDE.md:63` |
| A storage settings save probes with a write, read and delete of a small object and is refused naming the purpose on failure | `CLAUDE.md:64` |
| Credentials are kept by name, sealed, never returned | `CLAUDE.md:65` |

## Known traps

| Trigger | What to do | Source |
|---|---|---|
| A migration that makes SQL Server team functions | Name `ops_files_system` in them and in the grants | `TRAPS.md:3` |
| A new table the watch check reads in the background | Grant it to the system user in `deploy/database/mssql.py` (`SYSTEM_USERS`, `:89`) | `TRAPS.md:4` |
| A watch statement in a helper | Name the team where the isolation scans look (`team_visible`) | `TRAPS.md:5` |
| A size or version skip | Key it on size and version tag together | `TRAPS.md:6` |
| A test that reads or writes `file_watches` | Use a tenant connection | `TRAPS.md:7` |
| A new `GET` route | Add its `budgets.toml` row | `TRAPS.md:11` |
