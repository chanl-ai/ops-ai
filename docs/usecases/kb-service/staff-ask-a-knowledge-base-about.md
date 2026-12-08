# Staff ask a knowledge base about real documents and get the fact, the page and a plain reason

Status: draft, not run since steps 2, 3a, 4, 5 and 8 became checks (2026-12-08); last staging run 2026-12-03 had steps 1, 3, 6, 7 and 9 red. Id: `uc-984`. Service: `kb-service`. Layers: api.

Short title: Staff ask a knowledge base about real documents and get the fact, the page and a plain reason

## Story

As a builder at a credit union, I want to load our travel policy, a scanned branch notice and the member FAQ into a
knowledge base so that staff and an agent answer with the right figure and the page it came from, and so that a file
that cannot be read says why.

## People

| Person | Role | Does what |
|---|---|---|
| The builder account | builder | Makes the base, adds the files, asks the questions, makes the agent |
| The chat-user account | chat_user | Tries to read the policy's text, which their role may not view |

## In this example

In this example we will add five realistic files to a new knowledge base and ask the questions staff ask: a rate in a
table on page 4, a rule on page 30 in everyday words, one answer out of a 200-question FAQ, and a closing time from a
scanned page. It assumes the staging install and its role accounts in their one team. Each question's step checks the passages it reaches (the page and the figure). Everything the run makes carries the run's own prefix and is deleted at the end, also when a step fails.

The other knowledge use cases (uc-080, uc-096, uc-676, uc-677, uc-772) run on the scripted model, fixture passages
and questions that repeat the document's own words, so they pass whatever a person would read. This one checks the
outcome on the deployed product.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A builder adds a long policy, a scan and an FAQ, and each is listed by a name staff recognise | api | 1 | 1 |
| S2 | Staff ask about a table, page 30 and one FAQ entry, and the passages that come back hold the fact on the right page (table page 4 in step 2, page 30 in 3a, FAQ in 4, scan in 5) | api | 2-5 | 2 |
| S3 | A file that cannot be read says why in words that say what to do | api | 6-7 | 6 |
| S4 | A new version of the policy changes what page 30 says, from version 2 | api | 8 | 8 |
| S5 | A chat user cannot read knowledge, and a chat cannot add a base the agent was not given | api | 9-11 | 9 |

## Preconditions

| Needs | How |
|---|---|
| The staging role accounts | `~/.config/ops-ai/staging-roles.env` (`make seed-roles ENV=staging`) |
| A host | A local stack, or `OPS_USECASE_BASE_URL` and `OPS_USECASE_STAGING_HOST` for staging; any other deployed host is refused |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Add the policy PDF, whose own title field says "(anonymous)" | It is listed and cited by its file name |
| 2 | Ask "What is the dinner allowance for a trip to Lisbon?" | A passage on page 4 holds $52 |
| 3 | Ask "What is the conference lodging cap outside the United States?" | The meaning lane ran and passages came back (3), and a passage on page 30 holds 265 (3a) |
| 4 | Ask "How do I dispute a charge from a foreign merchant?" | A passage from the FAQ holds 1-800-555-0173 |
| 5 | Ask "What time does the Elm Street branch close on weekdays?" | A passage from the scanned notice, page 1, holds 4:30 |
| 6 | Add a password-protected PDF | It fails and the reason says it is protected by a password |
| 7 | Add a blank scan | It fails with a reason in plain words and no internal code |
| 8 | Add a new version of the policy with 290 euros | Page 30's passages say 290, not 265, from version 2 |
| 9 | As the chat user, search the base and read the policy's pieces | Both are refused. Red until #480 merges: the pieces route answers 200 within the same team |
| 11 | Make an agent with only this base, then open a chat on that agent with the other base added | Refused |

## Skipped and known

| Steps | State | Why |
|---|---|---|
| Written answers and the agent's reply | Deleted | No step judges the written answer or the agent's reply: the scripted model cannot write them and the script has no switch for a real model, so a step there could only skip. Steps 2, 3a, 4, 5 and 8 check the passages each question reaches (page and figure), so a wrong page or figure is red on any install |
| 1 | Known red | Titles, item #434 |
| 6, 7 | Known red | Plain unreadable-file reasons, items K18 to K20 |
| 3 (meaning lane) | Pending | Waits on the scripted embeddings fix (#437) being deployed to staging; not re-run since |
| 9 | Known red | The pieces route answers 200 to a chat user in the same team while search says 403; the base content access fix, #480, turns it green |

## Gaps

| Gap | Card |
|---|---|
| The runner refuses this script on a deployed host, because it writes and is not marked safe; the script itself runs through `scratch()` and `client()`, so a local stack runs it | the knowledge section's bug card |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `kb-service/scripts/test-uc-984-api.py` | red on staging |

## Non-vacuous check

Step 3 fails while meaning search does not run: the question shares almost no words with page 30, so keyword search
finds nothing and the base gives its no-answer message. Step 9 fails while the pieces route checks only team
membership. Both were seen red on staging on 2026-11-30; steps 5 and 11 were green in the same run, so the script
can pass.
