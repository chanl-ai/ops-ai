# An agent narrows its knowledge search to one collection

Status: current. Id: `uc-1242`. Service: `kb-service`. Layers: api.

Short title: An agent narrows its knowledge search to one collection

## Story

As a builder, I want an agent's knowledge search to take a collection and a limit so that it reads only the sources
that fit the question.

## People

| Person | Role | Does what |
|---|---|---|
| James Richardson | builder | Makes the base, its two sources and the agent, and asks |

## In this example

In this example a fees knowledge base has two sources, one in the collection `wires` and one in `cards`, each with a
page about a fee. An agent's search that names no collection returns both pages; the same search narrowed to `wires`
returns the wire page alone. A limit of 1 returns one passage, and a limit of 0 or 21 is refused.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A builder files two sources of one base in two collections | api | 1 | 1 |
| S2 | An agent's search narrowed to a collection returns that collection's page alone | api | 2, 3, 4 | 3 |
| S3 | An agent's search takes a limit from 1 to 20 and refuses any other | api | 5, 6 | 6 |

## Preconditions

| Needs | How |
|---|---|
| The running stack on the scripted model | `make up` |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Make a base with two sources, in collections `wires` and `cards`, each with one page | Each source returns its collection |
| 2 | An agent searches the base, naming no collection | Both pages return |
| 3 | The same search with `collection` set to `wires` | Only the wire page returns |
| 4 | The same search with `collection` set to `cards` | Only the card page returns |
| 5 | The same search with `limit` 1 | One passage returns |
| 6 | The same search with `limit` 0, then 21 | Each is refused in words that name `limit`, with no passage |
| 7 | The run ends | Everything it made is gone from the team |

The tool's `collections` input names knowledge bases; `collection` is the label a source carries inside one.

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `kb-service/scripts/test-uc-1242-api.py` | passing |

## Non-vacuous check

Step 2 pairs with steps 3 and 4: the search that names no collection returns both pages, so one page alone in step 3
can only come from the collection reaching the knowledge service. It was seen failing in the tool's own test, where a
call with a collection reached the knowledge service without it.
