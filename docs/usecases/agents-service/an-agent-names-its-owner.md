# An agent names its owner, sponsor and data class

Status: draft. Id: `uc-agents-8`. Service: `agents-service`. Layers: api, ui.

Short title: An agent names its owner

## Story

As a team admin, I want every agent to name the person who answers for it, the person who approved it for the
business and the class of data it works with, so that a question about an agent has someone to go to, and so that my
team can refuse to publish an agent nobody answers for.

## People

The dev seed's people of the Operations team, by role, and one person of the Security team.

| Person | Role | Does what |
|---|---|---|
| James | builder | Makes the agents, hands one over, clears an owner and publishes |
| Priya | admin, the team's only one | Is the sponsor of a new agent; turns "Require an owner to publish" on and off; reads the audit log |
| Maya | approver | Is named owner; is refused when she tries to change it |
| Ravi | viewer | Reads the header and is refused when he tries to change it |
| Lena | chat user | Is refused when she tries to change it |
| The Security team's approver | approver of another team | Is refused as an owner |
| The Security team's admin | admin of another team, who may edit that team's agents | Is told the agent does not exist |

## In this example

In this example James makes an agent for card disputes. It assumes the dev seed, where Operations has exactly one
admin, so a new agent gets a sponsor; a team with two admins or none leaves the sponsor empty. It assumes no model:
no step makes the agent answer.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A new agent names the person who made it and the team's admin; an agent no person made names nobody | api | 1-2 | 1 |
| S2 | Only who may edit the agent changes who answers for it, and only to a person of its team | api | 3-4 | 4 |
| S3 | Each change is one entry in the account's audit log, and a publish, a new version or an applied file changes none | api | 5-7 | 5 |
| S4 | A team that requires an owner refuses to publish an agent with none, and publishes it once the rule is off | api | 8 | 8 |
| S5 | An admin turns the rule on in Policies and a builder reads the owner, sponsor and class in the agent's header | ui | 9-12 | 11 |
| S6 | A builder sets the owner from the blocked Publish dialog and the request goes with the note as typed | ui | 13-15 | 15 |
| S7 | The header survives a new version, fits a phone, and is locked for a viewer | ui | 16-18 | 18 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL and OPA | `make db-up` |
| api: the local stack, with platform-service's dev seed and the workflow worker, whose relay delivers audit entries | `make up`; the script reaches it through `client(service, role)` in `lib/usecase_harness.py` |
| ui: the same with tools-service as the agents' gateway, so a tool carries its module's data class | `withUiStack` with `platform` and `tools.gateway` |

Run the pages that turn a team policy on one at a time: the rule is the team's, so a second run that reads it while
this one has it on sees it on.

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | James makes an agent, then reads `GET /v1/agents/{id}` | `governance.owner.email` is James, `governance.sponsor.email` is Priya, and no class is declared |
| 2 | James reads the agent the install seeded for the team | Its owner and sponsor are null: no person made it |
| 3 | James sends `PUT /v1/agents/{id}/governance` naming the Security team's approver as owner | 422 `not_in_team`; the agent reads as in step 1 |
| 4 | Ravi, Maya and Lena each send the same route; so does the Security team's admin, acting in his own team | 403 for each of the three, 404 for the other team's admin; the agent reads as in step 1 |
| 5 | James names Maya as owner, clears the sponsor and declares the class `confidential`; Priya then reads `GET /v1/audit` for `agent.governance.changed` | 200 and the agent reads so. The audit log then holds three entries for the agent, one per field, each with James as actor and the value before and after |
| 6 | James publishes version 1, then saves a changed spec | 201, then 200 at version 2; the owner, the sponsor and the class are as step 5 left them after each |
| 7 | James exports the agent (`GET /spec`), asks `POST /spec/diff` for the file as exported and for a copy whose `governance.owner` names him, then saves the copy with `PUT /spec` | The file's `governance` is `{owner: Maya, sponsor: null, dataClass: confidential}`; both diffs list no change, which is what the SDK's `apply_spec` answers `unchanged` on; after the save the digest and the agent's owner are as before |
| 8 | James makes a second agent and clears its owner. Priya sets `PUT /v1/policies/ownerRequired` to true; James asks `GET /publish-check` and `POST /publish-requests` | The check answers `canRequest` false and the request 422 `cannot_publish`, both naming `owner_missing`. The agent of step 5, which has an owner, passes the check. With the rule set to false the second agent's request answers 201 |
| 9 | Priya opens Govern > Policies, chooses On for "Require an owner to publish" and saves | While Off, the card shows no line about refused publishes. Once On is chosen it reads "Agents with no owner are refused at their next publish." and the save answers 200 |
| 10 | James makes an agent and opens its page | The header reads Owner with his name, Sponsor with Priya's name, and "Data class: Not set" |
| 11 | James grants a tool of a confidential or restricted module from Add tools | The header reads the module's class and where it came from, for example "Data class: Confidential, from tools" |
| 12 | James presses "Edit" beside the owner, sponsor and class, then "Choose owner" | The sheet "Owner, sponsor and data class" opens; every person offered is in `GET /v1/settings/members` of the team, James among them |
| 13 | James removes the owner and presses Save | One `PUT /governance` with `owner` null; no `PATCH /v1/agents/{id}` and no `PUT /spec` is sent, the version and digest stay, and the header reads "Owner: Not set" |
| 14 | James presses Publish and types what changed | The dialog lists "This agent has no owner. Set an owner to publish." with a "Set owner" button, Publish cannot be pressed and no publish request is sent |
| 15 | James presses "Set owner", then "Take ownership" and Save, then Publish | The sheet opens over the dialog; after the save the dialog is still open with the note as typed and no problem listed, and `POST /publish-requests` answers 201 carrying the note |
| 16 | A new version of the agent is saved, and James reloads the page | The header reads the same owner, sponsor and data class as before the save |
| 17 | James reads the page at 390 wide | The owner, sponsor and class group stays inside the page and nothing scrolls sideways |
| 18 | Ravi opens the agent's page, then sends `PUT /governance` | No button opens the sheet. "Edit" is shown locked with its reason one tap away, and the route answers 403 |

Not reached through a public route: an API key cannot make an agent (`POST /v1/agents` answers 403 `role_required`),
so an agent made by no person is read on the seeded agent in step 2 instead, and the branch that leaves a
non-person's agent without an owner is covered by the service's own tests. An owner who has left the team
(`owner_left`) and a setting that cannot be read (`owner_setting_unread`) need a member removed or platform-service
stopped mid-run and stay in the service's tests too.

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `agents-service/scripts/test-uc-agents-8-api.py` | Passes locally (steps 1 to 8): `make usecase-test UC=uc-agents-8 LAYER=api` on the stack `make up` started |
| ui | `agents-service/scripts/test-uc-agents-8-ui.mjs` | Passes locally (steps 9 to 18): `make usecase-test UC=uc-agents-8 LAYER=ui` on the stack `make up` started |

## Non-vacuous check

Step 8 is the refusal that guards the publish, paired with the two successes checked beside it: the same rule passes an
agent with an owner, and the same agent publishes once the rule is off, so neither a rule that refuses everything
nor one that refuses nothing passes. What to revert to see each step fail:

| Step | Revert | Fails with |
|---|---|---|
| 1 | The owner and sponsor passed to the registry's create in `create_agent` | Owner and sponsor null |
| 3 | The membership check in `checked_changes` | 200 in place of 422, and the outsider saved as owner |
| 4 | `changeable(rt, me, agent_id, "edit")` in `set_governance` | 200 for the viewer, the approver and the chat user |
| 5 | The audit entry written in the registry's `set_governance` | No entry within 60 s |
| 6, 7 | Keep the three fields on the version in place of the agent's row, or let a spec save read `governance` | The fields change at version 2, or the second apply answers `saved` |
| 8 | The owner gate's call in `_publish_problems` | `canRequest` true and 201 while the rule is on |
| 13 | Save the sheet through the spec in place of `PUT /governance` | A `PUT /spec` in the requests of the save |
| 15 | Close the Publish dialog when the sheet opens | The note is empty after the save |
