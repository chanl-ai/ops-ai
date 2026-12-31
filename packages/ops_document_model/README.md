# ops_document_model

The rules of written documents, decks and sheets, with no storage and no web framework. A service that owns the rows
calls them.

```python
from ops_document_model.brand import checked

brand = checked({"name": "Harbor", "colors": {"brand": "0B3D5C"}})
```

Working rules: [CLAUDE.md](CLAUDE.md). Docs: [docs/packages/ops_document_model/overview.md](../../docs/packages/ops_document_model/overview.md).
