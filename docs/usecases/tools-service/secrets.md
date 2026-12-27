# A tool's credential is a secret that never comes back

Status: current. Id: `uc-013`. Service: `tools-service`. Layers: api, ui.

## Preconditions

As uc-012: PostgreSQL :5477 and a private network address for the fake bank. The fake's `latest_statement`
answers 401 without an `X-Api-Key`, returns a fingerprint of the key it received, and repeats the request's headers
in its answer, as a careless API might.

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Publish a module with `latest_statement`, whose header is `{{STATEMENTS_KEY}}`; call it | refused with `SECRET_MISSING`; nothing is sent |
| 2 | Create the secret; list secrets | 201; the value is in neither answer |
| 3 | Call again | the bank received the key; its echo of the header comes back as `[secret]` |
| 4 | Rotate the secret; call again | the bank received the new key |
| 5 | Read `/v1/executions` for the tool | neither value appears |
| 6 | Delete the secret | 204 |
| 7 | In the console, the team's admin opens Settings > Secrets and adds a secret | 201; it is listed at v1 with the header name that uses it; no answer and no page holds the value |
| 8 | They add the same name again, then rotate the secret | 409 with a notice to rotate instead; rotating makes v2 and neither value comes back |
| 9 | They delete it | 204; it leaves the list |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `tools-service/scripts/test-uc-013-api.py` | passing |
| ui | `tools-service/scripts/test-uc-013-ui.mjs` | passing |

## Non-vacuous check

`the bank echoing the header back does not return the value`: with scrubbing removed, the echoed header carries
the key and the check fails.
