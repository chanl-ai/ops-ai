# Record what each kind of API key reaches

Status: draft, written and linted, not run. Id: `uc-1007`. Service: `platform-service`. Layers: api.

Short title: Record what each kind of API key reaches

## Story

As a developer changing how API keys are checked, I want a recording of every route of every service for each kind of
key, so that the change can be compared with what keys reach today.

## People

| Person | Role | Does what |
|---|---|---|
| Priya Shah | admin of the Operations team | Makes a workflow and an MCP link, and owns the keys the recording makes |

## In this example

In this example we will make a key of each shape in the Operations team, call every route and method of the eight
services with it, and write what each call answered to `scripts/access-baselines/key-reach.json`. It assumes a
throwaway stack: the run's own database (`ops_usecase_*`), six services in platform sign-in (agents, tools, knowledge,
files, documents and models), platform-service issuing the tokens and keys, runner-service taking service tokens only,
and models and outbound calls on the run's scripted stand-ins. `scripts/key_reach_probe.py` refuses any other stack
before it sends a request, because it makes keys, writes and deletes.

A shape is read or read and write, times no pin, an agent, a workflow or an MCP link: eight in the probe's list. The
platform refuses three of them when the key is made (`api_keys.py`, `create`): a key that starts an agent or a workflow
needs the write scope, and a key for an MCP link reads only. Those three are recorded as not made, with the code
`validation_failed`.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | For each kind of key, a developer reads which routes of each service allow it, deny it or leave it undecided | api | 3, 5, 6 | 5 |
| S2 | The platform makes a key of every shape it allows and names the three it refuses | api | 4 | 4 |
| S3 | A key pinned to a workflow or an MCP link names records that exist | api | 2, 7 | 7 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL and OPA | `make db-up` |
| The runner service's Python build | Fetched on the first run (`ops_runner.fetch`), so the first run needs network access |
| The recording file | The run writes `scripts/access-baselines/key-reach.json` in the checkout and keeps a copy under `.logs/usecases/1007/` |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | The platform, runner, models, tools, files, knowledge (with its documents) and agents services start, each on its own port | Eight services on eight ports; six verify platform tokens and keys |
| 2 | Priya makes a workflow and an MCP link to it, and the team lists both | 201 each; both listed, as the probe reads them to pin a key |
| 3 | `key_reach_probe.py --write` runs against the stack, with each service's port in its environment under the name it reads | Exit 0; a file newer than the run's start |
| 4 | The recording lists the shapes that were not made | Exactly `read/agent`, `read/workflow` and `read+write/mcp_link`, each `validation_failed` |
| 5 | The read and write key with no pin is looked up in each service's rows | An `allow` row in each of the eight services |
| 6 | Each service's rows are looked up | At least one answer that is not a timeout, in each of the eight services |
| 7 | The team lists its workflows and MCP links again | Every workflow and link listed before step 3 is still there |

The run prints one `KEY-REACH` line with the shape, row and outcome counts and the SHA-256 of the file. Two runs on one
commit print the same digest; a run on develop with only the recording files copied in prints it too, since the
recording changes no one's reach.

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `platform-service/scripts/test-uc-1007-api.py` | written, not run |

## Non-vacuous check

Steps 3 and 4 are the checks that fail when behaviour breaks. Step 3 fails when the probe refuses the stack (not the
run's own database), crashes on a service that does not answer, or writes no new file. Step 4 fails when the platform
starts making a shape it refuses today, or refuses one it makes, which is the point of recording today's reach before
the keys change. Step 7 fails when the recording's own write calls delete the workflow or the link that a pinned shape
then names.

Steps 5 and 6 show only that each service answered at the port the probe was given. Every service lists a health route,
which the probe calls with the key too, and a health route answers any caller, so an allow row there does not show that
the service checked the key. Runner-service takes service tokens only, so it holds no allow row for a key beyond health.

Not run yet: the machine was over its swap limit when this was written, so no red or green run is recorded. Two things
to settle on the first run. The probe lists eight shapes and the platform refuses three of them, so step 4 pins those
three; if the probe drops them from its list, step 4 expects none. The probe seeds its records once per shape but the
workflow and the link only once, here, so a recording whose write shapes delete them fails step 7, and the pinned shapes
after the deletion name `missing`.
