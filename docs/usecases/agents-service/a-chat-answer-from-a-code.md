# A chat answer from a code tool draws and reloads

Status: draft. Id: `uc-961`. Service: `agents-service`. Layers: api.

Short title: A chat answer from a code tool draws and reloads

## Story

As a team member, I want to ask an agent a question its code tool answers so that I see the result and can come back
to the conversation later.

## People

| Person | Role | Does what |
|---|---|---|
| James Richardson | builder | Publishes a Python function that totals an invoice, gives it to an agent and asks the agent |
| Nadia Petrov | Security reviewer | Approves the function's module |

## In this example

In this example James asks an invoice agent for the total of invoice INV-2, and the agent calls his code tool. It
assumes the runner service is up, and that the tools service answers a code tool's call with its run trace beside its
output.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | James asks a question a code tool answers and the reply streams to its end | api | 1, 2 | 2 |
| S2 | James reopens the conversation and sees the call and its result | api | 3 | 3 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL and OPA | `make db-up` |
| The runner's Python build | fetched by the harness (`ops_runner.fetch`) |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | James publishes a code module with `uc952_invoice_total` (Nadia approves it) and saves an agent's spec with that tool, then publishes the agent | 200 on the spec save; the publish request is approved |
| 2 | James asks "What is the total of invoice INV-2?" in a chat with the agent | The reply calls `uc952_invoice_total` and the stream ends with `done`, not a dropped connection |
| 3 | James reopens the conversation | 200; the reply holds the call with status `success`, its output drawn as one widget part, and no record card made from the run trace |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `agents-service/scripts/test-uc-961-api.py` | passing |

## Non-vacuous check

With the gateway's and the thread builder's view checks removed, step 2 fails with "connection dropped: peer closed
connection without sending complete message body" and step 3 with HTTP 500: the run trace (`view: {"run": ...}`) was
validated as a record card.
