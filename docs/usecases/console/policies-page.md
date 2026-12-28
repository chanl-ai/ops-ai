# Govern > Policies reads and changes the workspace's policies

Status: current. Id: `uc-170`. Service: `console`. Layers: ui.

The console's Govern > Policies (`/settings/policies`) lists the workspace policies from
`GET /v1/policies`, one card each with its effect line and its choices, and saves one with `PUT /v1/policies/{key}`.
Whether the person may change them comes from `GET /v1/me/permissions` (settings.manage in the acting team), not from a
role named in the console. Without platform-service the page draws sample policies and says so.

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL :5477 | `make db-up` |
| platform-service's dev seed | Sam Adeyemi (Security admin, team_security), James Richardson (builder, team_ops); password `northfield-demo` |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Sam opens Policies | one card for each policy the server says this page draws (`shownOn`), none for a policy another page draws, no sample notice, Re-sign-in before deciding is Off (the open default) |
| 2 | He picks On and saves, then reloads | the server answers 200; On after the reload and in `GET /v1/policies`; he puts it back |
| 3 | James opens Policies | the same cards; a Save only on a card whose cell `GET /v1/me/permissions` says he holds, the others off; `PUT` as James on one of those answers 403 |
| 4 | On Settings > Approvals Sam turns on Ask before an agent changes anything in an app, a reviewer answering, and reloads | 200; on for his team on the server and after the reload; he turns it off again |
| 5 | He opens the Publish reviews card | It draws no editor and links to Publish reviews, the one place that setting is changed |
| 6 | Under Advanced, By app, he searches for an app that is not there, then picks the team's first app by part of its name, gives it a reviewer and saves | No app listed by default; the search is read from `GET /v1/apps` and an empty one says No app matches; 200, and the app's id is listed for his team on the server and after the reload |
| 7 | In that picker, with the search empty | Mailboxes is offered: the built-in apps stay pickable here (`GET /v1/apps`), though the Apps grid leaves them out |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| ui | `console/scripts/test-uc-170-ui.mjs` | passing, three runs in a row |

## Non-vacuous check

Step 3 goes red if a builder's cards offer a control or a Save, or if the server takes the change. Step 2 is the paired
success on the same page.
