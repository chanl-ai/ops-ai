# Evals keep saved cases and runs for the team

Status: current. Id: `uc-751`. Service: `agents-service`. Layers: api, sdk, cli, ui.

Short title: Evals keep saved cases and runs for the team

## Story

As a builder, I want test cases saved on an agent and every run of them kept, so that a model risk reviewer can see on
Govern > Evals which suites fail and which publish requests would be held, and my team alone sees them.

## People

| Person | Role | Does what |
|---|---|---|
| James Richardson | builder, team Ops | Saves two cases on an agent and runs them twice |
| Ravi Menon | viewer, team Ops | Reads suites and runs, cannot save cases |
| Priya Shah | admin, team Ops | Reads the Evals page |
| Wanjiru Kamau | admin, team Platform | A member of another team: sees none of it |

## In this example

In this example James saves two cases on the Branch Concierge agent and runs them twice. It assumes the seeded people
and agents and the scripted model, so no real model is called.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A builder saves cases, runs them twice and a viewer reads both runs, newest first | api | 1, 2, 3, 4, 5 | 2 |
| S2 | A member of another team sees no suite or run and cannot touch the cases | api | 6 | 6 |
| S3 | Evidence and judges are not offered while nothing backs them | api | 7 | 7 |
| S4 | The same flow works through the Python SDK, and another team still sees nothing | sdk | 11, 12, 13, 14, 15 | 15 |
| S5 | An admin and a viewer open Govern > Evals: three tabs, counts equal rows, no sample data | ui | 1, 2, 3, 4, 5, 6 | 3 |
| S6 | James opens the agent's Evals tab, adds a judge case, runs it and sees the result and its cost; Ravi sees the tab without Add case or Run evals | ui | 16, 17, 18, 19, 20, 21 | 20 |
| S7 | A failing judged case run the way CI runs it stops the publish: the run names the failed step and costs above 0, the request is refused naming it, and a team that requires evals refuses an agent with no saved cases | api | 27, 28, 29 | 28 |
| S8 | The same gate through the Python SDK: the run carries its gate and cost, and the publish is refused | sdk | 30, 31, 32 | 31 |
| S9 | `opsai agents eval` exits 1 on a blocked gate, 0 when open, 2 when it cannot run (an agent with no saved cases says "no eval cases yet"), and `--cases` keeps no run | cli | 33, 34, 35, 36, 37, 38 | 33 |
| S10 | Request publish names the failing step and Publish is disabled; after the case is fixed and run again, Publish is enabled | ui | 22, 23, 24, 25, 26 | 23 |
| S11 | Discarding a draft removes the draft's runs and keeps the live version's | api | 8 | 8 |
| S12 | A builder discards a draft on the Versions tab: the live version shows again, the draft's run leaves the Evals tab, the live two stay, and a viewer is offered no Discard draft | ui | 39, 40, 41, 42, 43, 44, 45 | 43 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL and OPA | `make db-up` |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | A builder saves two cases on an agent | 200 with both cases listed |
| 2 | The builder runs the saved cases twice | Two runs with different ids, not an overwrite |
| 3 | A viewer reads the Runs tab | Both runs, newest first, with the agent's name |
| 4 | The viewer reads the Suites tab | One suite with two cases; the tab counts equal its rows |
| 5 | The viewer tries to save cases | 403 |
| 6 | A member of another team reads suites and tries to save | No rows, zero runs counted, 404 on save |
| 7 | Anyone reads the tab counts and asks for Evidence | Only suites, runs and gates are counted; 404 for evidence |
| 8 | The builder saves a draft of the live agent, runs its cases, then discards the draft | The draft's run is gone, the live version's two runs stay, and the agent is back on its live version |
| 39 to 45 | James saves a draft over the live Branch Concierge and runs its cases; Ravi opens Versions and is offered no Discard draft; James presses Discard draft and confirms, at 1440, then reads Evals at 1440 and 390 | The agent is back on its live version; the Evals tab lists the live two runs and not the draft's; the API agrees before and after each step; a video of the flow is kept |
| 16 to 20 | James opens the agent's Evals tab (real cases, no preview badge or sample text), adds a judge case (refused without its rubric), saves it and runs the saved cases | One run is kept and shown with its pass rate and a cost that includes judging |
| 21 | Ravi opens the same tab | The latest run shows; no Add case or Run evals |
| 11 to 15 | The same through the Python SDK | As steps 1 to 6 |
| 27 to 29 | James runs a failing judged case as the CLI does (trigger `cli`; another trigger is 422), then asks to publish; Priya turns on Require passing evals to publish and James asks to publish an agent with no cases | The run is blocked at Pass rate, costs above 0 and is stored with trigger `cli`; both publish requests are 422 (`eval_failed`, `eval_no_cases`) |
| 30 to 32 | The same through the Python SDK (`eval`, `eval_cases`, `add_eval_cases`, `eval_runs`, `eval_run`) | As steps 27 to 29 |
| 33 to 38 | James runs `opsai agents eval` on the failing case, then the passing case, then a failing `--cases` file, then an unknown agent, then a new agent with no saved cases | Exit 1 with the Pass rate step named; exit 0; exit 1 with no run kept; exit 2; exit 2 saying "no eval cases yet" |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `agents-service/scripts/test-uc-751-api.py` | passing, 16 checks |
| sdk | `agents-service/scripts/test-uc-751-sdk.py` | passing, 8 checks |
| cli | `agents-service/scripts/test-uc-751-cli.py` | passing, 7 checks |
| ui | `agents-service/scripts/test-uc-751-ui.mjs` | passing, 30 checks |

## Non-vacuous check

Step 6 (another team's agent: no rows, and 404 on save). It fails if the reads or the save skip the team filter; the unit
test `test_another_teams_suites_runs_and_counts_are_never_shown` was seen failing before the filter was in place.
