# Make a client's investment proposal as slides

Status: current. Id: `uc-1407`. Service: `files-service`. Layers: api.

Short title: Make a client's investment proposal as slides

## Story

As a wealth adviser, I want to start a client's proposal from my team's slides so that I walk into the meeting with a
finished deck, and everything I still have to fill in is marked and counted.

## People

| Person | Role | Does what |
|---|---|---|
| Priya Shah | admin of `team_ops` | Gives the team the investment proposal template |
| Ravi Menon | viewer in `team_ops` | Makes the slides, fills them in and downloads them for PowerPoint |

## In this example

In this example we will load a template that is a deck, make the slides for the Okafor Family Trust without the one on
reasons, fill in the facts, a chart of the mix and a table of what would move, and download the PowerPoint file. It
assumes the seeded Harbor & Pine people. The client, the firm and every figure are invented, and nothing here is advice.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A viewer makes slides from a template, and gets slides alone | api | 1-2 | 2 |
| S2 | What is left to fill in is counted down, and a slide never holds more than fits | api | 3-5 | 5 |
| S3 | The PowerPoint file holds every slide with the filled-in facts and figures | api | 6-7 | 6 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL and OPA | `make db-up` |

## Steps and expected results

Each step is something a person does through the public SDK, the CLI or the console. A step the product cannot do yet
stays in the table as **Open**, and a card is filed for it; the script never reaches around the product with a helper.

| # | Step | Expected |
|---|---|---|
| 1 | Priya loads the investment proposal, and Ravi reads it | It is a deck of nine slides. The note that starts a document is on none of them, since a client would see it |
| 2 | Ravi composes it without "Why this mix" and makes it | A deck of eight slides with 18 things left to fill in |
| 3 | He fills in the twelve facts, such as the client, the goal and the fee for a year | Six things are left |
| 4 | He gives the chart its figures and the table its rows | Four things are left |
| 5 | He sends a table of twelve rows for a slide that holds ten | Refused (422), and the slide keeps the table it had |
| 6 | He downloads the deck for PowerPoint | Eight slides, with every fact and every row of the table |
| 7 | He reads the last slide and deletes the deck | It says that values can go down as well as up |

## Gaps

| Layer | Gap | Card |
|---|---|---|
| ui | New draws the slides of a deck template, and the chat makes one from four answers. Both are played by the demo story `scripts/videos/stories/investment-proposal.yaml`; no script here checks them | card: documents |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `files-service/scripts/test-uc-1407-api.py` | not yet run |

## Non-vacuous check

Step 2, "slides alone": without the rule that a deck takes no starting note, composing puts a text part before the first
slide, and files-service refuses the deck. Seen failing on 2026-12-30 in
`packages/ops_document_model/tests/test_templates.py`: the pieces were `['text', 'slide']` where `['slide']` was asked.
