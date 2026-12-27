# Clean up a knowledge base's documents

Status: draft. Id: `uc-kb-3`. Service: `kb-service`. Layers: api, cli, ui.

Short title: Retire, restore and export documents

## Story

As a builder, I want to find unowned, stale and empty documents and retire them together, so that agents stop citing
what nobody stands behind.

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Admin opens the base's Documents and each view: Empty, Unowned, Stale, Needs my check, Retired | Each view lists only its documents, with its own loading, empty and error wording |
| 2 | Admin selects two documents and sets an owner | Both show the owner; the result names each document |
| 3 | Admin selects two documents and retires them | Both leave the default view and appear under Retired |
| 4 | Admin asks an agent about a retired document's fact | The agent does not cite it |
| 5 | Admin syncs the source after changing a retired document | It stays retired |
| 6 | Admin restores it and asks again | The agent cites it; it is verified as before |
| 7 | Admin exports the list with a filter on | The file holds the filtered rows only |
| 8 | Viewer opens the same views at 1440 and 390 wide | The lists read the same; no control to select, retire or restore |
| 9 | Admin opens Documents at 390 wide | The search box is at least 200 wide and the buttons sit on their own line, covering no filter |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `kb-service/scripts/test-uc-kb-3-api.py` | passes on a local stack |
| cli | `kb-service/scripts/test-uc-kb-3-cli.py` | steps 2 to 6; passes on a local stack |
| ui | `kb-service/scripts/test-uc-kb-3-ui.mjs` | steps 2, 3 and 6 to 9; step 9 **unverified** |
