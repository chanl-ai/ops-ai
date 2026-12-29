# The live settings follow the approved tree

Status: current. Id: `uc-152`. Service: `console`. Layers: ui.

The settings pages move to one tree a page at a time. Inside settings the app sidebar is replaced by the settings sidebar (back arrow, Find, Workspace,
Team and Govern groups, My account at the foot); a moved page answers at its new route and its old route redirects.
Workspace policies are read and changed at `/govern/policies` (`uc-170`), which the same sidebar lists.

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL :5477 | `make db-up` |
| platform-service's dev seed | Sam Adeyemi (Security admin), Wanjiru Kamau (workspace admin), Priya Shah (team admin), James Richardson (builder), Ravi Menon (viewer) and Lena Brandt (chat user); password `northfield-demo` |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Sam opens Storage | the app sidebar is gone; the settings sidebar shows a back arrow, Find, Workspace, Team, Govern and My account, and no role switch |
| 2 | He presses F, types "storage" and picks the result | Find has focus; Storage opens |
| 3 | He opens Secrets | the header names it and holds Add secret, once |
| 4 | He opens each moved page by its old route | it lands on the new route |
| 5 | James, a builder, opens Workspace › General | the name is locked, and the lock names the permission it needs in every team, not a role |
| 6 | Ravi, a viewer, opens Approvals, Policies and Publish reviews; Lena, a chat user, opens them too | each lock gives the reason `GET /v1/me/why` gives for its cell; Lena is told the page is not hers, and no request is refused |
| 7 | Ravi and Lena open Security › Egress | Ravi's lock gives the check's reason for secrets_egress.manage; Lena is told the page is not hers, and no request is refused |
| 8 | Ravi and Lena open Agent instructions | Ravi's lock gives the check's reason for settings.manage; Lena is told the page is not hers, and no request is refused |
| 9 | On an install without the `sample_settings` flag he looks for Usage, Notifications, Webhooks, Gate policies and My security, and opens the Wiki's two addresses | no link or Find result offers them, and each route answers not found |
| 9a | Sam opens Workspace › General and Team › General | the first holds the workspace name, the second the default agent; neither shows a sample card |
| 9b | James opens an agent's menu | it has no Save as template |
| 10 | Wanjiru, a workspace admin whose rights are held in every team, opens Policies in Operations | every card opens, memory retention and Re-sign-in included, and memory retention saves |
| 11 | Wanjiru reads the memory retention card | Changed by names the workspace role that gives the right |
| 12 | Priya opens Policies | memory retention and Re-sign-in are locked, each with the reason `GET /v1/me/why` gives |
| 13 | Sam, a viewer in Operations, opens Policies and Approvals there | the policies of the workspace open and memory retention saves; the team's own rules are locked with the reason |

## Moved so far

| Old route | New route |
|---|---|
| `/settings/publish-reviews` | `/settings/policies/publish-reviews` |
| `/settings/general` | `/settings/team` |
| `/account` | `/settings/account` |
| `/settings/secrets` | `/integrations/credentials` (Secrets tab) |
| `/settings/egress` | `/settings/security/egress` |
| `/settings/sign-in` | `/settings/security/sign-in` |
| `/settings/api-keys` | `/settings/team/api-keys` |
| `/settings/storage` | `/settings/workspace/storage` |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| ui | `console/scripts/test-uc-152-ui.mjs` | not run |

## Non-vacuous check

Step 1 goes red when the shell keeps the app sidebar on `/settings` routes. Step 4 goes red for any page whose old route
renders it instead of redirecting.
