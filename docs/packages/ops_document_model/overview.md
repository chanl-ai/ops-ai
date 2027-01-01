# Document rules

Status: current.

`ops_document_model` holds the rules of written documents, decks and sheets. A rule takes values and answers values: it
reads no database, calls no service and knows no caller. The service that owns the rows calls it, and asks `can()`
itself.

| Module | Rules |
|---|---|
| `brand` | What a team's brand holds, what a team without one has, and why a value is refused |
| `slide_layouts` | The ten slide layouts: every place on a slide, what may stand there and how much. `slide-layouts.json` in the package's folder is the same list for the console's tests |
| `slides` | What a slide holds that its layout does not take, and a document as slides |

Usage and working rules: [the package](../../../packages/ops_document_model/README.md).
