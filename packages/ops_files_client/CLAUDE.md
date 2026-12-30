# ops_files_client: working rules

Status: current.

The typed client other services use to store, read and reference file bytes in files-service by file id, over
`/v1/files` with a service token naming the tenant and team. It does not import `ops_files`: files-service's code
belongs to files-service. Usage example: [README.md](README.md). Package rules and test commands:
[../CLAUDE.md](../CLAUDE.md); repo-wide rules: [../../CLAUDE.md](../../CLAUDE.md#folder-guides).

| Item | Detail |
|---|---|
| Public API | `FilesClient` (`from_settings`, `write`, `get`, `find`, `stream`, `read`, `attach`, `set_data`, `detach`, `report_scan`, `aclose`), `FileInfo`, `StoredFile`, `FileScan`, `FilesRefused`, `FileNotFound`, `FileNotReady` |
| Contract | Every call names the tenant and team; files-service answers 404 for another tenant's or team's file, so a stray id reveals nothing. Bytes are readable only once scanned clean (`FileNotReady` before). Response models ignore unknown fields, so a newer files-service never breaks an older caller |
| Test double | `ops_files_client.testing`: files-service's routes on an httpx `MockTransport`, so a service's tests never boot files-service. Each route answers 403 `scope_required` to a token without the `files:<action>` in `ROUTE_SCOPES`; `client(scopes=...)` claims what the service under test claims |
| Depends on | `ops_identity` (`ServiceClient`), `ops_service_kit` |
| Used by | agents-service, documents-service, kb-service, tools-service |
| Tests | `make test PKG=packages/ops_files_client`: the client built from settings, and the fake refusing a token without the route's scope. files-service's `services/files-service/tests/test_fake_scopes_match.py` keeps `ROUTE_SCOPES` equal to the service; the callers' suites cover the rest |
| Lint, types | `uv run ruff check packages/ops_files_client`, `uv run pyright packages/ops_files_client` |

A hand-written client until clients are generated from each service's `openapi.json`. Routes:
`services/files-service/openapi.json`; docs: [docs/services/files-service/overview.md](../../docs/services/files-service/overview.md).

## Known traps

- A route added to the fake => add its row to `ROUTE_SCOPES` with the action files-service's `service_scope(...)` gives it, or the fake answers it to any token; `services/files-service/tests/test_fake_scopes_match.py` sends every row to the real app
- A caller's test passes with `client()` but the service is refused in a deployment => build the client with the `scopes=[...]` list the service's `FilesClient.from_settings` claims, so the test holds the same token

## Engineering standards

The rules the code in this folder is held to, each with a real example from this repository and the check that
enforces it: [layers and ownership](../../docs/architecture/standards/layers.md) (`LY1` to `LY10`), [configuration](../../docs/architecture/standards/configuration.md) (`CF1` to `CF6`). The index of every rule is
[engineering standards](../../docs/architecture/engineering-standards.md); a review cites the rule id.
