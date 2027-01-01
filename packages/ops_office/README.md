# ops_office

Office files made from written items, with no storage and no web framework.

```python
from ops_document_model.slides import slides_of
from ops_office.slides_file import Deck, build

data = build(Deck(title="Offer", slides=slides_of("Offer", pieces)))
```

Working rules: [CLAUDE.md](CLAUDE.md). Docs: [docs/packages/ops_office/overview.md](../../docs/packages/ops_office/overview.md).
