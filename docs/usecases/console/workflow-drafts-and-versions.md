# A builder edits a workflow that saves itself, publishes it past its problems and compares its versions

Status: current. Id: `uc-761`. Service: `console`. Layers: sdk, cli, ui.

The workflow editor saves a working copy when a person leaves a field, or after 3 seconds with no change, and makes no
version until Publish. A change put back to what is stored saves nothing. The header
says where the save stands and how many problems remain; leaving right after a change saves it first, and asks only when it cannot be saved. A second
person's save made on an older copy is refused with who saved first. Publish lists what changed and every problem
that stops it, and sends nothing while one remains; a change of step positions alone goes live with no review. The
Versions tab compares two versions setting by setting and restores one as the working copy. A viewer sees the canvas
with no save state and no Publish.

## Preconditions

| Needs | How |
|---|---|
| A stack with platform sign-in and publish review on for workflows (`major`) | the ui harness with `platform: true` and `OPS_REGISTRY_AUTO_APPROVE=false`; `publishReviewOn({ workflows: 'major' })` |
| A live three-step workflow | James saves it through `POST /v1/workflows/definitions` and asks to publish; Maya approves |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | James opens the workflow | No Save version button; Save is disabled; the save state reads "Saved" and nothing was sent; the problems chip reads "No problems" |
| 2 | James changes a step's settings | "Saving…" then "Saved"; `PUT …/working-copy` was sent and the workflow still has one version |
| 3 | James breaks a step | The chip counts the problem ("1 problem"); the copy still saved |
| 4 | James follows a link right after moving a step | He leaves with the move stored; opened again, the canvas draws it |
| 5 | James opens Publish with the problem | The problem is listed with Fix; pressing Publish sends nothing and the workflow keeps one version |
| 6 | Another builder saves on the copy James read, through the API | Refused with `stale_base`, naming James |
| 7 | James fixes the step and publishes | The dialog lists the changed step; the publish waits for review ("In review") |
| 8 | James moves a step only and opens Publish | The dialog says it goes live at once; publishing makes it live with no review |
| 9 | James opens Versions and compares | Each version is listed; Compare shows the changed setting old and new |
| 10 | James restores version 1 | The working copy holds version 1's steps; no version is added |
| 11 | Ravi, a viewer, opens the workflow | The canvas shows; no save state, no Publish |
| 12 | Screens at 1440 and 390 | Canvas with the save state, the publish dialog and the Versions tab |
| 13 | A developer saves the working copy through the Python SDK | It returns the copy's checks and the workflow still has one version |
| 14 | A second builder saves through the SDK on the copy read before | Refused with 409 `stale_base` |
| 15 | The developer reads the diff and the publish preview | The diff names the changed step; the preview lists no blocker |
| 16 | The developer publishes the working copy in one call | Version 2 exists |
| 17 | `opsai workflows save-copy`, then `diff` | The copy is saved; the diff names the changed step |
| 18 | `opsai workflows publish --working-copy` | The next version is live with the change |
| 19 | Priya pauses the Payee checker agent that the live New payee check workflow's Check payee step runs; James's copy has a broken Note the new limit step and he opens Publish; then the step is fixed, Priya resumes the agent on its page and James opens Publish again (decided 2026-12-24: a paused agent blocks a publish) | The dialog has a row reading "Payee checker (uc-761) is paused. Resume it to publish." with "Used by step Check payee" under it and an Open agent link to the agent's page, and no Fix on that row; the other step's row keeps Fix; Publish is off. After the resume and the fix, Publish lists no problem |
| 20 | James publishes that workflow for review, Priya pauses Payee checker again, and Maya approves the review in Reviews | The error toast "Couldn’t record the decision on <review id>" says "Payee checker (uc-761) is paused. Resume it to publish."; the task stays open with Approve, and the live version does not change |
| 21 | A developer exports the workflow to a file, edits and applies it, applies it again, then applies the file as it was before the first answer came | One new version; the second and third answer `unchanged` with that version |
| 22 | The developer edits the same file and applies it, with no export between | The next version is stored and the file's `base` names it |
| 23 | The developer edits the file and runs `opsai workflows save-copy` twice, each time once more as if the answer was lost | Every save exits 0 |
| 24 | An admin applies a newer version; the developer applies the file and runs `save-copy` | Both exit 3 with `stale_base`; no version is added and the file is unchanged |

## Scripts

| Layer | Script |
|---|---|
| sdk | `scripts/test-uc-761-sdk.py` |
| cli | `scripts/test-uc-761-cli.py` |
| ui | `scripts/test-uc-761-ui.mjs` |
