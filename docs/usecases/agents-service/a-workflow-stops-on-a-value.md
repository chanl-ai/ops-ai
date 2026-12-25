# A workflow stops on a value that never arrives and a review names its deciding role

Status: current. Id: `uc-950`. Service: `agents-service`. Layers: api.

Short title: A workflow stops on a value that never arrives and a review names its deciding role

## Story

As a builder, I want a workflow to stop when a value I meant to pass never reaches a step, and an approval to go to the
role I name, so that a run never skips an approval and still shows green.

## People

| Person | Role | Does what |
|---|---|---|
| James Richardson | builder (dev caller) | builds and runs the invoice workflows |
| Priya Shah | team Admin | tries to approve a review that names the approver role |
| Maya Okafor | approver | approves the invoice |

## In this example

In this example James types `{{ $.input.invoiceId }}` into an agent prompt, then runs an invoice approval whose If reads
`needsApproval`, once without it and once with it. It assumes the team's default policies.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A prompt holding `{{ }}` text is flagged on save, pointing at Use a field, and cannot be published | api | 1 | 1 |
| S2 | An If reading a field the run lacks fails the run and names the field | api | 2 | 2 |
| S3 | A review naming its role is refused to a reviewer without it and decided by one with it | api | 3 | 3 |
| S4 | A workflow whose agent step names an agent the team has not published is refused at publish, naming the step, and publishes once the agent is live | api | 4 | 4 |
| S5 | A workflow whose agent is paused is blocked before the publish on the step that runs it, and the publish is refused until the agent is resumed (decided 2026-12-24) | api | 5 | 5 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL and OPA | `make db-up` |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Save an agent step whose prompt reads `Look up invoice {{ $.input.invoiceId }}.` in the editor's copy, then publish | The save lists a problem on the prompt naming Use a field; publish is refused |
| 2 | Run the approval with `{"invoiceId": "INV-2207"}` | The run fails, saying Needs approval could not decide because `needsApproval` is missing |
| 3 | Run it with `needsApproval: true` and the review naming `approver`; Priya, then Maya, approve | Priya gets 403 `role_required`; Maya's decision ends the run succeeded |
| 4 | Publish a workflow whose Check invoice step runs an unknown agent, then a new agent still in draft, then that agent once published | The first two get 422 `agent_not_available` naming the step `agent`; the third is published |
| 5 | Pause that agent, then read the publish preview of a workflow whose Check invoice step runs it, and publish | The preview has one blocker, `agent_paused` on the step `agent`, saying the agent is paused and to resume it to publish, and no warnings list; the publish answers 409 `agent_paused` naming the step |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `agents-service/scripts/test-uc-950-api.py` | written |

## Non-vacuous check

Step 2 fails with the If's missing-field refusal reverted (the run succeeds through No approval); step 3 fails with the
`reviewerRole` check in `engine_reviews.py` reverted (Priya's decision is 200); step 4 fails with `_agent_problems` in
`engine_lifecycle.py` reverted (both refused publishes are 201); step 5 fails while a paused agent
is only a warning in the same file (the preview has no blocker and the publish is 201).
