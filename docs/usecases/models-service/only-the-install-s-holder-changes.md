# Only the install's holder changes the shared default model

Status: draft. Id: `uc-953`. Service: `models-service`. Layers: api.

Short title: Only the install's holder changes the shared default model

## Story

As the person who runs an install, I want only the Owner of the install's own account to change the shared default
model, public sign-up to switch it off for every account, and no account to take the reserved install scope, so that
one account's Owner or a hosted sign-up can never reach the install's model or key.

## People

| Person | Role | Does what |
|---|---|---|
| Wanjiru Kamau | Owner of the install's own account (`local`) | Changes the shared default; the only person who may |
| Birch Owner | Owner of the account `birch` | Is refused the same change |
| Birch Admin | Account admin of `birch` | Calls `default`, which the shared default answers until sign-up is on |

## In this example

In this example the install is in multi mode with the fake OpenAI as its model. models-service is started with public
sign-up off, then on, then off again on one database. `birch` is written by platform-service's seed command, whose
Owner has no stored role grid, as a provisioned account's does.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | With public sign-up on, nothing reaches the shared default; off again, it answers with no key typed | api | 1 | 1 |
| S2 | Only the install account's Owner changes the shared default, with an audit entry; another Owner and a service token are refused | api | 2 | 2 |
| S3 | No account can take an id that starts with an underscore | api | 3 | 3 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL and OPA | `make db-up` |
| The fake provider | `services/models-service/scripts/fake_openai`, started by the script |
| A mail provider for public sign-up | `OPS_MAIL_PROVIDER=fake`, set by the script |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | `birch` calls `default`; models-service restarts with `OPS_PUBLIC_SIGNUP=true`; `birch` calls, lists aliases and reads the shared default; it restarts with sign-up off; `birch` calls | 200; then 404 `alias_not_found`, no shared alias listed, 404 `shared_default_off`; then 200 with no key typed |
| 2 | The install account's Owner, `birch`'s Owner and a service token each add a version of the shared `default` with `?scope=install` | The Owner of the install account gets 201 and one new audit entry appears in that account's log; `birch`'s Owner gets 403; the token gets 403 `scope_required` |
| 3 | The seed command is asked to write an account whose id is `_install` | It refuses, saying the id is reserved |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `models-service/scripts/test-uc-953-api.py` | written, not yet passing |

## Non-vacuous check

Step 1 fails when the lookup skips the public sign-up setting. Step 2 fails when the catalogue's Owner still carries
the install cell. Step 3 fails when the reserved-id refusal is removed from the seed command.
