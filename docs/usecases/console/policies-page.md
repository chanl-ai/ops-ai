# Govern > Policies reads and changes the workspace's policies

Status: current. Id: `uc-170`. Service: `console`. Layers: ui.

The console's Govern > Policies (`/govern/policies`) lists the workspace policies from
`GET /v1/policies` whose `shownOn` is `policies`, one card each with its effect line and its choices, and saves one with `PUT /v1/policies/{key}`.
Whether the person may change them comes from `GET /v1/me/permissions` (for most settings.manage, held in the Security
team or in every team), not from a role named in the console. Without platform-service the page draws sample policies and says so.

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL :5477 | `make db-up` |
| platform-service's dev seed | Sam Adeyemi (Security admin, team_security), James Richardson (builder, team_ops); password `northfield-demo` |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Sam opens Policies | one card per policy the server lists for this page, each with its title and control; no sample notice; Step-up on every approval is Off (the open default) |
| 2 | He picks On and saves, then reloads | the server answers 200; On after the reload and in `GET /v1/policies`; he puts it back |
| 3 | James opens Policies | the same cards; he may change the ones his role covers (reviews, workflows and documents); every other card is locked with the reason and has no Save, and the server refuses exactly those with 403 |
| 4 | Sam sets the per-team switch Page images to the model to On and reloads | 200; On for his team on the server and after the reload; he puts it back |
| 5 | He opens the Publish reviews card | It draws no editor and links to Publish reviews, the one place that setting is changed |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| ui | `console/scripts/test-uc-170-ui.mjs` | passing (2026-12-28) |

## Non-vacuous check

Step 1 was seen failing while it looked for the approval rules, which are drawn on Approvals (`uc-730`). Step 3 was
seen failing while it expected no Save on any card; it goes red when a card and the server's answer differ.
