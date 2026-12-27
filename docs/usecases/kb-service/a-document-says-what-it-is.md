# A document says what it is and what it claims

Status: passing. Id: `uc-994`. Service: `kb-service`. Layers: api, cli.

Short title: A document says what it is and what it claims

## Story

As a knowledge owner opening a document I did not write, I want a card that says what it is, who wrote it, when, and
the claims it makes, each tied to words the document holds, so that I can tell what it is before I read it and check any
claim against its text.

## People

| Person | Role | Does what |
|---|---|---|
| Maya | builder | Adds a refund policy to a push source and approves the source's AI steps |
| Priya | member | Reads the card of the policy with the command line |

## In this example

Maya adds a two-sentence refund policy to a source whose AI steps are chosen but not yet approved. A fake model writes
the card as a model would, with one claim the policy states and one whose quote appears nowhere in it. No provider is
called.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A document of a source whose AI steps are not approved says it has no card and why | api | 1 | 1 |
| S2 | Once the owner approves, the card names the document's type, author and date and summarises it | api | 2 | 2 |
| S3 | A claim the document does not state is never shown | api | 3 | 3 |
| S4 | A document that does not exist has no card | api | 4 | 4 |
| S5 | `opsai kb card` prints the card with each claim | cli | 5 | 5 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL and OPA | `make db-up` |
| kb-service, files-service, documents-service, platform-service, models-service with the fake OpenAI | the harness's `kb()`, `platform()`, `models()`, `fake_openai()` |

Run: `make usecase-test UC=uc-994 LAYER=api`.

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Push `refunds.md` to a source whose steps are not approved and `GET /v1/items/{id}/card` | `status` none, a reason saying the steps are not approved, no claims |
| 2 | Approve the source's AI steps and read the card once the rebuild ends | `status` done; type Refund policy, author Finance team, date 2026-11-02, a summary |
| 3 | Look at the card's claims | Only "Refunds over 500 dollars need the finance lead."; the claim quoting words the policy never holds is gone |
| 4 | `GET /v1/items/itm_unknown/card` | 404 |
| 5 | `opsai kb card <item>` | A line `Refund policy, Finance team, 2026-11-02`, the summary and the kept claim |

The console script also checks, written and not run: a scanned file read after its sync has its card calls on a run
sheet in Sync history.

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `kb-service/scripts/test-uc-994-api.py` | passing |
| cli | `kb-service/scripts/test-uc-994-cli.py` | passing |

## Non-vacuous check

Step 3 fails with both claims shown when the check that a claim's quote is in the document is removed; step 2 fails with
status none when kb-service is started without `OPS_MODELS_URL`, seen red by leaving `env` out of the api script's
`kb()` call.
