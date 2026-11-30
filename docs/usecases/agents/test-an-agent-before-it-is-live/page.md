# Test an agent before it is live

Status: draft. In this example we will ask a question of an agent that is not live yet, in the test panel of its page, and read what it did to answer. It assumes a builder and a viewer in the same team and an agent with knowledge and a write tool.

| Use case | |
|---|---|
| Id | `uc-247` |
| Area | Agents |
| Runs | api and ui; the SDK and CLI have gaps below |
| Run it | `make usecase-test UC=uc-247` |

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A builder asks in the agent's test panel and the thread the server starts is marked test | api, ui | 1 | 1 |
| S2 | A viewer reads the agent but is refused a test | api, ui | 2 | 2 |
| S3 | The reply streams to its end and shows in the panel | api, ui | 3 | 3 |
| S4 | The conversations list shows the builder's chat and leaves the test out | api, ui | 4 | 4 |
| S5 | The agent's tasks in the last day count the chat and not the test | api | 5 | 5 |
| S6 | Why names the knowledge cited, the tools called and where a write would pause | ui | 6 | 6 |
| S7 | On a phone-width window Test brings the panel into view, the test still there | ui | 7 | 7 |

## Who is in it

| Person | Role | Signs in as |
|---|---|---|
| James Richardson, who builds the agent | Builder | the `builder` profile |
| Ravi Menon, who may read it | Viewer | the `viewer` profile |

## Before you start

The api layer signs in as the two profiles on the stack `make up` started and makes its own agent, which the run
deletes. The ui layer starts its own stack on the scripted model, with platform sign-in, and signs in on the login page.
Neither calls a real model.

## Steps

### 1. Start a test

The builder asks in the agent's page. The page starts a chat thread with `test: true`, and the server stores the mark
only for someone who may edit the agent.

### 2. A viewer asks for the same

A viewer is refused with 403, and nothing is stored for them. The page shows them "You can read this agent but not run tests on it." in place of the message box.

### 3. Read the reply

The reply streams through the same chat a person gets and ends done. The panel shows the question and the reply.

### 4. List the conversations

The builder also chats with the agent. Conversations lists the chat; `test=true` lists the test, marked.

### 5. Count the tasks

The agent's tasks in the last day go up by one: the chat, not the test.

### 6. Read why

Under a reply, Show steps opens what the agent did. A write that pauses says it stopped for a review and whom it waits on. A grounded answer names the passages and their knowledge base. A plain reply says it called no tools, names the tools the agent holds and which would pause.

### 7. Narrow the window

At 400 px the columns stack. Test in the header brings the panel into view with its message box ready, and the earlier test is still there.

## Gaps

| Product fix | Step | Tab | What is missing | Where |
|---|---|---|---|---|
| card: to file | 1, 2, 4 | Python, TypeScript, CLI | The SDK and the command line can run a test turn on a draft (`agents.test`) but cannot start a thread marked test, list tests, or ask as a viewer and read the refusal | `sdk/python/src/ops_ai/_agents.py:272` |
| card: to file | 6 | Python, TypeScript, CLI | The steps behind a reply (knowledge cited, tools called, where it would pause) are not returned by `agents.test` | `sdk/python/src/ops_ai/_agents.py:272` |

## What proves it

Step 4: the conversations list holds the builder's chat and not the test. Without the `test` mark the server stores,
the test thread appears in the list and the step fails, and step 2 alone could not tell. Step 2 pairs with step 1: the
same request is accepted for a builder and refused for a viewer. In the console, step 6 fails when a reply gives the
page no steps to open. The exact words of each reply and the draft-versus-published rule are service tests:
`services/agents-service/tests/api/test_test_threads.py`.

## In the console

| # | Step | Expected |
|---|---|---|
| 1 | Agents, Branch Concierge | The test panel sits beside the settings; nothing offers Run as |
| 2 | Type a question in the panel and press Send | The question and its reply show in the panel |
| 3 | Chat, Conversations | The chat shows; the test does not |
| 4 | Ravi opens the same agent | The panel says he can read but not test, and has no message box |
| 5 | Wire Fraud Sentinel, ask to place a 24-hour hold on wire W-88213, Show steps | place_wire_hold stopped for a review, and whom it waits on |
| 6 | New test, ask what the daily wire limit is, Show steps | Passages cited, with their knowledge base |
| 7 | New test, say Hello, Show steps | Called no tools, lists the tools it holds, did not pause this time |
| 8 | Narrow the window to 400 px and press Test | The panel comes into view with its message box ready, and the test is still there |
