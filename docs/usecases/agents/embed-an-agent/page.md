# Embed an agent on a page

Status: current.

In this example we will embed a published wire-desk agent on two pages of a bank's intranet, see each embed with its
sites, keys and usage on the agent's Channels tab, and retire one for good. It assumes a published agent, a builder who
may change it and a viewer who may not.

| Use case | |
|---|---|
| Id | `uc-130` |
| Area | Agents |
| Runs | api and ui; the SDK and the command line have no embeds yet (see Gaps) |
| Run it | `make usecase-test UC=uc-130` |

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A builder embeds an agent on two pages and reads them back with their sites, keys and usage | api | 1-2 | 1 |
| S2 | A builder retires an embed for good: it cannot be resumed and leaves the list | api | 3-5 | 5 |
| S3 | A viewer is offered no way to embed, pause or retire | api | 2 | 2 |
| S4 | In the console a viewer sees no Embed on a page, and a builder embeds twice, mints a key and sees usage | ui | 6-8 | 8 |
| S5 | In the console a retired embed shows Retired with no actions | ui | 9 | 9 |

## Who is in it

| Person | Role | Signs in as |
|---|---|---|
| The intranet team's builder, who embeds the agent | Builder | the `builder` profile |
| A colleague who may read the agent and not change it | Viewer | the `viewer` profile |

The run uses the sample team's agents service on its scripted model. No model is called by the api layer.

## Before you start

The api layer needs no code of your own; `make usecase-test UC=uc-130 LAYER=api` signs in as the two profiles above.
Embeds have no tab in the Python, TypeScript or command-line tabs yet.

## Steps

### 1. Embed the agent twice

A builder posts to `/v1/channels` with `type: chat`, the agent and the intranet origin, once for "Intranet help" and
once for "Branch kiosk". The list `GET /v1/channels?type=chat&agentId=<agent>` then shows both with their origin, no
active key and no conversation in the last 7 days.

### 2. A viewer may not embed, pause or retire

The viewer's `POST /v1/channels`, `POST /v1/channels/{id}/retire` and `PATCH /v1/channels/{id}` each answer 403, and
the embed is still in the builder's list.

### 3. Retire the first embed

`POST /v1/channels/{id}/retire` answers 200 with `retiredAt`.

### 4. A retired embed cannot be resumed

`PATCH /v1/channels/{id}` with `paused: false` answers 409 `widget_retired`.

### 5. The list leaves it out

The list without `includeRetired` holds only the second embed. With `includeRetired=true` it holds both, and the
first carries `embed.retiredAt`.

## Gaps

- The Python and TypeScript SDKs and the `opsai` command have no embeds noun, so no tab can make or retire one. card: to file
- A page minting a session with an embed's key, and a visitor starting a conversation, need the widget's own sign-in
  and `Origin`; the api layer does not send them. Their 409 after a retire is pinned by `test_a_retired_embed_answers_no_page_and_cannot_be_changed`
  in `services/agents-service/tests/api/test_widget_channels.py`, the usage count by `test_usage_counts_only_the_embeds_own_conversations_and_keys` and the origin rules by `test_a_session_needs_an_allowed_origin_and_stays_on_it`
  in `services/agents-service/tests/api/test_widget_embed.py`. The ui layer reaches the same calls through Preview.

## What proves it

Step 5 fails when a retired embed stays in the list; step 4 fails when a retired embed can be resumed; step 2 fails when
a viewer's 403 is a 200. Step 8 fails when the embed's usage line does not count a conversation that Preview started.

## In the console

| # | Step | Expected |
|---|---|---|
| 6 | Ravi, a viewer, opens Wire Fraud Sentinel, Channels | The embeds are listed; no Embed on a page, Retire or Pause |
| 7 | James presses Embed on a page twice, naming each and adding the intranet origin, then mints a key on the first | Two embeds; each snippet loads `/embed/v1.js` with its deployment and tenant, asks the server to mint with `$OPS_WIDGET_KEY` and holds no key |
| 8 | He presses Preview on the first and sends a message, then reloads the tab | The first shows 1 key and 1 conversation; the second shows none |
| 9 | He retires the first and confirms | The row shows Retired and no buttons |

## Details

| | |
|---|---|
| Runs on | api: the sample team on the running stack, as `builder` and `viewer`; ui: the console on its own stack and database |
| Replaces | uc-136, the Channels tab's embed button and Preview; `console/scripts/test-uc-130-api.py`, `console/scripts/test-uc-130-ui.mjs`, `console/scripts/test-uc-136-ui.mjs` |
