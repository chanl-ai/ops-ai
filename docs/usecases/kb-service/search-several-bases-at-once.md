# Search several knowledge bases in one call

Status: draft. Id: `uc-kb-4`. Service: `kb-service`. Layers: api, sdk, cli, ui.

Short title: One search over several bases

## Story

As a builder, I want each knowledge base to keep its own floors and limit when an agent searches several, so that a
strict base stays strict beside a loose one.

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Admin gives one base a high minimum score and another a low one, and gives an agent both | Both are listed on the agent's Knowledge tab, with the line saying up to 10 are searched in one call |
| 2 | Admin asks a question the strict base only half matches | The answer cites the loose base only |
| 3 | Admin sets one base to return 1 chunk and asks a question both bases answer | At most one citation comes from that base |
| 4 | Admin renames one base a workflow step names, then runs the step | The other base is searched and the run names the one not found |
| 5 | Viewer asks the same questions | The same citations, each naming its base |
| 6 | Steps 1 and 2 at 1440 and 390 wide | Nothing is clipped |
| 7 | SDK: `ops.knowledge.search({"kbIds": [strict, loose], "question": question})`, with step 2's question | Passages from the loose base only, each naming its base |
| 8 | CLI: `ops-ai kb search <base> <question>` on each base in turn | The strict base answers nothing and the loose base answers |

## Gaps

| Gap | Card |
|---|---|
| The CLI cannot search several knowledge bases in one command yet | card: to file |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `kb-service/scripts/test-uc-kb-4-api.py` | passes on a local stack |
| sdk | `kb-service/scripts/test-uc-kb-4-sdk.py` | step 7; written, not yet run |
| cli | `kb-service/scripts/test-uc-kb-4-cli.py` | step 8; written, not yet run |
| ui | `kb-service/scripts/test-uc-kb-4-ui.mjs` | steps 1, 4 (the editor only) and 6; written, not yet run |
