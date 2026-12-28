# A follow-up knows what the agent looked up

Status: active. Id: `uc-1331`. Service: `agents-service`. Layers: api.

Short title: A follow-up knows what the agent looked up

## Story

As a person asking an agent about our policies, I want to ask about its last answer so that it tells me what it looked
up instead of denying it or searching again.

## People

| Person | Role | Does what |
|---|---|---|
| James Richardson | member of the operations team | makes an agent, asks a policy question, then asks how it was answered |
| Nadia Petrov | account admin | connects the model the agent runs on |

## In this example

In this example we will ask an agent for a limit in a policy, then ask what it searched for. It assumes a knowledge base
that holds the policy and an agent that may search the team's knowledge.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A person asks what the agent looked up and it names the search and the figure | api | 1-4 | 3 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL and OPA | `make db-up` |
| Knowledge bases with the Wire Transfer Policy | the script seeds them |
| A model | the fake OpenAI by default; `MODE=real` asks a real one (below) |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Make and publish an agent that may search the team's knowledge, and open a chat with it | 201 for each |
| 2 | Ask for the daily wire limit of a personal account | The agent calls `search_knowledge` and answers $25,000 |
| 3 | Ask what it looked up and which figure it found, without searching again | It names the wire limit and $25,000, and calls no tool |
| 4 | Read that second answer | It does not say that it made no search |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `agents-service/scripts/test-uc-1331-api.py` | passing |

With a real model the wording is free, so steps 2 to 4 look for the figure, the tool call and a denial only. It needs
the provider's key in the environment and a number of approved calls, and prints the calls, the tokens and the cost:

```bash
MODE=real PROVIDER=anthropic APPROVED_REAL_CALLS=20 make usecase-test UC=uc-1331 LAYER=api
MODE=real PROVIDER=openai APPROVED_REAL_CALLS=20 make usecase-test UC=uc-1331 LAYER=api
```

| Model | Last run | Result |
|---|---|---|
| Claude Haiku 5.5 | 2026-12-28 | passed, 3 calls |
| gpt-5.4-mini | not yet | the key of the run was refused, so nothing was tested |

## Non-vacuous check

Step 3 fails when a follow-up is sent without the calls of earlier replies: the fake model answers "I have no record of
a search." because the request holds no search result. Seen failing on 2026-12-28 by leaving those calls out of
`_said` (`services/agents-service/src/ops_agents/graphs/agent_wrapper.py`).
