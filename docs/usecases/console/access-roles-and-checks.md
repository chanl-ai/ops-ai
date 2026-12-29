# Admins see roles, a person's effective access and why an action is refused

Status: current. Id: `uc-267`. Service: `console`. Layers: ui.

An admin answers access questions on screen: what a role allows, what a person can do and which role grants it, and
(later steps) whether one action is allowed and why a button is locked. A team switch never leaves the team they left on
screen, also when the new team's answer fails.

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL :5477 and the dev seed | The use-case stack seeds itself: Wanjiru Kamau admin of Platform and Admin in every team (a workspace admin) |
| tools-service | Started by the stack; step 8 saves one secret in Operations |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Wanjiru opens Access › Roles, then Viewer | Every role with its permissions and holders; Viewer opens as a checkbox grid (Built in) with View on Agents ticked and Edit not, and Reset to default; a built-in role has no Rename or Delete |
| 2 | She reads her own row on Members | Admin, and "Also Owner" under it for the roles she holds in every team; on a phone both stay under her pinned name |
| 3 | She opens her row | Her page lists In every team (from Admin) and In Platform (from Admin) |
| 4 | In Operations she opens Maya Okafor, checks Reviews › Decide asked for by Maya; Operations then turns Requester may decide off (the policy is on by default and saved per team) and she checks again | Allowed, granted by Reviewer; then Not allowed: "You asked for this, so someone else has to decide it." |
| 5 | James drafts an agent; Maya Okafor, a Reviewer, opens it and hovers the ⓘ beside Request publish | The button is disabled; the ⓘ gives the permission check's own reason (the person cannot publish), which roles grant it, and who to ask |
| 6 | James saves a workflow draft; Maya opens it and focuses the ⓘ beside Publish | Publish is disabled, not missing; the ⓘ gives the same reason from the check, which roles grant it, and who to ask |
| 7 | On Members in Operations, Wanjiru switches to Platform while Platform's members cannot be read, then presses Try again | While they load and once they fail, no one from Operations is listed; the page says "Couldn’t load members"; Try again lists Platform's members |
| 8 | On Connect a mailbox in Operations she opens the password picker, switches to Platform while Platform's secrets cannot be read, and opens it again | It reads "Searching…", then "Couldn’t search. Try again."; no secret of Operations is offered |
| 9 | On Members in Platform she switches to Operations and back, while Platform's members cannot be read again | The list holds Platform's own members, as they were read before, and no one from Operations |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| ui | `console/scripts/test-uc-267-ui.mjs` | passing |
