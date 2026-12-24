# Work a knowledge base's unanswered questions

Status: draft. Id: `uc-kb-5`. Service: `kb-service`. Layers: api, ui.

Short title: Fix what a base could not answer

## Story

As a knowledge owner, I want the questions my base could not answer and the answers marked wrong in one list, so that
I know what to add or correct.

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Admin asks an agent a question the base cannot answer, twice | One open question, asked twice, with no asker named |
| 2 | Admin gives a cited answer a thumbs down with a reason | It is listed on the cited base as reported, with the reason |
| 3 | Admin opens a question in the Test sheet, assigns it and marks it solved | It leaves Open and is listed under Solved |
| 4 | Admin asks a question holding an email address | The list shows `[email]` in its place |
| 5 | Viewer opens the same list | The questions are listed with no Dismiss or Accept control |
| 6 | Steps 1 and 3 at 1440 and 390 wide, with the list loading, empty and failing | Each state has its wording; empty reads that every question found an answer |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | | service tests only; no script yet |
| ui | | steps walked; no script yet |
