# A risk admin downloads a project's evidence file

Status: draft. Id: `uc-1005`. Service: `platform-service`. Layers: api, sdk, cli, ui.

Short title: A risk admin downloads a project's evidence file

## Story

As a second-line risk reviewer who holds `access.manage` and audit view, I want one file per project that holds the
project as its page shows it, its documents, its latest assessment and the team's audit entries about it, so that I
can hand an examiner the record without copying it from four screens; and I want every download to be audited.

## People

| Person | Role | Does what |
|---|---|---|
| Priya Shah | admin in Operations | Downloads the evidence file |
| James Richardson | builder in Operations (a member) | Is refused the download |

## In this example

In this example Priya adds a claims triage model, assesses it (Critical) and downloads its evidence file. The file
names the project, counts its audit entries, holds the assessment and lists the project's documents from Knowledge. It
assumes the stack `make up` started with `risk_area` on and saved projects (`OPS_FLAGS=risk_area
OPS_RISK_SOURCE=stored`).

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | The file holds the project, its assessment, its documents and only its own audit entries, with counts that match | api | 1-4 | 4 |
| S2 | Each download leaves one audit entry with the counts | api | 5 | 5 |
| S3 | A member of the team without `access.manage` is refused and nothing is audited | api | 6 | 6 |
| S4 | Through the SDK, the file reads back with the project and its counts | sdk | 1-3 | 3 |
| S5 | Through the CLI, the file is saved to disk and its counts printed | cli | 1-3 | 3 |
| S6 | On the project page, Download evidence saves the file and says how many entries it holds | ui | 1-3 | 3 |

## Preconditions

| Needs | How |
|---|---|
| Local | PostgreSQL :5477 (`make db-up`); the stack `make up OPS_FLAGS=risk_area OPS_RISK_SOURCE=stored` started |
| Staging | Safe: each layer deletes the project it made |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Priya adds the claims triage model | 201 |
| 2 | Priya answers its five questions | 201; Critical |
| 3 | Priya downloads its evidence file | 200; an attachment named `<project>-evidence-<date>.json` |
| 4 | Priya reads the file | The project's id and name, the Critical assessment, a documents list, and audit entries all about this project; the counts match the lists |
| 5 | Priya reads the audit log | One `risk_project.evidence_exported` entry for the project with the same counts |
| 6 | James downloads the file | 403; no further download entry |

Each layer deletes the project it added at the end.

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `platform-service/scripts/test-uc-1005-api.py` | draft |
| sdk | `platform-service/scripts/test-uc-1005-sdk.py` | draft |
| cli | `platform-service/scripts/test-uc-1005-cli.py` | draft |
| ui | `platform-service/scripts/test-uc-1005-ui.mjs` | draft |

## Non-vacuous check

Step 4 fails while the route reads entries without the project filter: the service test
`test_an_account_admin_gets_only_this_teams_entries_about_this_project` failed that way before the target filter
(2026-12-18).
