# A connected app writes at once, and a team admin turns asking on

Status: current on this branch. Id: `uc-721`.

A developer connects an app and can write with it straight away: every tool is on and each write runs without asking.
A team admin can turn asking on for the team or one app, a test account never asks while the team keeps that on, and a
tool the team turned off says why and how to turn it on. Generic for every app; the Apps stack's header-key desk is the worked example.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A team admin turns an app on and every tool is added, writes included, none marked as asking first | api | 1-2 | 2 |
| S2 | Only a team admin turns asking on; the app's writes then wait for approval | api | 3-5 | 5 |
| S3 | A tool the team turned off is refused with the app, the tool and where to turn it on | api | 6 | 6 |
| S4 | The SDK shows the app's tools as the API does | sdk | 7 | 7 |
| S5 | In chat, a member and an admin each get Allow / Deny, and no other button, before a write; after Allow the next write asks again | ui | 8 | 8 |
| S6 | A person pressing a button on an old card or task is told it was already decided, and what waits now is open for their answer | ui | 9 | 9 |
| S7 | A reviewer approves a helper agent's change in Human Tasks, and Human Tasks lists it afterwards | ui | 10 | 10 |

## Steps

| Step | Who and what | Expected |
|---|---|---|
| 1 | (api) Priya turns the header-key desk on | Every tool on its page is added, Close a record included |
| 2 | (api) agents-service lists the team's grantable operations | Neither Close a record nor Read a record asks first |
| 3 | (api) a live run closes a record | It runs (200) with no approval |
| 4 | (api) a viewer tries to turn asking on | Refused (403) |
| 5 | (api) Priya, a team admin, turns asking on; the same run is made again | It is saved (200) and the write now needs an approval token |
| 6 | (api) Priya turns Close a record off; a run calls it | Refused TOOL_NOT_ADDED with the app, the tool's title and the app id |
| 7 | (sdk) James reads the desk's page through the SDK | The same tools, all added, as the API answers |
| 8 | (ui) James (member) and Priya (admin) ask the agent to close a record, at 1440 and 390 | A card with Allow and Deny and no other button; Allow runs that change once and the next one asks again; Deny runs nothing. While it waits, the plan's step is Waiting and ends "waiting for your approval", and the call's own row says "Waiting for your approval"; after Allow the step ends "approved", after Deny "not approved". With a reviewer chosen instead, the step ends "waiting for a reviewer to approve" |
| 9 | (ui) With the card decided or answered in another window: Send answer, Allow and Deny in chat (member and admin), Approve and Reject in Human Tasks, a member at 1440 and an admin at 390 (`UC721_OLD_CARDS=1`: each at both widths); a bulk Reject on Reviews at 1440 | Reviews filters by risk and type, with no Workflow filter and no bulk Reassign. Each says it was already decided or answered, and the newer card is open; a run that no longer waits is said in those words |
| 10 | (ui) James asks an agent that asks a second agent to close a record; Maya approves it in Human Tasks, then opens All tasks | The record is closed once, and the chat's task is listed as resolved |

## Layers

| Layer | Script | State |
|---|---|---|
| api | `tools-service/scripts/test-uc-721-api.py` | see the latest run |
| sdk | `tools-service/scripts/test-uc-721-sdk.py` | see the latest run |
| ui | `tools-service/scripts/test-uc-721-ui.mjs`; `UC721_OLD_CARDS=1` runs step 9 alone at every width, `=answer` only the refused answer | see the latest run |
