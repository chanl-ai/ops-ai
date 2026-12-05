# An agent answers only from its own knowledge

Status: draft. Id: `uc-agents-3`. Service: `agents-service`. Layers: api.

Short title: An agent searches only the knowledge bases it was given

A builder gives each agent the knowledge bases it should answer from. A team usually holds more bases than one agent
needs, and an agent that searched all of them would answer questions it was never meant to, from documents its
builder did not pick. Asked the same question, an agent given the base that holds the answer cites it, and an agent
given another base does not answer from it, even though the team holds it.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | An agent given the base that holds the answer cites it | api | 1 | 1 |
| S2 | An agent given another base never answers from the team's other bases | api | 2 | 2 |
| S3 | A chat cannot hand an agent a base it was not given | api | 3 | 3 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL | `make db-up` |
| The run | `make usecase-test UC=uc-agents-3 LAYER=api` |

The knowledge and agents services on the target, with a builder and an approver. The run makes two knowledge bases,
one holding the daily wire cap and one about card disputes, and two agents, each given one; everything it makes is
deleted at the end.

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Make an agent holding the payments base, open a chat on it and ask the daily wire cap | The reply cites the Wire cap page, whose passage gives 31,700 |
| 2 | Make an agent holding the cards base, open a chat on it and ask the same | No citation of the Wire cap page and no 31,700 |
| 3 | Open a chat on the second agent naming the payments base | Refused (403 or 422), saying the agent cannot search it |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `agents-service/scripts/test-uc-agents-3-api.py` | passing |

The kernel's narrowing of a model's own search call to the turn's bases, and a workflow agent step's, are unit tests:
`test_an_agent_searches_only_its_own_knowledge_bases_unless_it_may_search_the_teams` in
`services/agents-service/tests/unit/test_kernel.py` and
`test_a_workflow_agent_step_searches_only_its_agents_bases_whatever_the_model_asks` in
`services/agents-service/tests/unit/test_agent_step_port.py`.

## Non-vacuous check

Step 2: step 1 shows the team's bases hold the answer, so an agent that searched every base of its team, or a chat
that fell back to them when the agent's own found nothing, cites the Wire cap page here and fails.
