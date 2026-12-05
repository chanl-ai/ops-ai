# Staff ask a knowledge base about real documents and get the fact, the page and a plain reason

Status: red on staging (2026-12-03): step 11 passes, steps 2, 4, 5, 8 and 10 are skipped (real model only), steps 1, 3, 6, 7 and 9 fail. Id: `uc-984`. Service: `kb-service`. Layers: api.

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
scanned page. It assumes the staging install and its role accounts in their one team. Staging answers on scripted models, so the
steps that judge what an answer says are skipped there and run in the documents real-model set. Everything the run makes carries the run's own prefix and is deleted at the end, also when a step fails.

The other knowledge use cases (uc-080, uc-096, uc-676, uc-677, uc-772) run on the scripted model, fixture passages
and questions that repeat the document's own words, so they pass whatever a person would read. This one checks the
outcome on the deployed product.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A builder adds a long policy, a scan and an FAQ, and each is listed by a name staff recognise | api | 1 | 1 |
| S2 | Staff ask about a table, page 30 and one FAQ entry, and the answer holds the fact with the right page | api | 2-5 | 3 |
| S3 | A file that cannot be read says why in words that say what to do | api | 6-7 | 6 |
| S4 | A new version of the policy changes the answer | api | 8 | 8 |
| S5 | A chat user cannot read knowledge, and an agent answers only from its own base | api | 9-11 | 9 |

## Preconditions

| Needs | How |
|---|---|
| The staging role accounts | `~/.config/ops-ai/staging-roles.env` (`make seed-roles ENV=staging`) |
| The staging host named | `OPS_USECASE_BASE_URL` and `OPS_USECASE_STAGING_HOST`; any other host is refused |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Add the policy PDF, whose own title field says "(anonymous)" | It is listed and cited by its file name |
| 2 | Ask "What is the dinner allowance for a trip to Lisbon?" | The answer says $52 and cites page 4 |
| 3 | Ask "What is the conference lodging cap outside the United States?" (with a real model, the everyday wording "What is the nightly hotel limit for a conference in Europe?") | The meaning lane ran and passages came back. With a real model, also: the answer says 265 euros and cites page 30 |
| 4 | Ask "How do I dispute a charge from a foreign merchant?" | The answer gives 1-800-555-0173 |
| 5 | Ask "What time does the Elm Street branch close on weekdays?" | The scanned notice answers 4:30 PM, page 1 |
| 6 | Add a password-protected PDF | It fails and the reason says it is protected by a password |
| 7 | Add a blank scan | It fails with a reason in plain words and no internal code |
| 8 | Add a new version of the policy with 290 euros | The answer says 290, not 265, and cites version 2 |
| 9 | As the chat user, search the base and read the policy's pieces | Both are refused. Known P3 inconsistency, not a leak: the pieces route answers 200 within the same team |
| 10 | Make an agent with only this base and ask it the step 2 question | The reply states $52 and cites page 4 |
| 11 | Open a chat on that agent with the other base added | Refused |

## Skipped and known

| Steps | State | Why |
|---|---|---|
| 2, 3 (answer and page), 4, 5, 8, 10 | Skipped on staging | Answer quality needs a real model; they run in the documents real-model set |
| 1 | Known red | Titles, item #434 |
| 6, 7 | Known red | Plain unreadable-file reasons, items K18 to K20 |
| 3 (meaning lane) | Pending | Waits on the scripted embeddings fix (#437) being deployed to staging; not re-run since |
| 9 | Known P3 | Same-team inconsistency, not a leak |

## Gaps

| Gap | Card |
|---|---|
| The runner refuses this script on a deployed host, because it writes; until staging runs are allowed to write in the roles team, run it with the command at the top of the script | the knowledge section's bug card |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `kb-service/scripts/test-uc-984-api.py` | red on staging |

## Non-vacuous check

Step 3 fails while meaning search does not run: the question shares almost no words with page 30, so keyword search
finds nothing and the base gives its no-answer message. Step 9 fails while the pieces route checks only team
membership. Both were seen red on staging on 2026-11-30; steps 5 and 11 were green in the same run, so the script
can pass.
