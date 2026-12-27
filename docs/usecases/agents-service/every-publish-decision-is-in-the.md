# Every publish decision is in the audit log

Status: current. Id: `uc-1321`. Service: `agents-service`. Layers: api, sdk, cli.

Short title: Every publish decision is in the audit log

## Story

As a team admin, I want the audit log to say who asked for each publish, who decided it and why, so that I can answer
for what my team put live.

## People

| Person | Role | Does what |
|---|---|---|
| James Richardson | builder | Makes two agents and asks to publish both |
| Maya Okafor | approver | Approves one and rejects the other with a reason |
| Priya Shah | admin | Turns publish review on for agents, then reads and exports the audit log |
| Ravi Menon | viewer | Opens the audit log and is refused |

## In this example

In this example we will ask to publish two agents, approve one, reject one, and read every step back in the audit log.
It assumes a team whose publishes are reviewed; each script turns review on for agents and puts the setting back.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A builder asks to publish two agents and a reviewer decides both | api | 1, 2, 3 | 3 |
| S2 | An admin opens Publishes and sees who asked, who decided and why, and nothing that was refused | api | 4 | 4 |
| S3 | A viewer cannot read the log | api | 5 | 5 |
| S4 | A developer does the same through the SDK | sdk | 6, 7 | 7 |
| S5 | An admin does the same from the command line and exports the entries | cli | 8, 9 | 9 |

## Preconditions

| Needs | How |
|---|---|
| A running stack | `make up` |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | James asks to publish version 1 of both agents (`POST /v1/agents/{id}/publish-requests`) | Both requests are pending |
| 2 | James approves his own request; Maya rejects the other and gives no reason | 403 and 400 |
| 3 | Maya approves the first and rejects the second with a reason, then tries to approve the second (`POST /v1/publish-requests/{id}/decision`) | 200, 200 and 409 |
| 4 | Priya reads the log's Publishes view (`GET /v1/audit?view=publishes`) | Five entries: asked, approved and published for the first, asked and rejected for the second, each with the person, the agent's name and the version, the rejection with its reason in the line and on its own (`reason`), the publish with the version it replaced. Nothing from step 2 and no second decision from step 3 |
| 5 | Ravi reads the same view | 403 |
| 6 | The SDK asks for two publishes, approves one and rejects one | Each call answers with the request as it now stands |
| 7 | The SDK reads the Publishes view | The same five entries |
| 8 | `opsai` asks for two publishes, approves one and rejects one | Each command succeeds |
| 9 | `opsai audit export` | The same five entries in the file |

The console's Publishes and approvals tab is step 6 of the UI layer of [uc-025](../platform-service/audit-log.md).

A second time is step 3: the decision that comes second is refused and leaves no entry. A connection lost in the middle
and a service restart in the middle do not apply here: an entry is saved with its change or neither is, and the worker
delivers saved entries when it is back.

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `agents-service/scripts/test-uc-1321-api.py` | passing |
| sdk | `agents-service/scripts/test-uc-1321-sdk.py` | passing |
| cli | `agents-service/scripts/test-uc-1321-cli.py` | passing |

## Non-vacuous check

With publishes leaving no entry, steps 4, 7 and 9 fail: the log holds none of the five lines.
