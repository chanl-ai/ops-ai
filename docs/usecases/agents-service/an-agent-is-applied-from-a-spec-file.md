# An agent is applied from a spec file and read back the same

Status: current. Id: `uc-agents-2`. Service: `agents-service`. Layers: api, sdk, cli, ui.

Short title: Apply an agent spec file

A developer keeps an agent as one file in their repository (docs/design/agents-v2/agent-spec-file.md). They check it,
apply it to an agent, read it back unchanged, and see what a changed copy would change before applying it. A file that
breaks a rule is refused with the path of each field at fault, and nothing is saved. The console's agent page reads the
same saved version.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A file is checked, applied and read back equal | api | 1-3 | 3 |
| S2 | A bad file is refused with the field's path, and nothing is saved | api | 4-5 | 5 |
| S3 | A changed copy shows what applying it would change | api | 6 | 6 |
| S4 | A copy made from an older version is refused | api | 7 | 7 |
| S5 | The SDK makes the agent from a new file in one call, saves a changed one, and raises StaleBase on an older copy | sdk | 8-11 | 11 |
| S6 | `opsai agents` applies, exports and validates a file, with an exit code per outcome, and update changes one field on the spec | cli | 12-15, 28 | 28 |
| S7 | The SDK's publish raises EvalGateFailed while the file's eval case fails, and goes through once it passes | sdk | 18-19 | 19 |
| S8 | A builder picks the loop on the agent page, saved through the spec | ui | 20-21 | 21 |
| S9 | A builder adds a helper agent, saved through the spec | ui | 22 | 22 |
| S10 | A save from a replaced copy shows the newer copy and keeps theirs | ui | 23 | 23 |
| S11 | A viewer cannot change the loop or the helpers | ui | 24 | 24 |
| S12 | A builder adds an eval case on the agent page, runs it, and a failing case blocks Publish | ui | 25-27 | 27 |
| S13 | A builder changes how an agent works without losing the settings both ways share | ui | 29 | 29 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL | `make db-up` |
| The run | `make usecase-test UC=uc-agents-2 LAYER=api`, and `LAYER=ui` for the console steps |

agents-service runs on the scripted model with its fixture tools and knowledge bases, on a database the run owns. The
file names tools and a knowledge base the fixture offers; it names no helper agent, skill or guardrail, so nothing else
needs making. No model is called.

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Make an agent, then `GET /v1/agents/{id}/spec` | 200; `version`, `digest` and a document holding the agent's name |
| 2 | `POST /v1/agents/spec/validate` with a supervisor file for an insurance claims desk | 200; `ok` true, no problems, a summary with the loop kind and the tool count |
| 3 | `PUT /v1/agents/{id}/spec` with that file and the version and digest of step 1, then `GET` it | 200; the document read back equals the file applied; `GET /v1/agents/{id}` answers the same digest |
| 4 | Validate a copy with an unknown loop field and a tool nobody offers, then with the field fixed | 200; `ok` false; first one problem at `/loop/maxStepz` (the schema is checked before any record is looked up), then one at the tool's index under `/toolIds` |
| 5 | `PUT` that copy | 422 `spec_invalid` with the same paths; the agent's version and digest are those of step 3 |
| 6 | `POST /v1/agents/{id}/spec/diff` with the budget ceiling raised | 200; one change, `replace` at `/limits/budget/ceilingUsd` |
| 7 | `PUT` a file with the version and digest of step 1 | 409 `stale_base` |
| 8 | Signed in as a builder, `ops.agents.apply` a new spec file for loan payoff quotes, with a brief | `action` created at version 1; the team has one agent more |
| 9 | Apply the same file again | `action` unchanged; no agent made, nothing saved |
| 10 | Apply it with `whenUnsure` changed, then `ops.agents.export` | `action` saved; the export holds the change and the brief as applied |
| 11 | `ops.agents.save_spec` with the copy read before step 10 | StaleBase, code `stale_base`, naming the newer version |
| 12 | `opsai agents apply -f agent.yaml` with a new file for IT desk triage | exit 0, `action` created |
| 13 | The same command again | exit 0, `action` unchanged |
| 14 | `opsai agents export <id>` | exit 0; the file's fields read back as written |
| 15 | `opsai agents validate -f broken.yaml` (an unknown loop field), then `apply -f` it | validate exits 1 naming `/loop/maxStepz`; apply exits 2 and no agent of that name exists |
| 16 | Apply a file whose one eval case expects text the reply lacks, then `opsai agents eval <id>` and `opsai agents publish <id>` | eval exits 1 and names the case as failed; publish exits 3 and names `eval_failed` |
| 17 | Apply the file with the case fixed, then `opsai agents publish <id>` | exit 0; the request is `approved` with its id (this team's policy publishes without review) |
| 18 | Through the SDK, apply a file whose one eval case expects text the reply lacks, `ops.agents.eval`, then `ops.agents.publish` | the run's case fails; publish raises EvalGateFailed with `problems` kind `eval_failed` |
| 19 | Apply it with the case fixed, `ops.agents.eval`, then `ops.agents.publish` | the publish request is made with no blockers (approved or waiting for a reviewer, by the team's policy) |
| 20 | Signed in as the builder, open the agent's Loop tab | One card per kind `GET /v1/agents/loops` lists; a kind with `available` false is disabled and shows its reason |
| 21 | Choose an available kind and Save | One `PUT /spec` with the version and digest read, the rest of the document unchanged; `GET /spec` names the kind; no `PATCH` is sent |
| 22 | Open Helpers, then add another agent from Add helper | The empty state first; then one `PUT /spec` whose `agents` holds that agent as a tool, shown as a row |
| 23 | Someone else saves the spec, then the builder saves the loop from the copy they read | 409 `stale_base`; the newer-copy notice shows and their version stands |
| 24 | Signed in as a viewer, open Loop and Helpers, then `PUT /spec` as them | Every control is disabled with the read-only notice, no Save or Add helper; the `PUT` answers 403 |
| 25 | Open Evals, then Add case with a reply-contains check the reply lacks | The empty state first; then one `PUT /spec` from the version read whose `evals.cases` holds the case, shown as a row; no eval-case route is called |
| 26 | Run evals | `POST /eval-runs` scores that case, which fails; the run's `gate` is blocked and the tab shows the gate blocked with its steps |
| 27 | Press Publish, then `POST /publish-requests` | The dialog lists the failed eval with Open evals and cannot be sent; the route answers 422 with a problem of kind `eval_failed` |
| 28 | `opsai agents update ID --instructions TEXT`, then `--name NAME`, then `opsai agents export ID` | Both exit 0; the instructions were saved with `PUT /spec` (a PATCH carrying them answers 422 `use_spec`), the rename by itself, and the role and `whenUnsure` stand |
| 29 | On the Loop tab of an agent that plans first and has settings of its own, choose Single step, go back, choose it again and Save | Each setting Single step also has keeps its value, one turned off included; before the save a line reads "Single step does not have these settings, so saving drops them: Replans, Review plan."; going back shows every setting as it was; `GET /spec` holds the kept settings only |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `agents-service/scripts/test-uc-agents-2-api.py` | passing, 8 checks (steps 1 to 7) |
| sdk | `agents-service/scripts/test-uc-agents-2-sdk.py` | passing, 6 checks (steps 8 to 11, 18 and 19) |
| cli | `agents-service/scripts/test-uc-agents-2-cli.py` | passing, 7 checks (steps 12 to 17 and 28) |
| ui | `agents-service/scripts/test-uc-agents-2-ui.mjs` | passing, 10 checks (steps 20 to 27 and 29): the Loop, Helpers and Evals tabs. View as file is not built yet |
