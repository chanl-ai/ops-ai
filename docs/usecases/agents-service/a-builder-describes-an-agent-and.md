# A builder describes an agent and gets a draft

Status: current. Id: `uc-962`. Service: `agents-service`. Layers: api, sdk, cli.

Short title: A builder describes an agent and gets a draft

## Story

As a builder, I want to describe the job an agent does and get a whole spec back, part by part, so that I start from
a draft that already passes every save rule instead of a blank form.

## People

| Person | Role | Does what |
|---|---|---|
| Builder | builder of the team | Drafts, revises, tries and creates the agent |
| Viewer | viewer of the team | Is refused: drafting needs agents create |

## In this example

In this example a builder describes a loan servicing desk, keeps their own instructions on a revise, skips the tests
part, tries the draft once and creates the agent from it. It assumes the team's tools include `lookup_account` and
`place_hold`, and that the deployment names a model for the builder (`OPS_AGENTS_BUILDER_ALIAS`).

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A builder describes an agent and gets a draft that validates, with what they may not use left out | api | 1-3 | 3 |
| S2 | A revise keeps the parts they accepted | api | 4 | 4 |
| S3 | A try of the draft stops before a write and keeps no thread | api | 5 | 5 |
| S4 | One call creates the agent, which reads back as the draft | api | 6 | 6 |
| S6 | The SDK drafts with skipped parts, tries and creates, and refuses a viewer | sdk | 7-10 | 9 |
| S5 | The CLI drafts a file, tries it and applies it | cli | 11-13 | 13 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL and OPA | `make db-up` |
| Model gateway | models-service on its scripted provider; the description carries the drafter's answer as `answer {...}` |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | `POST /v1/agents/spec/draft` with a description | 200: a spec and 13 sections; nothing saved |
| 2 | Read the tools, limits and hooks sections | A tool nobody offers, a budget and hooks are left out, each with a note |
| 3 | `POST /v1/agents/spec/validate` the draft | `ok: true` |
| 4 | Draft again with edited instructions in `accepted` | The instructions come back as written, status `unchanged` |
| 5 | `POST /v1/agents/spec/try` saying `call place_hold {...}` | `wouldPause.tool` is `place_hold`; the hold is not placed |
| 6 | `POST /v1/agents {spec}` | 201; `GET /spec` reads the draft back with its id |
| 7 | `ops.agents.draft(description)` | The drafted name |
| 8 | Draft again with `skipped=["tests"]` | No `evals`; the tests section is `empty` |
| 9 | `ops.agents.try_spec`, then `apply_spec` | A reply with no thread id; `created` |
| 10 | A viewer drafts | `Forbidden` |
| 11 | `opsai agents draft "<description>" -o agent.yaml` | Exit 0; the file holds the drafted spec |
| 12 | `opsai agents try -f agent.yaml --say "..."` | Exit 0 with a reply |
| 13 | `opsai agents apply -f agent.yaml`, then `export` | The export equals the file |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `agents-service/scripts/test-uc-962-api.py` | passing, 6 checks |
| sdk | `agents-service/scripts/test-uc-962-sdk.py` | passing, 4 checks |
| cli | `agents-service/scripts/test-uc-962-cli.py` | passing, 3 checks |

## Non-vacuous check

The api script failed at steps 1 and 5 until the scripted provider could answer a typed request (`answer {...}`) and
a try ran on the spec's own loop: step 1 read `"name":"New agent"` and step 5 `"wouldPause":null`. Step 4 fails if
`apply_rules` stops copying accepted parts from the base draft.
