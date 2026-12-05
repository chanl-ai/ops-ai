# A builder brings an agent in from a file or a blank start

Status: current. Id: `uc-963`. Service: `agents-service`. Layers: api, sdk, cli, ui.

Short title: A builder brings an agent in from a file or a blank start

## Story

As a builder, I want to start an agent from a spec file someone exported, or from a name and a role, so that I can
bring in an agent built elsewhere or fill in its parts myself, and never save a file that breaks a rule.

## People

| Person | Role | Does what |
|---|---|---|
| James | builder of the team | Uploads a spec file, fixes it, creates the agent; starts a blank one; drafts one part again |
| R. Menon | viewer of the team | Opens the agents list and an agent's tools |

## In this example

In this example James first picks a file that is not YAML, then one naming a tool his team does not have, then a
clean file for a clinic rebooking desk, and creates it. He also starts a blank agent with a name and a role. It
assumes the demo team and the console at `/build/agents/describe`.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A spec naming a tool the team lacks is refused with its path, and nothing is saved | api | 1-2 | 2 |
| S2 | A name and a role are enough to create an agent | api | 3 | 3 |
| S3 | A builder uploads a file, sees each problem, and creates only once it is clean | ui | 4-6 | 6 |
| S4 | A builder starts a blank agent and lands on its Instructions | ui | 7 | 7 |
| S5 | A builder drafts one part of a saved agent again; only that part is saved | ui | 8 | 8 |
| S6 | A viewer sees neither New agent nor Draft part | ui | 9 | 9 |
| S7 | The SDK checks a file, refuses applying a broken one at its path, and creates from a name and a role | sdk | 10-12 | 11 |
| S8 | `opsai agents validate` and `apply` exit 1 and 2 on a broken file; `apply` creates from a name and a role | cli | 13-14 | 13 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL and OPA | `make db-up` |
| The demo team (ui layer) | the use-case stack with `demo: true` |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | `POST /v1/agents/spec/validate` with a spec naming `no_such_tool` | `ok: false`, a problem at `/toolIds/0` |
| 2 | `POST /v1/agents {spec}` with the same spec | 4xx naming `/toolIds/0`; the agent list is unchanged |
| 3 | `POST /v1/agents {spec: {apiVersion, name, role}}` | 201; `GET /spec` reads back the name and role |
| 4 | On New agent, "Upload spec", choose a file that is not YAML | The dialog names the line it breaks on; Create agent is off |
| 5 | Choose a file naming a tool the team lacks | The problem and its path show; Create agent is off |
| 6 | Choose a clean file and press Create agent | One POST; the page is the new agent's Instructions |
| 7 | On New agent, "Start blank", type a name and a role, Create agent | The page is the new agent's Instructions |
| 8 | On the clean agent's Tools tab, "Draft part", ask for a tool, Accept | One spec save with the drafted tool and the instructions as uploaded |
| 9 | As the viewer, open the agents list and the agent's Tools tab | No New agent and no Draft part |
| 10 | `ops.agents.validate_spec(file)` with the tool the team lacks | `ok: false`, a problem at `/toolIds/0` |
| 11 | `ops.agents.apply_spec(file)` | Raises naming `/toolIds/0`; no agent of that name |
| 12 | `ops.agents.apply_spec({apiVersion, name, role})` | `action: created`; the spec reads back the name and role |
| 13 | `opsai agents validate -f broken.yaml`, then `apply -f broken.yaml` | Exit 1 naming `/toolIds/0`, then exit 2; `list --search` finds nothing |
| 14 | `opsai agents apply -f blank.yaml`, then `export` | Exit 0, `created`; the export holds the name and role |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `agents-service/scripts/test-uc-963-api.py` | passing, 3 checks |
| sdk | `agents-service/scripts/test-uc-963-sdk.py` | passing, 3 checks |
| cli | `agents-service/scripts/test-uc-963-cli.py` | passing, 2 checks |
| ui | `agents-service/scripts/test-uc-963-ui.mjs` | passing, 4 checks |

## Non-vacuous check

The ui script failed at steps 4 to 7 before the dialogs existed: "upload a spec" was not on the page and "start a blank
agent" was a link to the old dialog. Step 5 fails if Create agent is turned on before the validate route answers.
