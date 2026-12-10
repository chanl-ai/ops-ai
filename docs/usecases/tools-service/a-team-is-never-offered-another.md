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

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL and OPA | `make db-up` |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | The Lending Ops builder publishes a read tool | The module is published |
| 2 | The grantable list for Lending Ops | The tool is listed |
| 3 | The grantable list for Card Services | The tool is not listed |
| 4 | Lending Ops asks for the tool's access by name | 200 |
| 5 | Card Services asks for the tool's access by name | 404, as for an unknown tool |
| 6 | The grantable list for a request that names no team | The tool is not listed |
| 7 | A request that names no team asks for the tool's access by name | 404, as for an unknown tool |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `tools-service/scripts/test-uc-995-api.py` | passing: 8 of 8 checks on the cloud box |

## Non-vacuous check

With the no-team listing opened again (`listing_view` in `services/tools-service/src/ops_tools/app.py` returning every
module), steps 6 and 7 fail: step 7 answers 200 instead of 404. Seen red on the cloud box, then restored. Steps 3 and
5 fail if the fix opens the list to everyone instead of closing it.
