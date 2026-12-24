# Search several knowledge bases in one call

Status: draft. Id: `uc-kb-4`. Service: `kb-service`. Layers: api, ui.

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

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | | service and tool tests only; no script yet |
| ui | | steps walked; no script yet |
