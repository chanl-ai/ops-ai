# A Salesforce write waiting for approval is masked for a viewer and real for its approver

Status: passing. Id: `uc-agents-7`. Service: `agents-service`. Layers: api.

Short title: A Salesforce write waiting for approval is masked for a viewer and real for its approver

## Story

As an approver, I read the tax id and account number a Salesforce update would write so that I can check them before
I approve. As a viewer of the same team, I see the task and its case number but not those numbers.

## People

| Person | Role | Does what |
|---|---|---|
| James Okoye | builder | Opens a write approval for a Salesforce case update through the tasks API |
| Maya | approver | Reads the waiting task as the inbox does |
| Rohan | viewer | Reads the same task as the inbox does |

## In this example

In this example a write waits for approval with Salesforce custom fields in its input: `Tax_ID__c`,
`Account_Number__c`, `Case_Number__c` and the lookup `Account__c`. It assumes the seeded roles and no model.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | Maya, who may decide the task, reads every value as written | api | 1 | 1 |
| S2 | Rohan reads the tax id and the account number masked, even though the account number has the shape of a record id | api | 2 | 2 |
| S3 | Rohan still reads the case number, the Account record id and the subject | api | 3 | 3 |

## Preconditions

| Needs | How |
|---|---|
| platform-service with the dev seed's roles, agents-service and a workflow worker | `people_stack` and `engine_worker` in `lib/usecase_harness.py` |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 0 | James opens a `write_approval` task whose call is `update_case` with the four custom fields and a subject | 201 |
| 1 | Maya reads the task | `98-7654321`, `001300000000ACM`, `00045120`, `001300000000ACMAA2` and the subject as written |
| 2 | Rohan reads the task | `[tax ID]` and `[account]` in place of the tax id and the account number |
| 3 | Rohan's read | The case number `00045120`, the record id `001300000000ACMAA2` and the subject as written |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `agents-service/scripts/test-uc-agents-7-api.py` | `make usecase-test UC=uc-agents-7 LAYER=api` |

## Non-vacuous check

Step 2 fails on develop before this change: the masker kept `Tax_ID__c` because its name splits to `tax`, `id`, `c`,
and kept a record-shaped value under `Account_Number__c` as a lookup id.
