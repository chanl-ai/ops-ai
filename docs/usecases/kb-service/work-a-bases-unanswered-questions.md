# Work a knowledge base's unanswered questions

Status: draft. Id: `uc-kb-5`. Service: `kb-service`. Layers: api, sdk, cli, ui.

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
| 7 | SDK: read the base's open questions | The same questions and counts as the screen. A gap: no call yet |
| 8 | CLI: list the base's open questions | A gap: no command yet |

## Gaps

| Gap | Card |
|---|---|
| The SDK cannot list a knowledge base's unanswered questions yet | card: to file |
| The CLI cannot list a knowledge base's unanswered questions yet | card: to file |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `kb-service/scripts/test-uc-kb-5-api.py` | steps 1 and 3 to 5; passes on a local stack |
| test | `services/agents-service/tests/api/test_knowledge_reports.py` | step 2: a thumbs down sends the question and what the answer cited |
| sdk | | gap |
| cli | | gap |
| ui | | steps walked; no script yet |
