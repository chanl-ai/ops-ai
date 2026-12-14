# A case record keeps its case number and account id readable and masks a person's own numbers

Status: passing. Id: `uc-agents-6`. Service: `agents-service`. Layers: api.

Short title: A case record keeps its case number and account id readable and masks a person's own numbers

## Story

As a support agent, I ask the agent for Ann's case so that I can quote its number and account id and still not see
her member number, account number or SSN.

## People

| Person | Role | Does what |
|---|---|---|
| James Okoye | member | Asks the agent for Ann Lee's case in chat and reads the record |

## In this example

In this example we will ask an agent for a case record and read what the person is sent. It assumes the agent's Redact
personal data setting is on (the default) and the fake model presents the record.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | James asks for Ann's case; the record carries its case number and its account's record id as written, and masks the member number, the account number and the SSN's last four | api | 1 | 1 |
| S2 | After a reload the stored record reads the same | api | 2 | 2 |

The console draws each masked value as "Hidden" (and "(phone hidden)" inside a sentence). That wording is the console's
and is checked by its own unit tests; this use case checks the values the person's browser is sent, which are the
tokens the console words.

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL | `make db-up` |
| The run | `make usecase-test UC=uc-agents-6 LAYER=api` |
| The fake model's answer | `services/models-service/seed/demo-fake-openai/script.json` (UCAG6-CASE rule) |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | As the builder create and publish an agent (the approver approves it if it waits); ask it for Ann's case (the fake model presents CaseNumber, AccountId, memberId, accountNumber under a 15 character value, and ssnLast4) | The record streams with the case number `00044817` and the account id `001300000000ACMEAA` as written, `[account]` for the member number and the account number, `[SSN]` for the last four, and "Ann Lee" |
| 2 | Read the thread | The stored record is the same |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `agents-service/scripts/test-uc-agents-6-api.py` | `make usecase-test UC=uc-agents-6 LAYER=api` |

## Non-vacuous check

Step 1 fails if the masker hides the case number or the account id (the record then streams `[account]` for them) and
fails if it lets the member number, the 15 character value under accountNumber or the last four through. Seen failing
by reverting `_shown_as_is` in `ops_pii` in a unit run, not in this stack.
