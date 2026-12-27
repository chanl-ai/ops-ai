# Audit

Status: current. Id: `uc-025`. Service: `platform-service`. Layers: api, sdk, cli, ui.

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL :5477 | `make db-up` |
| A running stack, for the SDK and CLI layers | `make up` |
| Free use-case ports | the runner picks free ports and its own database; or set the OPS_USECASE_* ports and OPS_USECASE_DB |

The API script starts platform-service in dev on the run's database: its own migration chain, the dev seed (tenant
`local` (the tenant dev auth and every service seed use), team `team_ops` with Priya Shah admin, James Richardson builder, Maya Okafor approver, all on the demo
password `northfield-demo`), the public app and the internal one. No model is called.

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Priya, acting in team_ops, invites a viewer with her own X-Request-Id; read the audit | One `member.invite` entry with Priya as actor, a request id and the member as target |
| 2 | The invitee accepts | A `member.accept` entry |
| 3 | Priya changes the member's role | A `member.role` entry |
| 4 | Priya removes the member | A `member.remove` entry |
| 5 | Priya exports the member entries as CSV (`GET /v1/audit/export?format=csv&targetKind=member`) | A `text/csv` attachment named `audit-log-<date>.csv` holding the invite, member entries only; an `audit.export` entry with the row count |
| 6 | Maya, made a viewer, reads `/v1/audit` and its export | 403 for both |
| 7 | Read platform-service's log of the run | Every line is one JSON object; the invite's lines carry its X-Request-Id, tenant `local` and team `team_ops` ([logging](../../packages/ops_service_kit/logging.md)) |

## SDK and CLI layers

| # | Step | Expected |
|---|---|---|
| 1 | `ops.raw.platform.audit_export(format="jsonl")` | The file's text, one entry per line |
| 2 | `audit_export(format="csv", action="audit.export")` | Only `audit.export` entries, the first export's among them; both exports recorded with format and row count, newest first |
| 3 | `opsai audit export --action audit.export --out audit.csv --as admin`, after one export | The CSV written to the file, columns `at`, `actorName`, `actorEmail` first, only `audit.export` entries in it |

## UI layer

| # | Step | Expected |
|---|---|---|
| 1 | Priya invites a viewer and the newcomer accepts (through the API); Priya opens the audit log | Rows "Invited <email> as viewer" by Priya Shah and "<email> accepted the invitation and joined" by the newcomer, from `GET /v1/audit`; Export is offered |
| 2 | Priya opens Access changes | Its count equals the service's `viewCounts.access`; only member and key entries |
| 3 | Priya presses Export | One `GET /v1/audit/export?format=csv&view=access`; the browser saves `audit-log-<date>.csv`, which holds the newcomer's entries |
| 4 | James, a builder, opens the audit log | The entries are listed as for Priya and Export is offered; the service answers 200 (a builder holds `audit.view`) |
| 5 | Maya, an approver, opens the audit log | "Only a team admin reads the audit log" with no Export button; the service answers 403 |
| 6 | James asks to publish two agents, Maya approves one and rejects the other with a reason (through the API); Priya opens Publishes and approvals | One row each for asked, approved, published and rejected, naming the person, the agent and its version, the rejection with its reason |
| 7 | Maya sends a third request back with a reason; James asks again and withdraws it (through the API); Priya opens both rows | The row sent back shows its reason under Reason; the withdrawn one has no Reason |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `platform-service/scripts/test-uc-025-api.py` | passing |
| sdk | `platform-service/scripts/test-uc-025-sdk.py` | passing |
| cli | `platform-service/scripts/test-uc-025-cli.py` | passing |
| ui | `platform-service/scripts/test-uc-025-ui.mjs` | passing |

## Non-vacuous check

`a viewer reading the audit is 403`: with the admin check on the audit route removed, Maya reads it (200) and the
check fails. Step 6 failed while uvicorn printed its own text lines (every line parses) and while the request line
could not see the caller's context (tenant and team null).

SDK and CLI layers: with the export ignoring its filters, SDK step 2 and CLI step 3 fail. This needs a log that also
holds another entry Priya may read, such as an invite.

UI layer: with the console's platform adapter not applied, steps 1 to 3 fail. With publishes leaving no entry, step 6 finds no row.
