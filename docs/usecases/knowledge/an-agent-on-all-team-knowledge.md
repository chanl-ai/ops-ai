# An agent on all team knowledge bases declines an uncited answer

Status: current. Id: `uc-1240`. Service: `kb-service`. Layers: api.

Short title: An agent on all team knowledge bases declines an uncited answer

## Story

As a knowledge owner, I want an agent that searches every knowledge base of its team to follow each base's answer
rules so that nobody reads an answer the base's passages do not support.

## People

| Person | Role | Does what |
|---|---|---|
| James Richardson | builder | Owns the base, sets its answer rules, makes the agent and asks it |

## In this example

In this example a builder writes one page into a records desk knowledge base and sets the base to withhold an answer
that cites no passage, with its own no-answer message. An agent set to search all of its team's knowledge bases is
asked when the records room closes. The scripted model answers in words that cite nothing, so the person reads the
base's message instead.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A builder sets a base to withhold uncited answers with its own message | api | 1 | 1 |
| S2 | An agent on all team bases finds the page and is handed the base's answer rules | api | 2, 3 | 3 |
| S3 | The person reads the base's no-answer message, not the uncited answer | api | 4, 5 | 4 |
| S4 | With withholding off the same question is answered | api | 6 | 6 |

## Preconditions

| Needs | How |
|---|---|
| The running stack on the scripted model | `make up` |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Make a base with one page; set `withholdUncited` and a no-answer message | The base returns both settings |
| 2 | Make an agent with `allTeamKnowledgeBases` on and no base named | Its saved settings hold the option and no base |
| 3 | Ask the agent; its turn calls the knowledge search for the base | The search finds the page and its result carries the base's answer settings |
| 4 | Read the reply | The base's no-answer message, not the model's uncited words |
| 5 | Ask again with no base named, so every base of the team is searched | The reply is a searched base's no-answer message |
| 6 | Turn withholding off and ask again | The model's uncited words are the reply |
| 7 | The run ends | Everything it made is gone from the team |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `kb-service/scripts/test-uc-1240-api.py` | passing |

## Non-vacuous check

Step 6 pairs with step 4: the same question on the same base is answered in the model's uncited words once the base
stops withholding, so the message in step 4 can only come from the base's rule reaching the agent. Step 3 fails when
the search tool drops the answer settings from its result; it was seen failing that way in the tool's own test, where
the result held passages alone.
