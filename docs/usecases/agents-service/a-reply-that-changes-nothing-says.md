# a reply that changes nothing says so

Status: current. Id: `uc-1340`. Service: `agents-service`. Layers: ui.

Short title: a reply that changes nothing says so

## Story

As a member, I want to know when a request about a part of my document changed nothing so that I do not look for a
change that was never made.

## People

| Person | Role | Does what |
|---|---|---|
| James | builder | writes a document and asks about one line of it |

## In this example

James writes one line in a new document, chooses it and asks for a change. The scripted model answers in words, so the
document is at the same revision after the reply as when he sent the message, which is what the line goes by. A reply
that changes nothing is asked for once more, and the scripted model gives the same answer again.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A member asks about a chosen line and reads under the reply that the document did not change | ui | 1, 2 | 1 |
| S2 | The member opens the chat again and the line under the reply is still there | ui | 3 | 3 |
| S3 | A reply to a message about no chosen part has no line | ui | 4 | 4 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL and OPA | `make db-up` |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Choose a line of a new document and ask for a change | Under the reply: "No change made to the document" |
| 2 | Read the reply and the document | The line is outside the reply's text and the document keeps its line |
| 3 | Reload the chat | The line shows under the same reply |
| 4 | Send a message without choosing a part | Its reply has no line |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| ui | `agents-service/scripts/test-uc-1340-ui.mjs` | passes, 5 checks |

## Non-vacuous check

Check 1 fails when the console drops `documentUnchanged`. Seen failing with the mark switched off: no line appeared.
