# files-service: working rules

Status: current.

The files service (`ops_files`, :8750) holds every file byte in the platform. It owns upload tickets, completion
with type sniffing and sha256 dedupe per team, file metadata, versions, references from other services, legal holds,
downloads, delete, the scan hook, and each tenant's storage settings (where each upload purpose stores its bytes,
its limits and its credential). Other services store and pass `file_id`s, never bytes or storage keys, and reach it
through `packages/ops_files_client` with a service token. Storage backends (local filesystem, S3, Azure Blob) come
from `packages/ops_storage`.

What is read from a file (extractions, document types) belongs to documents-service. files-service calls no other
service when it deletes a file; it reports file events to agents-service through its outbox. Shared service rules:
[services/CLAUDE.md](../CLAUDE.md). Cross-folder rules: [root guide](../../CLAUDE.md#folder-guides).

## Code

| Path | Holds |
|---|---|
| `src/ops_files/app.py` | The FastAPI app: routes for people and the internal routes services call |
| `src/ops_files/tenant_files.py` | The hosted service's use cases, each held to the caller's tenant and team |
| `src/ops_files/service.py`, `repository.py` | `FileService`, the only code that reads or writes bytes; kept for in-process callers that have not moved to the client |
| `src/ops_files/models.py` | Domain types mirroring `apps/console/src/lib/types/files.ts` |
| `src/ops_files/settings.py`, `secrets.py` | Storage settings per purpose and storage credentials sealed with AES-256-GCM |
| `src/ops_files/sniffing.py`, `scanning.py` | What the bytes are (puremagic), and the `Scanner` contract for ClamAV, Defender or ICAP |
| `src/ops_files/store/` | All database code (`store/files.py:48` names the tenant role `ops_files_tenant`), the outbox relay, read requests |
| `migrations/` | Its own chain, version table `alembic_version_files` |
| `tests/` | Uploads, downloads, lifecycle, isolation, storage settings, the client; S3 on moto in-process, LocalStack and Azurite when running |

## Run, test, lint

From this folder (`make help` lists every target):

| Task | Command |
|---|---|
| Serve in the foreground on :8750 | `make stop` (the `make up` copy), then `make run` |
| Its tests | `make test`, or from the root `make test PKG=services/files-service` |
| One test file | `PYTEST_ADDOPTS=tests/test_sniffing.py make test`: this Makefile ignores `T=` |
| Lint, types, OpenAPI | `make lint`, `make typecheck`, `make openapi-check` (`make openapi` to regenerate) |
| Apply the chain | `make migrate` |
| Background process | `make logs FOLLOW=0`, `make health` |

The LocalStack and Azurite tests skip unless those containers answer; the commands that start them are in
[docs/services/files-service/tests.md](../../docs/services/files-service/tests.md). `make up` runs the stack's copy
with scanning off (`OPS_FILES_SCANNING=off`).

## Try it as a person

```bash
make api GET /v1/files AS=builder SVC=files Q='pageSize=5'
make api GET /v1/files/limits AS=viewer SVC=files
```

Uploads go through a presigned ticket and a second request with the bytes, so test them through a use case or the
console's `FileUpload` component rather than `make api`. Reference: [make/CLAUDE.md](../../make/CLAUDE.md).

## Rules for this service

| Rule | Detail |
|---|---|
| Bytes in one place | No other service writes bytes to storage; a new caller uses `ops_files_client` |
| Team-held | Every file is the caller's team's; another team's file is missing on every route (uc-094) |
| Delete is guarded | `DELETE /v1/files/{id}` answers 409 while the file is referenced, held, retained or locked in storage; downloads need a clean scan |
| Settings are probed | A storage settings save writes, reads and deletes a small object on every new or changed target and is refused naming the purpose when the probe fails |
| Credentials | Kept by name, sealed, never returned |

## Known traps

- A migration that makes SQL Server team functions => name the service's system user (`ops_files_system`) in them and in the grants
- A new table the watch check reads in the background => grant it to the system user in `deploy/database/mssql.py` (`SYSTEM_USERS`), or every asked check is refused
- A watch statement written in a helper => name the team where the isolation scans look (`team_visible` in the statement), or the scans go red
- A list built by walking a stored JSON column (a version's `changes`) => its order differs between PostgreSQL and SQL Server; order it by something the code holds
- A size or version skip => key it on size and version tag together; an edit at the same size is otherwise neither fetched nor reported
- A test that reads or writes `file_watches` => use a tenant connection; a bare connection sees nothing under row security
- A refusal raised from a flag computed in `who()` => `check_access_exceptions.py` fails it unless it is in the register; call `can()` where the file is known (`_owned` on `Who.person`)
- A route that lists or searches the team's files => declare `READS` (or `service_scope("view")`); a by-id read takes `team_reads=False` and leaves knowledge files to `_owned` (`can()` in `_owned` on `Who.person`)
- Upload dedupe joins a knowledge file and an attachment => the base's file answers a non-reader's upload, or an attachment closes to its sender once a base reuses it; `complete` keeps them apart (`make_available(claim=False)`)
- A new `GET` route => add its row to `budgets.toml`, and open no second transaction in its session check; `tests/test_statement_budget.py` fails any route without a row
- A store change (tables, repositories, migrations, queries) pushed after `make ci-local` alone => ci-local lists `store-mssql` as skipped, so run `deploy/database/mssql_remote.sh test services/files-service -q <tests>` before the push
- Text or a list cut as `items[start : start + length]` outside `store/` => `check_portable_store.py` reads it as a page cut in Python; keep the end offset and cut `text[start:end]`
- A new `GET /v1/files/<word>` route => include its router before `public` in `app.py`, or `/{file_id}` answers it as a file id

## Reference docs

| Doc | Covers |
|---|---|
| [docs/services/files-service/overview.md](../../docs/services/files-service/overview.md) | Purpose, routes, rules, backends |
| [docs/services/files-service/tests.md](../../docs/services/files-service/tests.md) | The test list and the backend containers |
| [docs/usecases/files-service/](../../docs/usecases/README.md) | 3 use cases |
| [openapi.json](openapi.json) | The API; `openapi-untyped.txt` lists the one untyped operation still allowed |

## Engineering standards

The rules the code in this folder is held to, each with a real example from this repository and the check that
enforces it: [layers and ownership](../../docs/architecture/standards/layers.md) (`LY1` to `LY10`), [API contracts and models](../../docs/architecture/standards/api-and-models.md) (`AP1` to `AP7`, `MD1` to `MD4`), [data access](../../docs/architecture/standards/data-access.md) (`DA1` to `DA13`), [tenant isolation and access](../../docs/architecture/standards/tenancy-and-access.md) (`TN1` to `TN5`, `AC1` to `AC5`), [errors, logging and observability](../../docs/architecture/standards/observability.md) (`OB1` to `OB6`). The index of every rule is
[engineering standards](../../docs/architecture/engineering-standards.md); a review cites the rule id.
