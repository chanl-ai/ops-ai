# An agent reads a long paper to its last page

Status: current. Id: `uc-1331`. Service: `agents-service`. Layers: sdk.

Short title: An agent reads a long paper to its last page

## Story

As a builder, I want the team's assistant to read a long paper to its end so that an answer does not miss what is on
the last pages.

## People

| Person | Role | Does what |
|---|---|---|
| James | builder | attaches the paper to a chat and has the assistant read it |

## In this example

In this example we will attach minutes of 60,000 characters whose last line sets a date, and have the assistant read
on until it finds that line. It assumes that the assistant holds `read_file`, as every team's own one does. The
scripted model calls the tool that the message names, so the script takes each next start from the answer before it.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | James is told that only part of his paper was read | sdk | 1 | 1 |
| S2 | The assistant sees which files the chat holds and how long they are | sdk | 1-2 | 2 |
| S3 | The assistant reads on to the last page and finds the fact there | sdk | 1-3 | 3 |
| S4 | A start past the end is answered in words | sdk | 1-4 | 4 |
| S5 | Another team's file stays unknown and unread | sdk | 1-5 | 5 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL and OPA | `make db-up` |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | James uploads the paper, starts a chat with the team's assistant and attaches it | The reply says that only part of `minutes.txt` was read |
| 2 | The assistant calls `list_chat_files` | One file: its id, name, kind (`text/plain`) and 60,000 characters |
| 3 | The assistant calls `read_file` with `start` 0, then again from each answer's `end` until `left` is 0 | Three answers that together are the whole paper (a line break reads as a space); the fact is in the third and not in the first |
| 4 | It calls `read_file` with `start` 70,000 | No text; the answer says that a start is a number from 0 to 59999 in this file |
| 5 | James attaches another team's file by its id, then the assistant lists the files and reads that id | The message is refused as not found, the list is as before, and the read gives an error and no text |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| sdk | `agents-service/scripts/test-uc-1331-sdk.py` | passing |

## Not covered here

The rights of a person without knowledge access and of an API key are in
`services/agents-service/tests/api/test_long_files.py`, and the time limit of a reply too.
