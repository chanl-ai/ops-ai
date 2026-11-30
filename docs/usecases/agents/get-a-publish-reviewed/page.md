# Get a publish reviewed

Status: draft. In this example we will let an admin decide which publishes need a review, send a builder's agent for review, and have a reviewer decide it. It assumes an admin, a builder, a reviewer and a viewer in the same team, and an agent in draft.

| Use case | |
|---|---|
| Id | `uc-114` |
| Area | Agents |
| Runs | api and ui; the SDK and CLI have gaps below |
| Run it | `make usecase-test UC=uc-114` |

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A viewer reads how the team's agents are published but cannot change it | api, ui | 1 | 1 |
| S2 | Under Publish at once a builder's publish goes live with no review | ui | 2 | 2 |
| S3 | Under Review every change the publish is sent for review and the page offers Open review | ui | 3 | 3 |
| S4 | A reviewer approves the waiting request and then finds the agent View only | ui | 4 | 4 |
| S5 | A reviewer is refused the create and the edit a builder may do | api | 4 | 2 |

## Who is in it

| Person | Role | Signs in as |
|---|---|---|
| Priya Shah, who runs the team | Admin | the `admin` profile |
| James Richardson, who builds the agent | Builder | the `builder` profile |
| Maya Okafor, who decides publish requests | Reviewer | the `approver` profile |
| Ravi Menon, who reads the settings | Viewer | the `viewer` profile |

## Before you start

The api layer signs in as these profiles on the stack `make up` started and makes its own agent, which the run deletes.
It never changes the team's setting. The ui layer starts a stack of its own with dev auto-approve off, so the setting is
the only rule a publish meets, and every person signs in on the login page.

## Steps

### 1. Read the setting as a viewer

Govern, Policies, Publish reviews shows each area's mode. A viewer reads it with the controls off and no Save, and a save
the viewer sends anyway is refused (403).

### 2. Publish at once

The admin sets Agents to Publish at once and saves. The builder presses Request publish; the dialog says Publishes
immediately and the page says Published, with no review link.

### 3. Review every change

The admin sets Agents to Review every change. The builder writes a second version and presses Request publish; the
dialog offers Request publish and the page says Sent for review, with an Open review button.

### 4. Decide it

The reviewer opens the request from Reviews, presses Approve, and the request is approved. The agent's page then tells her View only, and
the server refuses her the create and the edit a builder may do (403).

### 5. Know what the setting means

Major changes only sits between the two: a role change publishes at once and a change to instructions, guardrails or
approvals opens a review. That rule is a service test, not a click path: `services/agents-service/tests/api/test_publish_policy.py`
(`test_major_reviews_a_security_change_and_publishes_a_minor_one`, `test_never_publishes_at_once_and_records_who`,
`test_always_opens_a_review_even_for_a_rename`).

## Gaps

| Product fix | Step | Tab | What is missing | Where |
|---|---|---|---|---|
| card: to file | 1 to 4 | Python, TypeScript, CLI | The SDK and the command line cannot read or set a team's publish-review mode, and cannot approve a publish request by its review id as a reviewer | `sdk/python/src/ops_ai/_client.py:352` |

## What proves it

Step 3: under Review every change the same press of Request publish that went live in step 2 is sent for review, so only
the setting differs between them. Step 4 fails if the reviewer cannot decide the request or if the agent page lets her edit.
The api layer's check 2 pairs the reviewer's refusal with the builder's success on the same two calls. Inviting a person
as a reviewer is the people-and-access job; this page signs in as the seeded reviewer.

## In the console

| # | Step | Expected |
|---|---|---|
| 1 | Ravi opens Govern, Policies, Publish reviews | Agents shows its mode, the selects are off, there is no Save |
| 2 | Priya sets Agents to Publish at once and saves | "Saved publish reviews" |
| 3 | James makes an agent and presses Request publish | The dialog says Publishes immediately; the page says Published |
| 4 | Priya sets Agents to Review every change and saves | "Saved publish reviews" |
| 5 | James writes a second version and presses Request publish | The page says Sent for review, with Open review |
| 6 | Maya opens the request in Reviews and presses Approve | The request shows Approved |
| 7 | Maya opens the agent | The page says View only |
