# ops_office: working rules

Status: current. PowerPoint only; the Word file is still drawn in documents-service.

Makes office files from written items. Package rules and test commands: [../CLAUDE.md](../CLAUDE.md); repo-wide rules:
[../../CLAUDE.md](../../CLAUDE.md#folder-guides).

| Item | Detail |
|---|---|
| Public API | `slides_file` (`Deck`, `build`, `BadPicture`, `MIME`) |
| Contract | `build` takes values and answers a file's bytes. It reads no database, calls no service and limits neither its time nor its memory: the caller runs it in a process of its own |
| Depends on | `ops_contracts` (parts and looks), `ops_document_model` (layouts, marks, places), `python-pptx` |
| Used by | documents-service (a download as PowerPoint) |
| Tests | `make test PKG=packages/ops_office` |
| Lint, types | `uv run ruff check packages/ops_office`, `uv run pyright packages/ops_office` |

A slide's places come from `ops_document_model/slide_layouts.py`, which the screen reads too. Never write a position here.

## Engineering standards

The rules the code in this folder is held to: [layers and ownership](../../docs/architecture/standards/layers.md)
(`LY1` to `LY9`). The index of every rule is [engineering standards](../../docs/architecture/engineering-standards.md);
a review cites the rule id.
