# A risk admin keeps a risk register

Status: draft. Id: `uc-1010`. Service: `platform-service`. Layers: api, sdk, cli.

Short title: A risk admin keeps a risk register

## Story

As a risk admin, I want the risks I record on an AI project to be saved on the server so that they survive a reload,
my teammates see the same register, and the reviews the intake asks for reach the Reviews queue.

## People

| Person | Role | Does what |
|---|---|---|
| Priya Shah | admin | Adds the project, records and closes a risk, sends the intake |
| A second session of the same team | admin | Reads the register and makes an edit from an older copy |
| James Richardson | builder | A team member without AI Risk; is refused |

## In this example

In this example we will add a loan letter drafter, record one accuracy risk on it, rate what is left after the
fix, close the risk, and send the intake. It assumes the stack runs with the AI Risk area on and saved data
(`OPS_FLAGS=risk_area OPS_RISK_SOURCE=stored`).

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | The admin records a risk and a second session sees it from the server | api | 1-4 | 4 |
| S2 | The admin rates what is left and closes the risk; an edit from an older copy is refused | api | 5-7 | 6 |
| S3 | The intake asks for its reviews, each with an id, and only the Reviews queue's tool decides them | api | 8-9 | 9 |
| S4 | A team member without AI Risk cannot read or add risks | api | 10 | 10 |
| S7 | The Portfolio counts the open risks and overdue mitigations from the register | api | 11-12 | 12 |
| S5 | The admin keeps the register and sends the intake with the Python SDK | sdk | 2-8 | 6 |
| S6 | The admin keeps the register with `opsai risk register` | cli | 2-7 | 6 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL and OPA | `make db-up` |
| A stack with AI Risk on and saved data | `make up OPS_FLAGS=risk_area OPS_RISK_SOURCE=stored` |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | The admin adds the loan letter drafter | 201 |
| 2 | The admin adds a risk rated likelihood 3, impact 5 | 201; score 15, band high, open |
| 3 | The same add is sent again | 200 with the saved risk; still one risk |
| 4 | A second session reads the register | One risk with the same title |
| 5 | The admin records a residual rating of 1 by 4 | 200; residual score 4, band low |
| 6 | The second session edits from the revision before step 5 | 409 `stale_revision` |
| 7 | The admin closes the risk | 200; status closed, still in the register |
| 8 | The admin sends the intake with personal data and a vendor model | 201; a privacy and a vendor review, each waiting with its own id |
| 9 | The admin calls the decision route directly | 403 `service_required` |
| 10 | The builder reads and adds risks | 403 for each |
| 11 | The admin adds three more open risks, one due yesterday | The Portfolio reads 3 more open risks, 1 more overdue mitigation and 1 more project with one |
| 12 | The admin closes one of the three | The Portfolio reads 2 more open risks than before step 11; the overdue counts stay |

The sdk and cli layers run steps 2 to 7 with the same expectations; the SDK raises `Conflict` with code
`stale_revision` at step 6, and the CLI exits non-zero naming it. The sdk layer also runs step 8. Steps 9 and 10 need
a second role's session, and steps 11 and 12 read the Portfolio route, so they run in the api layer only.

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `platform-service/scripts/test-uc-1010-api.py` | written, passes |
| sdk | `platform-service/scripts/test-uc-1010-sdk.py` | written, passes |
| cli | `platform-service/scripts/test-uc-1010-cli.py` | written, passes |

## Non-vacuous check

Step 9 failed on its first runs (400 `validation_failed`, the body lacked the project and assessment ids) before it
reached the token check, which showed the route reads the body first and the check could go red. Steps 2 to 7 fail
on a stack that shows sample data, where adding a risk answers 409 `sample_source`.
