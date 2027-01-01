# A write runs only after as many people as its policy names approve it

Status: passing. Id: `uc-049`. Service: `agents-service`. Layers: api, ui.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | James's chat drafts a write whose policy needs two approvers, and it waits | ui | 2 | 2 |
| S2 | The held write waits for the reviewer in Human Tasks; Maya approves it and the write waits for a second person with nothing run | ui | 3 | 3 |
| S3 | Maya cannot approve it a second time | ui | 4 | 4 |
| S4 | Priya approves as the second person, and the write runs once | ui | 5 | 5 |
| S5 | Both approvals are saved but the write was not sent on; Priya approves again and it runs once | ui | 7 | 7 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL and OPA | `make db-up` |
| agents-service on the scripted model, with tools-service as its gateway | started by the script on the run's own ports |
| `psql` on the path | step 7 writes the second approval into the script's own database, since no route saves one without sending the write |
| A bank system on https | the fake bank (`lib/fake_bank_https.py`), listed on egress with its private range |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | A draft module with one write on the fake bank; `PATCH` its operation to `approvers: 2`; Security approves the review | 200; `GET /v1/tools/{name}` answers `approval.approvers` 2 |
| 2 | Grant the write to a new agent, publish it, and have the scripted model call it in chat | the turn stops on an approval card that asks neither approver to sign in again; the reviewer's open queue lists the held write as waiting |
| 3 | Maya opens the held write in Human Tasks, sees it waiting for her, and approves | 200, state `awaiting_second`; the fake bank receives nothing |
| 4 | Maya approves again | refused; still nothing at the bank |
| 5 | Priya approves | 200, state `approved`; the bank receives the POST once |
| 6 | `GET /v1/executions?tool=` | one row, allowed and ok |
| 7 | A second held write: Maya approves it, and the script writes Priya's approval into the database with `psql`, so both are saved and nothing is sent on; Priya opens it and approves again | the button reads Approve; 200; the write runs once |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `agents-service/scripts/test-uc-049-api.py` | passing |
| ui | `agents-service/scripts/test-uc-049-ui.mjs` | passing: the chat, Human Tasks as Maya then Priya, and the executions log |

## Non-vacuous check

Step 1's policy check was seen failing (`approvers` 1) while a draft module's edit kept a baseline taken before the
edit; steps 3 to 5 then failed with the write running on the first approval. OPA refusing a token naming one person
under `approvers: 2` is `test_calls.py::test_a_write_whose_policy_needs_two_approvers_refuses_a_token_naming_one`,
seen failing with the rule removed. Step 7 was seen failing on the page before its change: the button read
Waiting on second approver and could not be pressed.
