# Renewing the sign-in token before a request leaves

Status: proposed design for review, revised 2026-12-18 after the first review (decisions 8, 9 and 15, and the
`receivedAt` rule). Nothing on this page is built until its change merges. An earlier unmerged attempt
exists; the section "The earlier attempt" judges it.

The console keeps a person signed in with a short-lived token that it renews in the background. When a tab sleeps, the
renewal runs late, a request leaves with a token that has already lapsed, and the browser logs a refusal before the
console renews and sends the request again. If the sign-in service cannot be reached at that moment, the second send is
refused too, and the console reads that as "signed out": it sends the person to the sign-in page, or on a fresh page
load tells them their session has ended, while the session is still valid. This page makes the console renew a token
that is about to lapse before the request leaves, share one renewal between every request that needs it, tell "the
session is over" apart from "the sign-in service cannot be reached", and never spend one refresh token twice.

## One-page pitch

| | |
|---|---|
| Problem | Renewal is a timer set 60 seconds before expiry. Background tabs and a sleeping laptop run it late, so a call can leave with a lapsed token. Renewal has two outcomes, signed in or signed out, so a service that cannot answer is read as "signed out" (see "Today's behaviour") |
| Journey | A person leaves a review open, returns after a meeting and clicks Approve. Today the click usually works after a hidden refusal and one resend. When the sign-in service is restarting, the resend fails too, and the person lands on the sign-in page or sees "Your session has ended" while still signed in. After this change the click waits for one renewal and goes out once. When the service cannot be reached the person sees the existing "can't reach its services" notice with Try again, and keeps their place |
| Thinnest solution | The one request function asks the renewal owner before sending. The owner renews once for everyone waiting and answers fresh, over or unavailable. A lapsed token with no renewal available is not sent. A refusal ends the session in every tab, since the service has already revoked it. A renewal that hits its time limit is aborted and writes nothing |
| Out of scope | Pre-send renewal in the Python and TypeScript SDKs and the command line, a server field that gives the token's lifetime and the grace, the embedded widget's session, a screen setting for renewal timing. The wishlist sizes each |
| Owner decisions | Three, below. Every other choice is decided in "Decisions" |

| # | Question, in plain words | Recommendation |
|---|---|---|
| 1 | If the sign-in service is down, people keep working until their 15-minute token ends, then see "can't reach its services". A longer token would carry them further through an outage and would keep a stolen token working longer. Keep 15 minutes? | Keep 15 minutes. The lifetime stays one install setting that this design does not touch |
| 2 | Should renewal timing (how early to renew, how long to wait, how fast to retry) be a Sign-in setting? | No. The lead follows the token lifetime and the rest ships with the console (see "Settings") |
| 3 | Ship the console alone first, and handle the SDKs, the command line and a server lifetime field later? | Yes. The console is where the person is bounced. The later items are sized in "The wishlist" |

## Today's behaviour

Not walked in a browser: this checkout has no console tooling installed. Every row is read from code on the current
development branch and marked **read**. Tests T1 and T6 in "Acceptance tests" are the walk; each must fail on this code
before anything changes. A file name given without its folder is either one of these five, which share their names with
other files, or the only file of that name in the repository:

| Short name | Path |
|---|---|
| `platform.ts` | `apps/console/src/lib/auth/providers/platform.ts` |
| `auth.py` | `services/platform-service/src/ops_platform/auth.py` |
| `identity.py` | `services/platform-service/src/ops_platform/store/identity.py` |
| `settings.py` | `packages/ops_service_kit/src/ops_service_kit/settings.py` |
| `overview.md` | `docs/services/platform-service/overview.md` |

| # | What happens today | Evidence | Mark |
|---|---|---|---|
| R1 | The token lives 15 minutes. The reply's `expiresAt` is the token's expiry (now plus the token lifetime), not the session's | `services/platform-service/src/ops_platform/auth.py:382-389`; `packages/ops_service_kit/src/ops_service_kit/settings.py:627` (default 900, 1 to 3600) | read |
| R2 | The console renews on a timer set to `expiresAt` minus 60 seconds. Browsers hold timers in a hidden tab and stop them while a laptop sleeps, so the timer can run after the token lapsed | `apps/console/src/lib/auth/providers/platform.ts:33` (`REFRESH_LEAD_MS`), `:134-137` (`schedule`) | read |
| R3 | Every browser call to a service goes through one function, which reads the token and sends it. It never looks at the expiry | `apps/console/src/lib/api/request-identity.ts:43-50` (`fetchWithIdentity`), `:32-37` (`identityHeaders`) | read |
| R4 | A 401 renews once and sends once more. A call that went out before another call renewed sends again with the newer token instead of renewing | `request-identity.ts:45-49` | read |
| R5 | A renewal that fails for any reason other than a 401 (network error, 5xx) keeps the session, sets a retry in 15 seconds and returns the old, lapsed session. `renew()` therefore answers with an identity, and R4 sends the same lapsed token again | `platform.ts:164-185` (the catch at `:175-184`), `:228-231` (`renew`), `request-identity.ts:49` | read |
| R6 | That second 401 reaches the caller as an `ApiError` with status 401, which the shell reads as `signed_out`. A 401 on the teams read sends a signed-in person to the sign-in page. The sign-in layout sends a signed-in person straight back, so the page flickers between the two until a renewal succeeds | `apps/console/src/lib/api/http.ts:72-76`; `apps/console/src/lib/session-gate.ts:19-26`; `apps/console/src/app/_shell/app-shell.tsx:84-86,110`; `apps/console/src/app/(auth)/layout.tsx:18-21` | read |
| R7 | A page load with the token lapsed and the sign-in service unreachable: `getSession` refreshes, gets the stale session back, and `isExpired` (compares the token's expiry with now) maps it to status `expired`. The shell shows the full-page "Your session has ended", whose button ends the valid session. The saved query cache is wiped on the same status | `platform.ts:232-251` (`:235`); `apps/console/src/lib/auth/provider.ts:137`; `apps/console/src/hooks/auth-queries.ts:24`; `app-shell.tsx:115`, `:258-282`; `apps/console/src/app/providers.tsx:29` | read |
| R8 | The same page load, when the refresh failed with a non-401 and the once-per-load session check then reaches the service: the check sends the lapsed token, the service answers 401, and the console reads "signed out elsewhere" and clears shared storage, so every tab is signed out and the refresh token was never refused | `platform.ts:237-249` (`:243-245`) | read |
| R9 | A refusal clears shared storage unconditionally, which signs out every tab, including a tab that holds newer tokens from a renewal that succeeded. On the service's rule this is correct: a refused token revokes the whole session, so those newer tokens are already dead | `platform.ts:175-179` (`write(null)`), `:125-133`; `identity.py:359-373` | read |
| R10 | Direct uploads read the token once and never renew or retry | `apps/console/src/lib/api/files-service-http.ts:25` (`identityHeaders()`) | read |
| R11 | The adopt check that lets a second tab take the first tab's new tokens requires more than 60 seconds left. A token lifetime of 60 seconds or less (allowed, and used by the use cases) never passes it, so every tab renews | `platform.ts:168`; `settings.py:627`; `docs/usecases/platform-service/scripts/test-uc-021-api.py:17` | read |
| R12 | The refresh request has no time limit. A request that never answers holds the shared renewal, and the cross-tab lock, open for every caller | `platform.ts:145-156` (`call`), `:187-199` | read |
| R13 | Without the Web Locks API (not available in pages served over plain http other than localhost) two tabs renew at once, with no cross-tab protection | `platform.ts:190-193` | read |

Where it stops today: before a request leaves nothing checks the token, and the renewal answer has two states, so a
service that cannot answer becomes a second 401 and a bounce (R5, R6), or a wiped session (R7, R8).

### The service's rule, exactly

The rule is `rotate` in `services/platform-service/src/ops_platform/store/identity.py:299-373`, called from
`auth.py:234-259`. Every refusal is the same 401 with the same words. The operator documentation says the same
(`docs/services/platform-service/overview.md:56`, `docs/architecture/identity-and-tenancy.md:69-84`).

| Case | Presented token | What the service does | Evidence |
|---|---|---|---|
| Renewed | The stored current one | Stores the new hash, keeps the old as previous with the rotation time, returns a new token pair | `identity.py:327-338` |
| Renewed in grace | The stored previous one, rotated within the refresh grace (30 seconds, at most 60) | Stores a new current hash and leaves the previous hash and rotation time as they were; audits `auth.refresh_grace`. The token from the lost reply now matches neither stored hash | `identity.py:339-358`; `settings.py:632`; `auth.py:244-245` |
| Ended | Anything else on a live session: the previous one after the window, a token two rotations back, the token a grace retry let go of, a guess | Revokes the whole session, audits `auth.refresh_reuse`, answers 401 | `identity.py:359-373` |

A pending change to this rule, not yet merged (read from its diff only), splits "Ended" in two: a previous token after
the window still ends the session, and a token that matches nothing is refused alone and leaves the session as it was.
It also keeps the owner's token as the previous one after a grace renewal. This design does not depend on it. "Two
renewals racing" shows what changes for the console if it lands.

## Parts that already do this job

| Part | Where | Job it does today | Verdict |
|---|---|---|---|
| Renewal owner | `apps/console/src/lib/auth/providers/platform.ts:164-199` | Rotates the refresh token; single flight in the tab (`refreshing`); cross-tab lock (`REFRESH_LOCK`); adopts another tab's tokens | Stays the only owner |
| Timer | `platform.ts:134-137` | Starts a renewal 60 s before expiry | Stays as the early path; no longer the only one |
| Cross-tab adoption | `platform.ts:139-143` (`storage` event), `:166-171` | Follows another tab's renewal or sign-out | Stays; the lead used at `:168` changes |
| Request seam | `apps/console/src/lib/api/request-identity.ts:9-50` | Attaches the token; renews once after a 401 | Changes: asks the owner before sending |
| Source wiring | `apps/console/src/lib/api/index.ts:240` | `setIdentitySource({ current, renew })` | Changes with the interface |
| Raw header reader | `request-identity.ts:32-37`, used at `files-service-http.ts:25` | Reads the token for a direct upload | Replaced by an async reader that asks the owner |
| Calls through the seam | `http.ts:67`, `ops-sdk.ts:31`, `chat-http.ts:51,105`, `skills-http.ts:53`, `batches-http.ts:19`, `files-service-http.ts:42` | Every person-token call from the browser | No change; they inherit pre-send renewal |
| Session status | `apps/console/src/hooks/auth-queries.ts:20-33`, `provider.ts:137` | Maps a session to `signed_in`, `expired` or `signed_out` | Changes: a lapsed token with renewal unavailable is not `expired` |
| Shell states | `app-shell.tsx:116,180-200` (`ServicesUnavailable`, with Try again), `:227-256` (`SessionEndedDialog`), `:258-282` (`SessionExpired`) | One state per outage and per ended session | Reused; the copy of the two ended states changes |
| Unreachable test | `apps/console/src/lib/api/unreachable.ts:6-13,42-46,59` | The one definition of "the services could not answer", the read retries (four, at 1, 2, 4, 8 s) and the banner copy | Reused; learns one more error |
| Service rotation and grace | `identity.py:299-373`, `auth.py:234-259`, `settings.py:627,632` | The rule above | Unchanged |
| Services' use of the person's token | Services verify the token and call each other with service tokens and per-call acting-for tokens (`docs/architecture/identity-and-tenancy.md`, "What each outbound call carries") | They never hold a refresh token | Out of scope |
| Other renewals of other credentials | Assistant (MCP) sessions renew at `/oauth/token` with no grace window (`identity-and-tenancy.md:69-84`); the embedded widget's session asks its loader for a new one on a 401 (`apps/embed/src/widget-api/index.ts:24-42`) | Different credentials with their own owners | Untouched |
| TypeScript and Python SDK transports | `sdk/typescript/src/transport.ts:92-118,152-164,184`, `sdk/python/src/ops_ai/_transport.py:166-182,199-210,230` | Renew once after a 401, single flight per process; the TypeScript one shares tokens between clients made from one sign-in (`transport.ts:20-28`) | Separate owners; a later item |
| Permission change | `packages/ops_identity/src/ops_identity/resolve.py:205-228` | Answers 401 `permissions_changed` to a still-valid token issued before a role change; a renewal returns a token with the new roles | The 401 path stays as the backstop (decision 6) |

One owner per fact: the renewal owner is the console's provider. The request seam asks it and never renews on its own.

## The wishlist

Sizes: S under a day, M one to three days, L more. Impact is the effect on the person. A fresh reviewer cuts this list.

| # | Item | Layer | Size | Impact | In this change |
|---|---|---|---|---|---|
| W1 | Ask the owner before sending; wait for one shared renewal when the token is in its lead window or lapsed | console | S | High | Yes |
| W2 | Three outcomes (fresh, over, unavailable) instead of two; a lapsed token with no renewal is not sent | console | M | High | Yes |
| W3 | Page load with the service unreachable keeps the session and shows the "can't reach" state; the once-per-load check never sends a lapsed token | console | S | High | Yes |
| W4 | A refusal ends the session in every tab with no adoption; a reply is written to storage only while it still holds the refresh token the request carried | console | S | High | Yes |
| W5 | Lead derived from the token lifetime so lifetimes of 10 s and more work, and the adopt check uses it | console | S | Medium | Yes |
| W6 | One retry clock with doubling gaps replaces the 15-second timer | console | S | Medium | Yes |
| W7 | A wait limit for callers and a request limit for the refresh, so a stuck request cannot hang every call or hold the lock. At the request limit the request is aborted and never writes storage | console | S | High | Yes |
| W8 | Lease with jitter where the Web Locks API is missing | console | S | Medium | Yes |
| W9 | Uploads send a fresh token | console | S | Medium | Yes |
| W10 | Skew guard: a lifetime that reads under 10 s is not trusted (no timer, no pre-send renewal, the 401 backstop only), which bounds renewals at one per 8 s when the browser clock runs ahead | console | S | Low | Yes |
| W11 | Session-ended dialog and card stop naming one cause, since the service answers every ending with the same 401 | console | S | Medium | Yes (copy only) |
| W12 | The sign-in reply carries `expiresIn` seconds and the refresh grace; the console stops comparing server time with its own clock and can size its request limit to the grace | service, OpenAPI, both SDKs, console | M | Medium | Later |
| W13 | Pre-send renewal in the TypeScript and Python SDK transports | sdk | M | Medium | Later |
| W14 | Two command-line processes sharing one saved profile can both renew; add a file lock around renewal | sdk | M | Low | Later (**unverified**: neither SDK's profile code shows a lock) |
| W15 | The embedded widget asks for a new session before its 15 minutes end | embed | S | Low | Later |
| W16 | A counter of renewals by outcome on the console's client events | console | S | Low | Later (not checked whether a client-event channel exists) |

## Decisions

Owner decisions are 1 to 3 in the pitch. The rest are decided here.

| # | Decision | Options | Recommendation |
|---|---|---|---|
| 1 | Who owns renewal | The console's provider; the request seam; each data hook | The provider only. The seam asks it |
| 2 | Where pre-send renewal sits | The one request function; each client file; a service worker | The one request function: every browser call to a service passes it, bar the upload header read, which moves onto it |
| 3 | How many outcomes | Two (today); three; a status code per cause | Three: fresh, over, unavailable. Two outcomes cause R5 to R8 |
| 4 | A lapsed token with no renewal | Send and let the 401 decide (today); hold the call until renewed; fail unsent | Fail unsent as unreachable. Holding every call open piles them up with the same result; sending produces the bounce |
| 5 | Retry clock | A fixed 15 s timer plus a hold; doubling gaps from 1 s; none | Doubling gaps, 1 s to 15 s, one clock. A lost reply is not recovered (decision 15) |
| 6 | After a 401 on a token judged fresh | Drop the backstop; keep renew once and resend once | Keep. It covers a slow browser clock and `permissions_changed`, and it is today's behaviour |
| 7 | Cross-tab without Web Locks | Do nothing; a lease with jitter; BroadcastChannel leader election | Lease with jitter. Election needs a liveness protocol, more code than the benefit |
| 8 | Refusal handling | Clear always, in every tab (today); clear only if storage still holds the refused token, else adopt | Decided 2026-12-18: clear always, in every tab, with no adoption. The service revokes the whole session on a refused token (`identity.py:359-373`), so another tab's newer token is already dead and adopting it only draws a second 401 |
| 9 | Refresh request limits | No limit; abort at once; a wait cap for callers and a longer request cap | Decided 2026-12-18: the two caps. At the request limit the request is aborted, and a reply that arrives after that is never written to storage |
| 10 | Page load with the service unreachable | Treat as expired (today); sign out; a new status; a flag on the session | A flag on the session (`renewal: unavailable`) and no new status. The session stays `signed_in`, the first read fails as unreachable, and `ServicesUnavailable` already handles that |
| 11 | Lead | A fixed 60 s; a fraction of the lifetime; a setting | The lesser of 60 s and a fifth of the lifetime, for lifetimes of 10 s and more; below that no pre-send renewal; no setting (owner decision 2) |
| 12 | Clock skew | Ignore; measure from a response header; add `expiresIn` to the reply; distrust a lifetime that reads implausibly short | Distrust a lifetime under 10 s (B14), so a browser clock ahead by most of a token's life cannot make renewals frequent: the shortest trusted lifetime renews at most once per 8 s, and a larger skew drops to the 401 backstop. A clock behind the server's lets a token look fresh after it lapsed, and the backstop renews and resends once. Add `expiresIn` later (W12), which removes the guess. A response `Date` header is not readable across origins without server configuration |
| 13 | Streams that outlive the token | Renew mid-stream; check at connect only | Connect only, until a test shows a service cutting a stream (**unverified**) |
| 14 | Ended-session copy | Name the cause; one cause-free sentence | Cause-free |
| 15 | A renewal whose reply is lost after the service rotated | Size the retry to land inside the grace; accept that the session may end | Decided 2026-12-18: accept. If the reply is lost, including inside the 16 s the request limit and first gap take, the session may end and the person signs in again. W12 (the grace in the sign-in reply) stays for later |

## The earlier attempt

Read from its diff of the request seam, the platform adapter, the source wiring and the upload path, and from its four
tests. Judged, not copied.

| Part | Verdict | Why |
|---|---|---|
| A `ready()` seam on the source, awaited at the top of the request function | Keep, rename | Right place and right owner: the request layer asks and never renews itself |
| It shares the one `refresh()` promise | Keep | One renewal for concurrent callers; the lock and storage re-read stay |
| `freshIdentityHeaders()` for uploads | Keep | Closes R10 |
| `ready()` returns nothing about the outcome | Change | After a failed renewal the lapsed token still goes out and bounces, so its hold stops repeated attempts but not the bounce. The design adds the third outcome |
| A 15-second hold after a non-refusal failure, next to the existing 15-second retry timer | Change | Two clocks for one fact, and a lapsed token during the hold still goes out. One retry clock replaces both |
| A 60-second lead and a 15-second hold hard-coded | Change | The lead follows the token lifetime so lifetimes of 10 seconds and more work (R11) |
| No time limit on the refresh request, now awaited by every call | Change | The earlier build adds a wait to every call without bounding it; W7 bounds it |
| No guard on writing a renewal reply | Change | W4, W7 |
| No fallback without Web Locks | Change | R13; W8 |
| Page load with the service down | Change | R7 and R8 stay; W3 |
| Four tests through the real provider and request layer, with timers stopped and a fake network | Keep the approach | The right seam. They cover a lapsed token, concurrent calls, a role-change 401 with no loop and an unreachable service. They omit a second tab, a refusal with newer tokens in storage, page load, uploads, short lifetimes and a hung request |
| A gotcha line and a changelog entry | Keep | Repo convention |

## Settings

R-PM-21: every choice that could differ between customers, teams or over time has a row. Nothing on this list is
changeable by a person in the product today, so no row has a grid cell that holds it now. Where a row could become a
setting, the cell it would take is `settings.manage` in the Security team, the cell the rest of sign-in policy takes
(`services/platform-service/src/ops_platform/signin_settings.py:1-4`). The rows that are fixed in the console are an
exception to settings-first, taken on purpose and put to the owner as decision 2: each follows from the token lifetime
and the grace, which are the settings, and a second knob would let an install set them against each other.

| Setting | Default | Who may change | Where the default is stated |
|---|---|---|---|
| Session length | 8 hours, a default on the sign-in service's `Auth` class (`auth.py:178`); the service builds it without a value (`services/platform-service/src/ops_platform/api/app.py:333-343`), and a search of `services` and `packages` finds no setting that feeds it. The console's Sign-in screen shows a Session length field (`apps/console/src/components/settings/sign-in-sections.tsx:36`), and the only code behind it is the mock stack (`apps/console/src/lib/api/mock/sign-in-policy/index.ts:22`; the mock's default is 10 hours) | Not changeable in the product today. If it becomes a setting: `settings.manage` in the Security team | No screen line on the real stack; unchanged here, and the ended-session copy no longer names it |
| Token lifetime | 15 minutes, 1 second to 1 hour (`OPS_PLATFORM_TOKEN_TTL_SECONDS`) | Not changeable in the product today: deploy configuration. If it becomes a setting: `settings.manage` in the Security team | `docs/services/platform-service/overview.md:69`; no screen line |
| Refresh grace | 30 seconds, 0 to 60 (`OPS_PLATFORM_REFRESH_GRACE_SECONDS`) | Not changeable in the product today: deploy configuration. If it becomes a setting: `settings.manage` in the Security team | `overview.md:70`; no screen line |
| Renewal lead | The lesser of 60 s and a fifth of the token lifetime, for lifetimes of 10 s and more | Not a setting: it follows the token lifetime row | This page; no screen line |
| Shortest lifetime pre-send renewal trusts | 10 s. A token whose lifetime reads shorter than this is sent as is, with no timer, and the 401 backstop renews it | Not a setting: a fixed part of the console | This page; no screen line |
| Wait limit for a call | 8 s | Not a setting: fixed in the console | This page; no screen line |
| Request limit for a refresh | 15 s. A request still open at the limit is aborted and its reply is never stored. A lost reply is not recovered (decision 15) | Not a setting: fixed in the console | This page; no screen line |
| Retry gaps | 1 s, doubling to 15 s | Not a setting: fixed in the console | This page; no screen line |
| Lease length (no Web Locks) | 15 s, the request limit | Not a setting: fixed in the console | This page; no screen line |

No new action is added, so no new grid cell and no change to `docs/architecture/roles-and-permissions.md`. A person
renews only their own session. Owner decision 2 asks whether the lead and the limits should become a Sign-in setting
under `settings.manage`; recommended no.

## Changes per layer

| Layer | Files | Change |
|---|---|---|
| Service | none | The rotation rule, grace and routes are unchanged |
| OpenAPI and SDKs | none now; W12 later touches `services/platform-service/openapi.json`, `sdk/typescript/src/transport.ts`, `sdk/python/src/ops_ai/_transport.py` | None in this change |
| Console, request layer | `apps/console/src/lib/api/request-identity.ts`, `apps/console/src/lib/api/index.ts:240`, `apps/console/src/lib/api/files-service-http.ts:25`, `apps/console/src/lib/api/unreachable.ts` | Ask the owner first; three outcomes; async header reader; the unreachable test accepts `RenewalUnavailableError` by name |
| Console, sign-in | `apps/console/src/lib/auth/providers/platform.ts`, `apps/console/src/lib/auth/provider.ts` (`Session`, `isExpired`) | Lead, retry clock, the guarded reply write, limits with abort, lease, `receivedAt`, the load-time check, the `renewal` flag |
| Console, shell | `apps/console/src/app/_shell/app-shell.tsx:227-282` | Copy of the two ended-session states only; the unreachable state is reused as is |
| Console tests | `apps/console/src/lib/auth/providers/platform.test.ts` (one changed, six added), `apps/console/src/lib/api/request-identity.test.ts` (new, three) | See "Acceptance tests" |
| Use case | The sign-in and sessions job (`docs/usecases/platform-service/sign-in-and-sessions.md`), UI layer | T10 |
| Docs | `docs/architecture/identity-and-tenancy.md` (a paragraph naming the console provider as the one renewal owner), `apps/console/CLAUDE.md` (the line that says the seam does "one renew") | Same change |

## Scope

| In | Out | Later |
|---|---|---|
| The console's request seam, renewal owner, session status flag, ended-session copy, direct uploads | Service rotation and grace rules, the roles grid, assistant (MCP) renewal, step-up and acting-for tokens, the embedded widget | W12 to W16 |

## Traceability

The problem statement's items, each with where it is served.

| Item | Served by |
|---|---|
| No request leaves with a lapsed token | B1, B3, B4; W1 |
| The person is never bounced mid-task | B5, B6, B7, B11; W2, W3 |
| One renewal shared by concurrent requests | B2, B9; W1, W8 |
| Renewal fails: refresh revoked, network down | B5 to B8, B10, B11; W2, W4, W7 |
| Two renewals racing must not invalidate each other or reuse a spent token | "Two renewals racing", B9, B10; W4, W8 |
| One owner of renewal | "Parts that already do this job"; decision 1 |
| Existing rule: tokens live 15 minutes, sessions 8 hours, revocation reaches services within 15 minutes | `docs/architecture/roles-and-permissions.md` (D49); unchanged |

## Domain model

The stored session already holds the token pair, its expiry and the principal (`platform.ts:20-29`). One field is
added to the same record, so no second store appears.

| Field | New | Meaning |
|---|---|---|
| `token`, `refreshToken`, `expiresAt`, `principal`, `issuedAt` | No | As today. `issuedAt` is when the session began and is kept across renewals (`platform.ts:174`) |
| `receivedAt` | Yes | The browser's clock when this token pair arrived. With `expiresAt` (the service's clock) it gives the token's lifetime, so the lead can follow it; the two clocks make the figure approximate (decision 12). A record saved before this ships lacks it. Decided 2026-12-18: such a record is treated as due, so the first call or the timer renews at once and the renewal stores the field (the load path at `platform.ts:237-246`) |
In memory only: the shared renewal promise, the retry clock (next attempt time and gap), and the fallback lease
(`ops-platform-refresh-lease` in shared storage: a tab id and a deadline, no secret).

```mermaid
stateDiagram-v2
  [*] --> Fresh: sign-in or renewal stored
  Fresh --> Due: time left drops to the lead
  Due --> Lapsed: expiry passes with no renewal
  Fresh --> Renewing: a 401 on a token judged fresh
  Due --> Renewing: a call or the timer asks
  Lapsed --> Renewing: a call or the timer asks
  Renewing --> Fresh: new tokens stored
  Renewing --> Held: no answer, 5xx, or aborted at the request limit (nothing stored)
  Held --> Renewing: gap over and a call or the timer asks
  Renewing --> Over: 401
  Over --> [*]: tokens cleared, every tab signed out
```

What a call does in each state:

| Token state | Renewal result | The call |
|---|---|---|
| Fresh (more than the lead left) | Not asked | Sent with the current token |
| Due | Fresh | Sent with the new token |
| Due | Unavailable | Sent with the current token; it is still accepted |
| Lapsed | Fresh | Sent with the new token |
| Lapsed | Unavailable | Not sent. Fails as unreachable. Session kept |
| Any | Over | Not sent when found before sending; fails as the 401 it would have drawn, so the shell shows the ended-session dialog as today |
| Lifetime under 10 s (B14) | Not asked | Sent as is, whether or not the browser's clock says it lapsed; a 401 uses the backstop |

## Behaviour

Each statement is testable. "Lead" is defined in B13.

| # | Rule |
|---|---|
| B1 | A request never leaves with a token whose expiry has passed, except a token whose lifetime is not trusted (B14): it waits for the renewal in flight or starts one |
| B2 | Any number of requests that need a renewal at once cause one refresh request, and all go out with its token |
| B3 | A request with more than the lead left does not wait and starts no renewal |
| B4 | A request in the lead window starts or joins a renewal; if none is available it goes out with the current token |
| B5 | A lapsed token with no renewal available fails the request as unreachable, sends nothing and keeps the session. The person is not sent to the sign-in page |
| B6 | While the retry clock holds, no refresh request is made and callers are told unavailable at once. After the gap, one caller's attempt is shared by the rest |
| B7 | A refused renewal ends the session once, in every tab: every waiting call receives the refusal, stored tokens are cleared whatever they hold, and no tab adopts another tab's tokens, because the service has revoked the whole session (`identity.py:359-373`) |
| B8 | A 401 on a token judged fresh renews once and sends once more, with no loop. If another call renewed meanwhile, the request sends with the newer token and does not renew. This covers a slow clock and a role change (`permissions_changed`) |
| B9 | Tabs of one browser make one refresh request per rotation. A tab that finds newer tokens in storage with more than its lead left adopts them and spends nothing |
| B10 | A caller waits at most the wait limit for a renewal and is then told unavailable. The refresh request is aborted at the request limit, a reply that arrives after that is never written to storage, and the same refresh token is tried again after the first gap. If the service rotated before the reply was lost, that retry may end the session (decision 15) |
| B11 | A page load with a lapsed token and no renewal available keeps the session and the saved query cache and shows the "can't reach" state with Try again. The once-per-load session check runs only with a token that passed B1, so it can never clear storage on a lapsed token's 401 |
| B12 | A direct upload sends a token that passed B1. A stream or reattach (`chat-http.ts:51,105`) is checked at connect only; whether a service cuts a stream when its token lapses mid-stream is **unverified** |
| B13 | The lead is the lesser of 60 seconds and one fifth of the token's lifetime, where the lifetime is `expiresAt` (the service's clock) minus `receivedAt` (the browser's). Fifteen minutes gives 60 s, 60 seconds gives 12 s, 10 seconds gives 2 s |
| B14 | A lifetime under 10 seconds is not trusted: it means either a service set to a lifetime that short (allowed, 1 s at the least, used by tests) or a browser clock ahead of the service's by most of a lifetime. For that token the console sets no timer and does no pre-send renewal; it sends the token as is and the 401 backstop (B8) renews it when the service refuses it. A trusted token is due at 80 percent of its lifetime or later, at least 8 s after it arrived, so a wrong clock cannot make renewals more frequent than once per 8 s per browser. A clock behind the service's lets a lapsed token look fresh, and the backstop covers that too |
| B15 | Sign-out and sign-in in one tab reach the others through storage events, as today |

### Two renewals racing

The service ends the session on a token that matches neither stored hash (see "The service's rule, exactly"). The risky
sequence in one browser, on the current rule:

| Step | What happens |
|---|---|
| 1 | Two tabs hold refresh token P, and both timers fire together |
| 2 | Tab A's request is first: the service stores R1 and keeps P as previous |
| 3 | Tab B's request arrives within the grace window: the service stores R2 and leaves P as previous. R1 now matches nothing |
| 4 | Each tab writes the reply it got into shared storage. The one written last wins. If that is R1, the next renewal presents R1 |
| 5 | On the current rule the service revokes the session. On the pending rule R1 is refused alone; the console still ends the session in every tab (B7) |

How the design closes each step:

| Step | Closed by |
|---|---|
| 1 | The cross-tab lock (exists) serialises the tabs. Without the Web Locks API the lease with jitter (W8) does: write the lease, wait 50 ms, read it back, proceed only if it is still this tab's, so the later tab sees the earlier tab's tokens at its re-read |
| 2 and 3 | Inside the lock or lease, the owner re-reads storage first and adopts newer tokens when more than the lead remains (exists at `platform.ts:166-171`; W5 fixes it for short lifetimes) |
| 4 | A reply is written only while storage still holds the refresh token the request carried; otherwise storage's tokens stay (W4). With the lock this cannot differ. The lease narrows the window and cannot close it, because browser storage has no atomic compare-and-set. Pages on plain http carry that residual risk, and the service's grace window is the last cover |
| 5 | Not closed by the console. Steps 1 to 4 keep a stale token from being presented; if one is, the session ends in every tab (B7) and the person signs in again |

A reply lost after the service rotated is a different case: the token the page still holds is now the previous one.
Decided 2026-12-18: the console does not try to recover it. Its next retry may land inside the grace and renew, or land
later and end the session, including when the reply is lost inside the 16 s that the request limit and first gap take.
An aborted request writes nothing (B10), so a late reply cannot overwrite newer tokens. A failure that never reached the
service leaves the token current, and any later retry is safe. W12 lets the console read the grace and is left for
later.

If the pending rule lands first, step 3 leaves R1 as the previous token, so R1 still renews within the window, and steps
4 and 5 are the same for the console. The console's behaviour does not depend on which rule runs.

A stolen copy of the refresh token racing the owner looks the same to the service as a double renewal by the owner, and
both end the session; the person signs in again. One renewer per browser keeps `auth.refresh_reuse` rows meaningful: each
false positive teaches an administrator to ignore the row that flags real theft.

```mermaid
sequenceDiagram
  participant C as Calls 1 to 3 (tab A)
  participant P as Renewal owner (tab A)
  participant L as Browser lock
  participant S as Sign-in service
  participant B as Tab B
  C->>P: need a token (expired 40 s ago)
  P->>L: take the renewal lock
  L-->>P: held
  P->>P: re-read storage, nothing newer
  P->>S: one refresh request
  S-->>P: new token pair
  P->>P: store, adopt, schedule the next renewal
  P-->>C: ready, all three calls send the same new token
  B->>L: its own renewal lock request now runs
  B->>B: re-reads storage, finds tab A's tokens, adopts them
  Note over B,S: tab B sends no refresh request
```

## API

No service or SDK interface changes in this change. The renewal request is the existing `POST /v1/auth/refresh`
(`services/platform-service/src/ops_platform/api/app.py:406-408`) with its existing reply.

Browser-side seams, in the console only:

| Seam | Today | After | Phase |
|---|---|---|---|
| `IdentitySource` (`request-identity.ts:9-13`) | `current()`, `renew()` returning an identity or null | `current()`; `ensure({ force })` answering `ready` (the identity), `unavailable` (the identity if any, and whether it had lapsed) or `over`. `force` is the 401 backstop path | phase 1 |
| `fetchWithIdentity` | Sends, then renews after a 401 | Calls `ensure()` first, applies the table in "Domain model", keeps the 401 backstop (B8) | phase 1 |
| Header reader for uploads | `identityHeaders()` (sync) | An async reader that calls `ensure()`; the sync export goes, since its only other user is `fetchWithIdentity` | phase 1 |
| Error for a call not sent | None | `RenewalUnavailableError`, with the existing unreachable copy; `isUnreachable` returns true for it by name | phase 1 |
| `Session` (`provider.ts`) | `expiresAt`, read by `isExpired` | Adds an optional `renewal: 'ok' \| 'unavailable'`; `isExpired` returns false for a lapsed token while `renewal` is `unavailable`. The mock adapter issues no renewal and omits the field | phase 1 |
| Sign-in reply | `token`, `refreshToken`, `expiresAt`, `principal` | Adds `expiresIn` and `refreshGraceSeconds` | later (W12) |

Server-side calls: the console makes none with the person's token. Its server code (`apps/console/src/proxy.ts`)
redirects and answers 404 for development-only routes and holds no token. Services never receive the refresh token: they
verify the access token and call one another with service tokens and per-call acting-for tokens. The only other holders
of a person's refresh token are the SDKs and the command line, which keep their own sessions (W13, W14). No server-side
renewal path is added.

## UI mapping

No new screen. Three existing states change, and none needs a new component, so there is no mock: a mock would draw the
same shipped notice and dialog.

| State | Component | Today | After |
|---|---|---|---|
| Services cannot be reached | `ServicesUnavailable` (`app-shell.tsx:116,180-200`), its Try again refetches the active queries, which asks the owner again | Shows for a failed teams read | Also shows after a page load with a lapsed token and no renewal, because the first read fails as unreachable (B11) |
| Session ended over the page | `SessionEndedDialog` (`app-shell.tsx:227-256`) | "signed out after the workspace's session limit", for every cause | Copy below |
| Session ended on a fresh load | `SessionExpired` (`app-shell.tsx:258-282`) | Same text | Copy below |

Copy, written to the wording guide (an error says what did not happen, then what to do; no codes; words from the
person's work). None of it is an access refusal, so no grid cell sits beside it.

| Place | Words | Why |
|---|---|---|
| Dialog and card title | Your session has ended | Unchanged |
| Dialog body | You were signed out of Ops AI. Sign in again to pick up where you left off; anything you were typing is kept. | The service answers every ending (time limit, an admin ending it, signing out in another window) with one 401, so the console cannot name the cause, and the old text named the time limit for all. The dialog keeps the page mounted, so the promise holds |
| Card body | You were signed out of Ops AI. Sign in again to pick up where you left off. | The card has no page behind it, so it makes no promise about typing |
| Button | Sign in again | Unchanged |
| Unreachable notice and button | Ops AI can’t reach its services right now. Try again in a moment. / Try again | Existing (`unreachable.ts:59`, `app-shell.tsx:198`) |

Rivals: the product's research store holds thirteen vendor dossiers, and none covers sign-in renewal, so none can be
cited for these states. From general knowledge of public documentation, not from the store and **unverified**: OIDC client libraries
renew when a configurable margin remains (a 60-second default in one common library); Auth0 offers a reuse interval so
a retried refresh token inside it is not read as theft, which matches the grace window here; Supabase's browser client
serialises renewal across tabs with the Web Locks API. A research pass would settle these.

## Security, audit and evidence

| Concern | Position |
|---|---|
| Who may renew | The holder of the refresh token, for their own session. The service checks the token and decides nothing by role, so no grid cell is involved and none is added |
| What is logged | The service already audits `auth.refresh_grace` and `auth.refresh_reuse` (`identity.py:339-373`). The console adds no audit event and logs no token, refresh token or lease contents |
| Evidence on a version | None; renewal is not an edit of anything versioned |
| Refresh token storage | Browser local storage, shared by tabs (`platform.ts:47-57`), unchanged. A script that runs in the page can read it; renewal changes none of that |
| A lapsed token is no longer sent | Fewer 401s in service logs and in the browser console, and none from a renewable session |
| Stolen refresh token | Rotation with reuse detection stays the control. The console's duty is to make no reuse of its own |
| Failure the design must not create | A renewal aborted at its limit that writes storage when its reply arrives late (B10) |

## Non-functional

| Property | Statement |
|---|---|
| Renewal rate | One refresh per browser per token lifetime less the lead (about every 14 minutes at 15), however many calls and tabs; unchanged from the timer, and a lapse no longer multiplies it |
| Added latency | A call in the lead window or after a lapse waits for one refresh round trip, at most 8 s (the wait limit). Other calls wait for nothing. The refresh latency itself is not measured here |
| Outage tolerance | While the sign-in service is down, calls to other services keep working until the token lapses, at most 15 minutes plus the lead, then fail as unreachable until it returns |
| Tabs | Hidden tabs depend on no timer to stay signed in, since the next call renews |
| Short lifetimes | Pre-send renewal works for lifetimes from 10 s to 1 h. Under 10 s the console behaves as it does today (no timer, the 401 backstop renews); the sign-in use case runs a 2 s lifetime on the API only (`test-uc-021-api.py:17`) and the browser test T10 uses 20 s |
| Retention | None added |

## Acceptance tests

Budget: a medium change, at most 10 new tests. This plan has 10 (nine console, one use case) and changes one existing
test. Console tests run the real provider and the real request function with a fake network, a fake clock and a fake
storage, the way the earlier attempt's did; nothing of our own is mocked. T1 to T8 and T10 are written red on the current
code first and shown failing for the reason in the last column. T5, T9 and the skew half of T3 pass today and guard
the change; each is proven by removing the part it names.

| # | Failure mode | Test | Fails today because |
|---|---|---|---|
| T1 | A lapsed token goes out, then bounces (R2 to R4) | Ten calls start 40 s after expiry: one refresh request, ten sends, every one carrying the new token and none the lapsed one | The first send carries the lapsed token |
| T2 | The sign-in service cannot be reached and the token has lapsed (R5, R6) | A call fails as unreachable, nothing is sent to the service, the session is kept, a second call inside the gap makes no refresh request, and after the gap one attempt succeeds and calls go out | `renew()` returns the stale identity and the lapsed token is sent twice |
| T3 | A short lifetime renews on every call or never adopts (R11), and a fast browser clock renews in a storm | A 20 s lifetime: no renewal at 15 s left, renewal at 3 s left (the lead is 4 s), and a second tab adopts the first tab's tokens and spends nothing. A token whose lifetime reads 3 s (the browser clock set 17 s ahead): no timer and no refresh request before the real expiry (calls go out with the token as is), then one renewal and one resend when the service answers 401 | The fixed 60 s lead renews at once and the adopt check never passes. The skew half passes today, and is proven by removing the 10 s floor |
| T4 | Two tabs without Web Locks spend one refresh token twice (R13) | Two providers, no locks, timers fired together: one refresh request, both end on the same tokens | Both send the request, and the fake service, which applies the current rule, ends the session |
| T5 | A refusal leaves a tab signed in on a revoked session (B7) | Storage holds tokens a second tab wrote after this refresh began, and the refresh is refused: storage is cleared, both tabs are signed out, and neither sends a further refresh request | Passes today; kept to guard the change, and proven by adding adoption of the newer tokens |
| T6 | Page load with the service down shows "ended" or wipes the session (R7, R8), or a session saved before this ships keeps a lapsed token | A lapsed token and the refresh failing: `getSession` returns a session that stays `signed_in` with `renewal` unavailable, the saved query cache is kept, and when the service answers the once-per-load check with 401 storage is not cleared. A stored session with no `receivedAt` and time left renews before its first call is sent | It maps to `expired`, wipes the cache, and clears storage on the check's 401; no renewal happens before the first call |
| T7 | An upload goes out with a lapsed token (R10) | Direct-upload headers carry the new token after a lapse | The sync reader returns the lapsed token |
| T8 | A refresh that never answers hangs every call (R12) | Callers get unavailable at the wait limit; the request is aborted at the request limit; a reply delivered after the abort leaves storage as it was; the next attempt presents the same refresh token once | No limit exists, and a late reply is written |
| T9 | The 401 backstop loops or double-renews | A token judged fresh answered 401 `permissions_changed`: renew once, send once, no loop. A call that went out before another renewed resends without renewing | Passes today; kept to guard the change, and proven by removing the backstop |
| T10 | The whole path, in a browser | One use case, UI layer, on the sign-in and sessions job, with the token lifetime set to 20 s through the harness (`docs/usecases/lib/usecase_harness.py:743-757`). Step 1: sign in, move the page clock past expiry, click an action; no 401 appears in the network log, the action succeeds once and the person stays on the page. Step 2: stop the sign-in service, move the clock past expiry, click; the "can't reach" notice shows and the page stays, and after the service returns Try again works with no sign-in. Step 3: a second page on the same session, both past expiry, send one refresh request between them. Run as an admin and as a member, at 1440 and 390 wide | Step 1 shows a 401 and a resend; step 2 sends the person to the sign-in page or shows the ended card. Step 3 passes today and guards the lock and the adopt path |

Existing tests: `platform.test.ts:59` asserts that `renew()` stays truthy after a network failure; with three outcomes
it asserts `unavailable` with the session kept. `platform.test.ts:75` (a second tab adopts) stays as it is.

Proof each test can fail: with the change in place, undo the named part (the pre-send ask for T1, T2 and T7; the retry
clock for T2; the lead derivation and the 10 s floor for T3; the lease for T4; the unconditional clear for T5; the flag, the check's guard
and the missing-`receivedAt` rule for T6; the two limits and the no-write-after-abort guard for T8; the backstop for T9) and watch the test fail for the reason in the last column, then
restore. Service tests stay as they are: the rotation rule is unchanged and the sign-in use case (uc-021) keeps proving it.

End-to-end checks that prove phase 1 works:

| # | Check | Layer |
|---|---|---|
| A1 | T10 passes in all three steps, as an admin and as a member, at both widths | UI use case |
| A2 | uc-021 still passes unchanged | API use case |
| A3 | Each of T1 to T9 fails when its part is undone | Console tests |

## Compatibility and blast radius

| Change | Who is affected | Handling |
|---|---|---|
| `IdentitySource` interface | `apps/console/src/lib/api/index.ts:240` is the only caller of `setIdentitySource`; `fetchWithIdentity` is the only user of `renew` | Changed together in one change |
| `identityHeaders` export | `files-service-http.ts:25` only | Replaced in the same change |
| `Session` gains `renewal` | `useSession`, `isExpired` and the mock adapter (`apps/console/src/lib/api/mock/auth/index.ts`) | Optional field; missing means `ok` |
| Stored session gains `receivedAt` | Sessions saved by an older console in local storage | Missing means due: the page renews on its first call or timer, and that renewal stores the field |
| `isUnreachable` accepts one more error | Every read retry and the services notice | Intended: the unreachable state is one thing |

## Open questions

| # | Question | Needed by |
|---|---|---|
| Q1 | Does any service cut a stream when its token lapses mid-stream? **Unverified** | Before B12 is relied on |
| Q2 | Should the sign-in reply carry the refresh grace (W12), so the console sizes its request limit to it and stops retrying a spent token when an install sets the grace low or to 0? | Before W12 |
| Q3 | Should `Session.expiresAt` on the platform adapter be renamed, since it holds the token's expiry and the shell reads it as the session's? | After this change |
| Q4 | Does the console have a client-event channel for W16? Not checked | Before W16 |
| Q5 | Do two command-line processes sharing one saved profile both renew? **Unverified** | Before W14 |
| Q6 | Do installs serve the console over plain http, where the Web Locks API is missing? | Sizing of W8 |
| Q7 | The Sign-in screen shows a Session length field, and the console's client for it calls `GET /settings/sign-in` and `PATCH /settings/sign-in/{section}` (`apps/console/src/lib/api/sign-in-http.ts:9-10`). A search of the platform service's routes (`services/platform-service/src/ops_platform/api/app.py`) finds only the `/v1/settings/sign-in/...` provider, secret, domain and break-glass routes, and a search of `services` and `packages` finds no setting that feeds the 8-hour session length. Is the field unbacked on the real stack, and should the service read it? This design neither needs nor changes it | Separate change |
