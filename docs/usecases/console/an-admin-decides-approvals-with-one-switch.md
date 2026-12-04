# An admin decides whether agents ask before changing an app with one switch

Status: current. Id: `uc-730`. Service: `console`. Layers: ui.

Agents change apps without asking until a team admin turns on one switch on Settings > Govern > Policies > Approvals, "Ask before an agent
changes anything in an app". Once on, the admin picks who answers: the person in the chat, or a reviewer of a chosen
role. A second switch beside it decides whether writes their maker marks "ask first" wait. Under Advanced, the
two-person rule is off until the team turns it on, and "Test accounts never ask" is on until the team saves it off. The old approval rows and "Requester may decide" are no longer on Policies.
Settings, defaults and who changes them: `docs/architecture/roles-and-permissions.md`, section Approvals.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A first-time admin sees the team switch, off, beside the makers' ask-first switch, and is asked who answers only once it is on | ui | 1-2 | 2 |
| S2 | A reviewer role is asked for only while a reviewer answers | ui | 2 | 2 |
| S3 | Test accounts never ask is on until a team saves it off, and the saved choice survives a reload | ui | 3 | 3 |
| S4 | Policies holds none of the approval rows and no Requester may decide, and loads without a refused request | ui | 4 | 4 |
| S5 | The two-person rule starts off, and a saved choice is kept | ui | 5 | 5 |
| S6 | A member who cannot change a setting reads the reason the permission check gives, which names the role that can | ui | 6 | 6 |
| S7 | A Real test run of a write on a live account shows the approval card; Deny sends nothing, Allow runs it | ui | 7 | 7 |
| S8 | On the team's defaults, a live-account test run asks the person who pressed Run, whether or not they decide reviews | ui | 7b | 7b |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL :5477 and OPA | `make db-up` |
| The run's demo stack | the runner starts the console, platform sign-in and the services (`packages/usecase-runner/src/harness.ts`) |

Wanjiru Kamau is an admin of every team; her own team has saved no approval setting.

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Wanjiru opens Settings > Govern > Policies > Approvals | Two switches: the team switch, off, and the makers' ask-first switch; no question about who answers; no two-person rule until Advanced opens |
| 2 | She turns it on, then picks Ask a reviewer | Ask the person is chosen first and asks for no reviewer role; after she picks a reviewer, the reviewer role is asked for |
| 3 | She opens Advanced, unchecks "Test accounts never ask", saves and reloads | It was on before; it stays off after the reload; she checks it again and saves |
| 4 | She opens Settings > Govern > Policies | None of the approval rows, and no "Requester may decide"; no request the page makes is refused or missing |
| 5 | She opens Advanced, turns the two-person rule on, saves and reloads | It was off before; it is still on after the reload |
| 6 | Ravi, a viewer, opens Settings > Govern > Policies > Approvals | The lock gives the reason `GET /v1/me/why` gives for approvals.manage ("Your role cannot manage this; an Admin can.") and who to ask |
| 7 | On the team's defaults (nothing saved, two-person rule off), James, a Builder who decides reviews, runs a write on a live account from a tool's Test panel (Real), then answers the card | The run is held and nothing is sent; the card offers Allow and Deny and no "Allow for this chat"; Deny sends no second run; running again and choosing Allow sends the write to the app (the gateway allowed it and reached the bank) |
| 7b | On the same defaults, James and Lena (a chat user given only a role that runs tools, so she decides no reviews) each run the same write again without answering | Both runs are held for the person's yes and nothing is sent |

## Acceptance layers

| Layer | Script | Proves |
|---|---|---|
| ui | `scripts/test-uc-730-ui.mjs` | Steps 1 to 7b in a real browser and through the tool gateway; 7 and 7b run before step 5 saves the two-person rule |

## Non-vacuous check

Step 3's reload check fails when the checkbox is missing from Approvals (seen before the checkbox was added: the
checkbox was not found). Steps 7 and 7b fail for James when the gateway lets a person who decides reviews skip the test run's ask (seen on CI
before the gateway fix: the gateway allowed the first run and it reached the bank).
