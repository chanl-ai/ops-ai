# ops_documents_client: working rules

Status: current.

documents-service's client for other services: extract a file, read its full text, and read the team's document
types, each call in the tenant and team the caller acts for, which documents-service reads from the signed token. Package
rules and test commands: [../CLAUDE.md](../CLAUDE.md); repo-wide rules: [../../CLAUDE.md](../../CLAUDE.md#folder-guides).

| Item | Detail |
|---|---|
| Public API | `DocumentsClient` (`from_settings`, `extract`, `read_text`, `document_type`, `document_types`, `template_copies`, `extraction`, `split`, `split_now`, `purge`, `aclose`), `DocumentsRefused`, `DocumentNotFound`, `READING` |
| Contract | Scopes default to `documents:view` and `documents:run`; a file over documents-service's synchronous size reads in the background, so an extraction in a `READING` state is polled |
| Test double | `ops_documents_client.testing`: the full-text read and a file's split on an httpx `MockTransport`, keeping one read per Idempotency-Key (409 on reuse with another request) and one split per file. Each route answers 403 `scope_required` to a token without the `documents:<action>` in `ROUTE_SCOPES`; `client(scopes=...)` claims what the service under test claims, `documents:view` and `documents:run` by default |
| Depends on | `ops_identity` (`ServiceClient`), `ops_service_kit` |
| Used by | agents-service, tools-service |
| Tests | `make test PKG=packages/ops_documents_client`: the types list and a 503 read as unreachable, and the fake refusing a token without the route's scope. documents-service's `services/documents-service/tests/test_fake_scopes_match.py` keeps `ROUTE_SCOPES` equal to the service; the callers' suites cover the rest |
| Lint, types | `uv run ruff check packages/ops_documents_client`, `uv run pyright packages/ops_documents_client` |

Routes: `services/documents-service/openapi.json`; docs:
[docs/services/documents-service/overview.md](../../docs/services/documents-service/overview.md).

Known traps, read before the first edit: [TRAPS.md](TRAPS.md).

## Engineering standards

The rules the code in this folder is held to, each with a real example from this repository and the check that
enforces it: [layers and ownership](../../docs/architecture/standards/layers.md) (`LY1` to `LY9`), [configuration](../../docs/architecture/standards/configuration.md) (`CF1` to `CF6`). The index of every rule is
[engineering standards](../../docs/architecture/engineering-standards.md); a review cites the rule id.
