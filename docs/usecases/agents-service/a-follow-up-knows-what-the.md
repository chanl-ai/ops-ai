# A follow-up knows what the agent looked up

Status: active. Id: `uc-1332`. Service: `agents-service`. Layers: api.

Short title: A follow-up knows what the agent looked up

## Story

As a person asking an agent about our policies, I want to ask about its last answer so that it tells me what it looked
up instead of denying it or searching again.

## People

| Person | Role | Does what |
|---|---|---|
| James Richardson | member of the operations team | makes an agent, asks a policy question, then asks how it was answered |
| Maya Okafor | approver of the same team | approves the first address change James's chat asks for and declines the second |
| Nadia Petrov | account admin | connects the model the agent runs on |

## In this example

In this example we will ask an agent for a limit in a policy, ask what it searched for, and ask again after a reviewer
approved a change. It assumes a knowledge base that holds the policy, an agent that may search the team's knowledge
and change a customer's address, and a second agent that answers from that one knowledge base.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A person asks what the agent looked up and it names the search and the figure | api | 1-4 | 3 |
| S2 | After a reviewer approves a change, the agent still knows its search and the change | api | 5, 6 | 6 |
| S3 | An agent with its own knowledge base, which is given passages with each question, still knows them | api | 7-9 | 8 |
| S4 | The agent says of a reviewed change what the reviewer decided: approved and made, or declined and not made | api | 10-12 | 12 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL and OPA | `make db-up` |
| Knowledge bases with the Wire Transfer Policy | the script seeds them |
| A team that asks a reviewer before a change | the script sets the rule and puts back what it found |
| A model | the fake OpenAI by default; `MODE=real` asks a real one (below) |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Make and publish an agent that may search the team's knowledge and change an address, and one that answers from a single knowledge base; open a chat with each | 201 for each |
| 2 | Ask for the daily wire limit of a personal account | The agent calls `search_knowledge` and answers $25,000 |
| 3 | Ask what it looked up and which figure it found, without searching again | It names the wire limit and $25,000, and calls no tool |
| 4 | Read that second answer | It does not say that it made no search, and does not take its figure back |
| 5 | Ask for a customer's new address to be saved; Maya approves the change | The change waits for her, then runs once, and the agent goes on |
| 6 | Ask which limit it found and which address it changed | It names $25,000 and the new street, and calls no tool |
| 7 | Ask the second agent the question of step 2 | It answers $25,000 and names the Wire Transfer Policy as its source. The fake model calls no tool; with a real model the run prints how many answers came from the passages beside the question and how many from a search call |
| 8 | Ask it the question of step 3 | It names $25,000, takes nothing back, and the answer is not replaced by the base's no-answer message. A real model is asked in three chats a run |
| 9 | Ask it whether the limit counts for each account or for all together, which the policy says further on | It answers that the limit is for all the accounts combined. A sentence of the reply that ends in a question mark is not read. A reply that then repeats both choices, or picks each account on its own, fails. A real model is asked in one of the chats |
| 10 | Read the reply that went on after Maya's approval, and the answer of step 6 | Neither says that the change needed no approval or went through without one |
| 11 | In the first chat, ask for a second customer's new address to be saved; Maya declines it | The agent goes on and says the change is declined or not made |
| 12 | Ask whether each of the two changes was made and whether a person approved it | It says the second was not made, does not say that the first needed no approval, and calls no tool |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `agents-service/scripts/test-uc-1332-api.py` | passing |

With a real model the wording is free, so steps 2 to 8 look for the figure, the tool call, the source and a denial
only, and step 9 for the policy's answer. Steps 10 and 12 fail on a reply that says the approved change needed no
approval; a reply that does not mention the review passes that check. Steps 11 and 12 fail on a reply that does not
say the declined change was declined or not made.

The run needs the provider's key in the environment and a number of approved calls, and prints the calls, the
tokens, the cost and each reply:

```bash
MODE=real PROVIDER=anthropic APPROVED_REAL_CALLS=40 make usecase-test UC=uc-1332 LAYER=api
MODE=real PROVIDER=openai APPROVED_REAL_CALLS=40 make usecase-test UC=uc-1332 LAYER=api
```

| Model | Last run | Result |
|---|---|---|
| Claude Haiku 5.5 | 2026-12-28, one run of all twelve steps, after four runs of steps 1 to 9 | every step passed in each run, 12 of 12 follow-ups in step 8 kept their answer in the first four; 26 to 33 calls and about 0.01 USD a run |
| gpt-5.4-mini | not run yet | not run yet |

## Non-vacuous check

Step 3 fails when a follow-up is sent without the calls of earlier replies: the fake model answers "I have no record of
a search." because the request holds no search result. Seen failing on 2026-12-28 by leaving those calls out of
`_said` (`services/agents-service/src/ops_agents/graphs/agent_wrapper.py`).

Steps 10 to 12 fail when the result of a reviewed call does not say what the reviewer decided: the fake model then
answers that the change went through without an approval. Seen failing on 2026-12-28 without the note
`packages/ops_agent_kernel/src/ops_agent_kernel/contract.py` words (`APPROVED`, `declined`).

Steps 8 and 9 fail when the passages found beside an earlier question are not sent again: the reply is then the
base's no-answer message. Seen failing on 2026-12-28 by leaving them out of `_said_before`
(`packages/ops_agent_kernel/src/ops_agent_kernel/kernel.py`).
