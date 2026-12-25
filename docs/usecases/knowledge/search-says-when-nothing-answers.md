# Search says when nothing answers

Status: draft. Id: `uc-1240`. Service: `kb-service`. Layers: api.

Short title: Search says when nothing answers

| Use case | |
|---|---|
| Id | `uc-1240` |
| Run it | `make usecase-test UC=uc-1240 LAYER=api` |

## Story

As a builder, I want search to say when nothing in a knowledge base answers a question so that an agent or an
application can decline instead of answering from passages on another subject.

## People

| Person | Role | Does what |
|---|---|---|
| James Richardson | builder | Makes the bases, their pages and the agent, and asks |

## In this example

In this example a payments knowledge base holds a page of wire fees and a page of wire limits. A question about the
cost of a wire finds the fees page first. A question about a football match is told that nothing answers it, by search,
by the query route and by an agent, each in the base's own words. A second base holds one longer document, to show that
its answering passage is kept and that two bases asked together both return passages.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A question the base answers finds its page first and is not called unanswered | api | 1 | 1 |
| S2 | A question on another subject is told that nothing answers it, by search, the query route and an agent | api | 2, 3 | 2 |
| S3 | The passage that answers in other words stays in the first five | api | 4 | 4 |
| S4 | Two bases asked together both return passages, and one search can be narrowed without saving | api | 5, 6 | 5 |
| S5 | No score shown is above 1 | api | 7 | 7 |

## Preconditions

| Needs | How |
|---|---|
| The running stack on the scripted model | `make up` |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Make a base with `fees.md` and `limits.md`; search `what does a wire cost` | The fees page first, `noAnswer` false |
| 2 | Search `who won the football match` | `noAnswer` true; the reply still has its lanes and its cost |
| 3 | Ask the same through the query route and through an agent on this base | Both decline in the base's no-answer message, with no citation |
| 4 | A second base with one document: one section answers in other words, two repeat the question's words; search it | The answering section is in the first five |
| 5 | Give the bases passage limits of 2 and 8 and search both together | Passages of both |
| 6 | Search both with a source filter and `limit` 3, then without them | At most 3, all from that source; then both bases again |
| 7 | Read every score of steps 1, 4 and 5 | None above 1 |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `kb-service/scripts/test-uc-1240-api.py` | draft: steps 1b, 2, 4 and 6 fail until search replies `noAnswer`, keeps each lane's first passage of a document and takes a source filter |

## Non-vacuous check

Steps 1 and 2 pair: the same base says `noAnswer` false for the wire question and true for the football question, so
neither value can be a constant. Step 6 pairs its two searches: the second returns the base the first left out.

## Gaps

| Gap | State |
|---|---|
| `noAnswer` on the search reply | not built; the query route and the agent already decline |
| The first passage of each lane kept before a document's others | not built; a document's two passages by words leave out the one that answers in other words |
| A source filter on one search | not built; `collection`, `filters` and `limit` narrow one search today |
| Search on SQL Server | one test of the service, not this use case: search names the lanes that did not run |

## Related

- [Turn on rerank and query rewrite](rerank-and-rewrite.md)
- [An agent on all team knowledge bases declines an uncited answer](an-agent-on-all-team-knowledge.md)
