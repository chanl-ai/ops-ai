# Sign in, session, refresh, sign out

Status: current. Id: `uc-021`. Service: `platform-service`. Layers: api, ui.

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL :5477 | `make db-up` |
| Free use-case ports | the runner picks free ports and its own database; or set the OPS_USECASE_* ports and OPS_USECASE_DB |

The script starts platform-service in dev on the run's database: its own migration chain, the dev seed (tenant
`local` (the tenant dev auth and every service seed use), team `team_ops` with Priya Shah admin, James Richardson builder, Maya Okafor approver, all on the demo
password `northfield-demo`), the public app and the internal one. No model is called. Platform tokens live two seconds in this run, so one expires inside it.

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | James signs in | A token and a refresh token |
| 2 | Read the session with the token | James, builder on `team_ops` |
| 3 | Read it again after the token's TTL | 401 |
| 4 | Refresh | A fresh token that resolves |
| 5 | Refresh once more, then refresh with the first refresh token, now two rotations back (the one just spent would still renew for the refresh grace window) | 200, then 401 |
| 6 | Read the session with the newest token, then refresh with the newest refresh token | 200, then 200: a token that is not the session's current or previous one fails alone and leaves the session as it was |
| 7 | Wait out the refresh grace window (one second in this run), refresh with the previous refresh token, then with the newest | 401, then 401: the previous token spent past the window is theft and ended the session |
| 8 | Sign in again, sign out, read the session | 204, then 401 |
| 9 | Refresh with the signed-out session's refresh token | 401 |
| 10 | (console) A Platform admin invites James to Platform; he accepts and signs in afresh | The switcher reads Operations, his own team, and every call to agents-service names team_ops |
| 11 | (console) James is signed in while that invite is accepted; he opens a page, then another before the first has its renewed session | Both `POST /v1/auth/refresh` answer 200; the second page reads its agents without a new sign-in, and his session now holds Platform |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `platform-service/scripts/test-uc-021-api.py` | passing |
| ui | `platform-service/scripts/test-uc-021-ui.mjs` | passing |

## Non-vacuous check

`the reuse ended the session for its current refresh token too`: with the revocation on reuse removed, the newest
refresh token still renews (200) and the check fails. `the refusal left the session alive for its current token`: with
a revocation on any secret that matches nothing, the newest token no longer resolves and the check fails.
`invited into a team while signed in`: run with `OPS_PLATFORM_REFRESH_GRACE_SECONDS=0`, the second renewal is
refused (401), James's session is gone and the calls of the second page, Agents, answer 401.
