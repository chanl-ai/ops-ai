# An admin decides whether agents ask before changing an app with one switch

Status: current. Id: `uc-730`. Service: `console`. Layers: ui.

Agents change apps without asking until a team admin turns on one switch on Settings > Govern > Policies > Approvals, "Ask before an agent
changes anything in an app". Once on, the admin picks who answers: the person in the chat, or a reviewer of a chosen
role. Under Advanced, "Test accounts never ask" is on until the team saves it off, and a line points to the Roles page:
who may approve their own requests is the Approvals · decide cell, not a setting here. The old
approval rows and "Requester may decide" are no longer on Policies.
Settings, defaults and who changes them: `docs/architecture/roles-and-permissions.md`, section Approvals.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A first-time admin sees one switch, off, and is asked who answers only once it is on | ui | 1-2 | 2 |
| S2 | A reviewer role is asked for only while a reviewer answers | ui | 2 | 2 |
| S3 | Test accounts never ask is on until a team saves it off, and the saved choice survives a reload; Advanced points to the Roles page for self-approval and has no two-person switch | ui | 3 | 3 |
| S4 | Policies holds none of the approval rows and no Requester may decide, and loads without a refused request | ui | 4 | 4 |
| S5 | A saved reviewer role is kept | ui | 5 | 5 |
| S6 | A member who cannot change a setting reads why, in the permission check's own words; the page names no role itself | ui | 6 | 6 |
| S7 | A Real test run of a write on a live account shows the approval card; Deny sends nothing, Allow runs it | ui | 7 | 7 |
| S8 | On the team's defaults, a live-account test run asks the person who pressed Run, whether or not they may approve their own requests | ui | 8 | 8 |
| S9 | Someone who may change approvals, and not the tool, sets the answer for one tool; the team's other answers stay | ui | 9 | 9 |
| S10 | A reviewer's answer for a tool or an app asks which role reviews before it is saved | ui | 10-11 | 11 |
| S11 | A test run of a tool a reviewer answers says a reviewer answers it, and offers no Allow | ui | 12 | 12 |
| S12 | Asking for a tool's approval offers published workflows only | ui | 13 | 13 |
| S13 | Someone who may only read tools is offered no approval request and no Logs tab | ui | 14 | 14 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL :5477 and OPA | `make db-up` |
| The run's demo stack | the runner starts the console, platform sign-in and the services (`packages/usecase-runner/src/harness.ts`) |

Wanjiru Kamau is an admin of every team; her own team has saved no approval setting.

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Wanjiru opens Settings > Approvals | The team switch, off, and the makers switch; no question about who answers |
| 2 | She turns it on, then picks Ask a reviewer | Ask the person is chosen first and asks for no role; after she picks a reviewer, the Reviewer role picker appears |
| 3 | She opens Advanced, unchecks "Test accounts never ask", saves and reloads | It was on before; it stays off after the reload; she checks it again and saves. Advanced links to the Roles page for who may approve their own requests and shows no two-person switch |
| 4 | She opens Settings > Policies | None of the approval rows, and no "Requester may decide"; no request the page makes is refused or missing |
| 5 | She turns the switch on, picks Ask a reviewer and a role, saves and reloads | The role is still chosen |
| 6 | Ravi, a viewer, opens Settings > Approvals | The lock gives the reason `GET /v1/me/why` gives for `approvals.manage`; it does not say "Only an admin…", a wording of the page's own |
| 7 | On the team's defaults (nothing saved; the script does this before step 5, which turns the switch on with a reviewer answering), James runs a write on a live account from a tool's Test panel (Real), then answers the card | The run is held and nothing is sent; the card offers Allow and Deny and no "Allow for this chat"; Deny sends no second run; running again and choosing Allow sends the write to the app (the gateway allowed it and reached the bank) |
| 8 | On the same defaults, Priya (an admin, who holds Approvals · decide) and Lena (a chat user given only a role that runs tools) each run the same write again without answering | Both runs are held for the person's yes and nothing is sent |
| 9 | Lena, whose roles let her read tools and change approvals, opens Access and approval on the tool of step 7 and picks Ask the person | Its access setting is locked for her; the answer is saved, and an answer saved for another tool is still there |
| 10 | Priya, whose team names no reviewer role, picks Ask a reviewer on the same tool, then a role | Nothing is saved until the role is picked; then both are |
| 11 | She adds an app under By app, picks Ask a reviewer and presses Save | The row asks for a role; Save says to choose one and sends nothing |
| 12 | With a reviewer answering the tool, James runs it on the live account | The run is held; the panel says a reviewer answers this tool and has no Allow |
| 13 | He opens Request approval and searches for a published and an unpublished workflow | Only the published one is offered |
| 14 | Lena opens the tool set's Access tab, then Tools | No Request approval and no Logs tab; Priya has Logs |

## Acceptance layers

| Layer | Script | Proves |
|---|---|---|
| ui | `scripts/test-uc-730-ui.mjs` | Steps 1 to 14 in a real browser and through the tool gateway; 7 to 14 run before step 5 saves the switch on |

## Non-vacuous check

Step 3's reload check fails when the checkbox is missing from Approvals (seen before the checkbox was added: the
checkbox was not found). Step 2's picker check fails when the console draws no Reviewer role picker. Step 8 fails for
Priya when the gateway lets a holder of Approvals · decide skip the test run's own ask, and for both when a test run is
not asked at all.
