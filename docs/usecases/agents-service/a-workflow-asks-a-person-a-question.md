# A workflow asks a person a question and goes on with the answer

Status: current. Id: `uc-1017`. Service: `agents-service`. Layers: sdk, cli.

Short title: A workflow asks a person a question and goes on with the answer

## Story

As a builder, I want a step of my workflow to ask my team a question, so that the run waits for a person and goes on
with what they answer.

## People

| Person | Role | Does what |
|---|---|---|
| James Richardson | builder, team_ops | Builds and publishes the workflow, starts a run and reads how it ended |
| Maya Okafor | approver, team_ops | Finds the question in Human Tasks and answers it |

## In this example

In this example we will publish a workflow of one Ask step, start a live run, and answer its question. It assumes the
dev people of team_ops and no model: no step of the workflow calls one.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A builder's question is answered with the Python SDK and the run goes on with the answer | sdk | 1-4 | 4 |
| S2 | A builder's question is answered from the command line and the run goes on with the answer | cli | 5-8 | 8 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL and OPA | `make db-up` |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | The builder calls `workflows.apply` and `workflows.publish` with a workflow of one Ask step | The publish is approved |
| 2 | The builder calls `workflows.run` live; the approver calls `tasks.list` | One task of kind `question`, titled by the step's prompt, with the id `<run>:ask:1` |
| 3 | The approver calls `tasks.decide(task, "approved", reason=answer)`, sends it again, then sends other words | The task is approved; the same answer returns the same task, and other words are refused as already decided |
| 4 | The builder calls `runs.get` | The Ask step left by `replied` with the answer, and the run ended as `answered` |
| 5 | `opsai workflows apply <file>` and `opsai workflows publish <id>` | The publish is approved |
| 6 | `opsai workflows run <id> --live --input <json>`, then `opsai tasks list --view open` | The question, titled by the prompt |
| 7 | `opsai tasks decide <task> approved --reason <answer>`, twice, then with other words | The task is approved; the same answer returns the same task, and other words are refused |
| 8 | `opsai runs show <run> --json` | The Ask step left by `replied` with the answer, and the run ended as `answered` |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| sdk | `agents-service/scripts/test-uc-1017-sdk.py` | passing, 4 checks |
| cli | `agents-service/scripts/test-uc-1017-cli.py` | passing, 4 checks |

## Non-vacuous check

With the service listing a paused Ask step as an approval instead of a question, step 2 failed while the other steps
passed.
