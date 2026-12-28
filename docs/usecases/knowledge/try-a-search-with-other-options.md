# Try a search with other options before saving them

Status: draft for review.

A knowledge owner opens Test on a base, runs a question, changes an option for one run, sees what the run used, and
saves a changed floor as the base's setting. A member can try every option and cannot save.

| Use case | |
|---|---|
| Id | `uc-1307` |
| Area | Knowledge |
| Runs | the API in Python, the console in a browser |
| Run it | `make usecase-test UC=uc-1307` |

## Who is in it

| Person | Role | Signs in as |
|---|---|---|
| The knowledge owner | Builder | James, a seeded builder of the operations team |
| A reader | Viewer | Ravi, a seeded viewer of the same team |

The console steps run at 1440 wide as both people and at 390 wide as the owner, on the scripted model.

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL | `make db-up` |
| A base named Fees | the script adds `fees.md` in collection Pricing, and `limits.md` and `travel.md` in collection Limits |
| A base named Empty | made with no source |
| One agent that uses Fees | made by the console script |

## Steps and expected results

| # | Step | Expected | Layers |
|---|---|---|---|
| 1 | Open Test on Fees, ask `what does a wire cost` | Search only; passages, `fees.md` first; no agent turn is in Activity | api, ui |
| 2 | Choose collection Limits, ask `does a wire above 10,000 dollars cost more` | passages come back and none is of `fees.md`; the summary names the collection | api, ui |
| 3 | Ask `what does an outgoing wire cost today`, raise the keyword floor to its highest, run again; then type `0.7` in the floor's box, then `0` and leave the field | fewer passages or none; the option is marked changed and the summary names both floors; `0.7` can be typed through `0`; a floor left below the saved one says the run uses the saved one and goes back to it | api, ui |
| 4 | Choose the agent, run | its answer is in the second tab; the passages of the search stay in the first | ui |
| 5 | Open Test on Empty | "Nothing to search yet" and a link to its Documents tab; the question and Run are off | api, ui |
| 6 | On Fees: raise the meaning floor, keep the collection, Save as this base's settings | asked once; the base's settings have the new floor and no collection filter; closing and opening the panel shows both | api, ui |
| 7 | Mode Keywords, limit 1, document `limits.md` | one passage, from that document; the base's settings are as before | waits |
| 8 | Raise the floor again | Left out lists the passages with "below the lowest score" | waits |
| 9 | Press a citation marker of the agent's answer, by keyboard | the document opens over the Test panel at the passage of that marker's number, which is marked; the panel stays open behind it | ui |
| 10 | Give the agent base Trips as well, ask again | one line says it also searched Trips | waits |
| 11 | As the reader: raise a floor and run | works; there is no way to save and no agent to choose | ui |

Steps 7, 8 and 10 wait for fields the query and agent test routes do not return yet: the search mode, limit and
document filter for one run, the passages left out with their reason, and the other bases an agent searched. A floor can only be raised for one run until the route takes a lower one.

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `kb-service/scripts/test-uc-1307-api.py` | steps 1, 2, 3, 5 and 6 |
| ui | `kb-service/scripts/test-uc-1307-ui.mjs` | steps 1 to 6, 9 and 11, at 1440 and 390; written, not run yet, so the ui layer is not claimed |

## Non-vacuous check

Check 2 fails when the collection filter is not sent or not applied: a passage of `fees.md` comes back. Check 3b
fails when a lowered floor changes what comes back, which is why the panel only lets a floor be raised. Check 6 fails
when saving sends more than the changed floor: the keyword floor or the base's collections change.
