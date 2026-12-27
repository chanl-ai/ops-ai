# Only a person who may decide a review decides, resumes or replays it

Status: current. Id: `uc-782`. Service: `agents-service`. Layers: api.

Short title: Only a person who may decide a review decides, resumes or replays it

## Story

As a reviewer, I want only people who may decide a task to decide it, by any route and at any time, so that the
two-person rule holds even after someone has already decided.

## People

| Person | Role | Does what |
|---|---|---|
| Joe | Builder of Operations | Asks the agent for a write, starts a workflow run, asks to publish two workflows and for two tool modules' security reviews; may not decide either, since only an Admin approves their own request |
| Maya | Approver of Operations | Approves Joe's write and the Human Task on his run |
| Rohan | viewer in Operations | Holds no approve cell; tries to decide Joe's publish request |
| Wanjiru | workspace admin (Admin in every team), acting in Platform | Decides Operations' publish requests |
| Sam | Security's admin, acting in Security | Decides the modules' security reviews, which Security holds |

## In this example

In this example Joe tries to decide his own chat write and his own run's Human Task by every route, before and after a
reviewer decides it, then has signed-in people decide outside the team they act in. Its people are signed in with the dev seed's roles; only an Admin approves their own request.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | Joe cannot approve his own chat write, in Reviews, on the chat card or in a bulk decision | api | 1-4 | 2 |
| S2 | After Maya approves, Joe posting the same decision is refused and resumes nothing | api | 5-6 | 6 |
| S3 | Maya posting her decision again gets the approved review, and the chat goes on only once | api | 7 | 7 |
| S4 | After Maya decides Joe's Human Task, Joe's repeat is refused and Maya's is answered | api | 8-12 | 11 |
| S5 | A Viewer is refused, and a workspace admin and Security's admin decide outside the team they act in, one at a time and in bulk | api | 13-18 | 15 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL and OPA | `make db-up` |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Joe asks the fraud agent to hold a wire | The write waits on an approval card |
| 2 | Joe approves it in Reviews | 403 |
| 3 | Joe approves it on the chat card | 403 |
| 4 | Joe bulk-decides it | Nothing is decided; his task is skipped with the refusal |
| 5 | Maya approves it with a step-up | 200; the chat resumes once |
| 6 | Joe posts the same decision again | 403 |
| 7 | Maya posts the same decision again | 200, approved; no second resume |
| 8 | A workflow with one Human Task is made live | Live |
| 9 | Joe starts a run of it | The run waits on its task |
| 10 | Maya approves the task | 200 |
| 11 | Joe posts approve, then reject, on the decided task | 403 both times, before the decision is named |
| 12 | Maya posts approve again | 200, approved |
| 13 | Priya turns publish review on for Operations' workflows; Joe saves two and asks to publish them (signed-in people from here on) | Both wait for review |
| 13b-c | Rohan, a Viewer, decides the first in Reviews, then in a bulk decision | 403 both times |
| 14 | Wanjiru, acting in Platform, approves the first in Reviews | 200, approved |
| 15 | Wanjiru approves the second in a bulk decision | It is updated |
| 16 | Joe asks for two of his tool modules' security reviews | Both wait in Security |
| 17 | Sam, acting in Security, approves one in Reviews | 200, approved |
| 18 | Sam approves the other in a bulk decision | It is updated |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `agents-service/scripts/test-uc-782-api.py` | passing |

## Non-vacuous check

Steps 6 and 11. With the decider check removed from the replay branches (`hitl_facade.decide` and
`engine_reviews.decide`), step 6 and step 11 approve answer 200 and step 11 reject answers 409 already_decided, so
those three checks fail; seen on 2026-11-24.
