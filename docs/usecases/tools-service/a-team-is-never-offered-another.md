# A team is never offered another team's tool

Status: passing. Id: `uc-995`. Service: `tools-service`. Layers: api.

Short title: A team is never offered another team's tool

## Story

As a builder in Card Services, I want the tools my agents may be granted to be only my team's and the workspace's, so
that a tool Lending Ops built for its own agents never appears in my list or answers my questions about it.

## People

| Person | Role | Does what |
|---|---|---|
| Lending Ops builder | builder | Publishes a tool for the Lending Ops team |
| Card Services builder | builder | Lists the tools an agent of Card Services may be granted |

## In this example

In this example we will publish a read tool in Lending Ops, then list the grantable tools as agents-service does for
Lending Ops, for Card Services and for a request that names no team. It assumes the tools service on a fresh database,
and the script starts agents-service beside it because Security decides the tool's review there.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | Lending Ops lists its own tool and can read its access class | api | 2, 4 | 2 |
| S2 | Card Services is not offered Lending Ops' tool, and asking for it by name answers not found | api | 3, 5 | 3 |
| S3 | A request that names no team is not offered a team's tool, and asking for it by name answers not found | api | 6, 7 | 6 |
| S4 | A request that names no team is still offered the workspace's own tools and can read their access | api | 8, 9 | 8 |
| S5 | A request that names no team can neither call a team's tool nor have the gateway decide it, and can still reach the workspace's own | api | 10, 11, 12 | 10 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL and OPA | `make db-up` |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | The Lending Ops builder publishes a read tool, and reads the module back | The module is published and holds the tool |
| 2 | The grantable list for Lending Ops | The tool is listed |
| 3 | The grantable list for Card Services | The tool is not listed |
| 4 | Lending Ops asks for the tool's access by name | 200 |
| 5 | Card Services asks for the tool's access by name | 404, as for an unknown tool |
| 6 | The grantable list for a request that names no team | The tool is not listed |
| 7 | A request that names no team asks for the tool's access by name | 404, as for an unknown tool |
| 8 | The grantable list for a request that names no team | The workspace's own tools (the seed's module with no team) are listed |
| 9 | A request that names no team asks for one of those tools' access by name | 200 |
| 10 | A request that names no team calls the Lending Ops tool by name, with an empty input | 403 `team_forbidden`, before the tool's own input check |
| 11 | The same request asks the gateway to decide that call | Verdict `refuse`, code `team_forbidden` |
| 12 | The same request calls one of the workspace's own tools | Not refused as `team_forbidden` |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `tools-service/scripts/test-uc-995-api.py` | passing: 13 of 13 checks |

## Non-vacuous check

Each way the no-team filter (`team_view` in `services/tools-service/src/ops_tools/app.py`) can go wrong turns a step
red. The first two rows were seen on the cloud box and the third on a local stack, with the file restored afterwards.

| The filter | Red steps | Output line |
|---|---|---|
| Returns every module, as before the fix | 6, 7 | `FAIL 7 a request naming no team is told the tool is not registered: 200` |
| Returns no module at all | 8, 9, 12 | `FAIL 8 a request naming no team is still offered the workspace's own tools: []` |
| Is not applied to a call or a decision, as before the fix | 10, 11 | `FAIL 10 a request naming no team cannot call the team's tool: ... "code":"invalid_input" ...` (the call reached the tool's own input check) |

Steps 3 and 5 fail if a fix opens the list to everyone instead of closing it. Steps 10 and 11 were red with `team_view` taken out and green with it back (13 of 13); step 12 passes either way.
