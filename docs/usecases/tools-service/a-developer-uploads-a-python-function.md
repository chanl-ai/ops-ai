# A developer uploads a Python function as a code tool from the SDK

Status: current. Id: `uc-960`. Service: `tools-service`. Layers: sdk, ui.

Short title: Upload a Python function as a code tool

## Story

As a lender's analyst, I want to upload a ten-line Python function that scores a loan file as a tool, so that an agent
or a workflow can call it without anyone running a server.

## People

| Person | Role | Does what |
|---|---|---|
| James Richardson | builder | Writes the function, uploads it and runs it |
| Nadia Petrov | Security approver | Approves the new tool's first version |

## In this example

In this example a builder marks a function with `@tool`, uploads it with `ops.tools.publish`, and runs it once Security
approves it. It assumes the team reviews a new tool's first version, and that the function uses the standard library
only, which is all the sandbox has.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | The builder uploads a function with named parameters and an agent's call to it answers from the sandbox | sdk | 1-3 | 3 |
| S4 | A Real run of a code tool through the tool-module test route runs it in the sandbox | sdk | 7 | 7 |
| S5 | The tool page's Real run shows the sandbox's answer and Mock does not | ui | 8-9 | 8 |
| S2 | A second upload of the same function changes the same tool | sdk | 4 | 4 |
| S3 | What the sandbox could not run is refused with the reason, and nothing is saved | sdk | 5-6 | 5 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL and OPA | `make db-up` |
| The runner's Python build | `make runner-wasm` (the run fetches it if missing) |
| The run | `make usecase-test UC=uc-960 LAYER=sdk` |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | `ops.tools.publish(score)` for `score(amount: float, months: int, grace: bool = False)`, which imports `math` | A code module is made; its version is `in_review` (or `published` when the team does not review) |
| 2 | Security approves the review with `ops.tools.decide_review` | The module is `published` |
| 3 | The tool is called as an agent's turn calls it (`POST /v1/calls`) with `{"amount": 12000, "months": 24}` | The output is `{"payment": 500, "affordable": false}`: the sandbox spread the input into the named parameters |
| 4 | Change the function and publish it again under the same name | The same module id, a new version, one module of that name |
| 5 | Publish a function that imports `requests` | 422 `import_not_available` with `module` `requests` |
| 6 | Publish with `secrets=["BANK_KEY"]` | `ToolRefused` before any request; no module is made |
| 7 | The tool page's Real run, `ops.tools.run_module(..., real=True)`, with the same input | The same output from the sandbox, not the mock; `mocked` is false |
| 8 | On the operation's tool page, type amount 12000 and months 24, choose Real and press Run | One run call answered by the sandbox: payment 500, not affordable, shown in the response |
| 9 | Choose Mock and press Run | The mock response, without the function's answer |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| sdk | `tools-service/scripts/test-uc-960-sdk.py` | Passing 2026-12-27, steps 1 to 7 |
| ui | `tools-service/scripts/test-uc-960-ui.mjs` | Passing 2026-12-27, steps 8 and 9 at 1440, then no sideways scroll at 390 |

## Non-vacuous check

Step 5 fails when the tools service skips the runner's imports check (the module is saved and the script records
`uploaded`); step 3 fails when the upload names the function itself as the entry point instead of the adapter. Steps 7
and 8 fail when a Real run is answered from the mock response.
