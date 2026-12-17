# The demo knowledge seed wires the advisor to the bank tools on a fresh stack

Status: draft. Id: `uc-1003`. Service: `kb-service`. Layers: cli.

Short title: The demo knowledge seed wires the advisor to the bank tools on a fresh stack

## Story

As a builder setting up the banker demo, I want one command to wire the demo agents so that the advisor can look a
customer up by name on a stack where nobody has imported the core bank module yet.

## People

| Person | Role | Does what |
|---|---|---|
| James Richardson | builder | Runs `seed_demo_knowledge.py --agents`, which saves the advisor and the branch policy agent |
| Nadia Petrov | approver in the Security team | Approves the bank module's first version, as the seed asks of her |

## In this example

In this example we will run the demo knowledge seed on a stack that has the fake core bank and no bank module. It
assumes the fake bank serves `api.bank.test` and that host and its range are on tools-service's egress list.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A builder runs the seed on a fresh stack and the advisor can search customers | cli | 1, 2, 3 | 3 |
| S2 | The builder runs the seed again and the bank module gets no new version | cli | 4 | 4 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL and OPA | `make db-up` |
| The banker demo's stack without its bank module | the script starts agents, tools, models, kb and files-service, the fake bank and the fake OpenAI on its own ports; it leaves out the bank module and `BANK_API_KEY` |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Read the bank modules and the advisor's saved tools on the fresh stack | no module calls the bank, and `ag_advisor` holds no `search_customers` |
| 2 | Run `seed_demo_knowledge.py --agents` as James with its default options | it ends without an error |
| 3 | Read the advisor's saved spec | `toolIds` holds `search_customers` (without the bank module agents-service answers 422 "search_customers is not a tool this team may use") |
| 4 | Run the seed again and read the bank module's versions | the same versions as after step 3 |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| cli | `kb-service/scripts/test-uc-1003-cli.py` (it owns its stack: the shared one already has the bank module) | failing: the seed does not set the bank module up |

## Non-vacuous check

Step 3 fails today with the 422 above in its detail. Step 1 fails if a module already calls the bank, so the run cannot
pass on a stack that was set up by hand.
