# ops_document_model: working rules

Status: current.

Rules of written documents, decks and sheets. New rules of the documents app start here; the service that owns the rows
calls them. Package rules and test commands: [../CLAUDE.md](../CLAUDE.md); repo-wide rules:
[../../CLAUDE.md](../../CLAUDE.md#folder-guides).

| Item | Detail |
|---|---|
| Public API | `brand` (`Brand`, `BrandColors`, `BrandRefused`, `checked`), `places` (`to_fill`, `ToFill`, `standing`, `carried`), `templates` (`compose`, `shown`, `checked`), `marks` (`runs`), `slides` (`layouts`, `problem`, `slides_of`) |
| Contract | A rule takes values and answers values: it reads no database, calls no service and knows no caller. Who may do a thing is the service's question, through `can()` |
| Depends on | `ops_contracts` (the shapes of parts and of a look) |
| Used by | files-service, documents-service |
| Tests | `make test PKG=packages/ops_document_model` |
| Lint, types | `uv run ruff check packages/ops_document_model`, `uv run pyright packages/ops_document_model` |

## Engineering standards

The rules the code in this folder is held to: [layers and ownership](../../docs/architecture/standards/layers.md)
(`LY1` to `LY9`). The index of every rule is [engineering standards](../../docs/architecture/engineering-standards.md);
a review cites the rule id.
