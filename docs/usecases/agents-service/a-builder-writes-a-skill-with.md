# A builder writes a skill with steps and an agent brief, and a chat follows the steps

Status: current. Id: `uc-757`. Service: `agents-service`. Layers: api, sdk, cli, ui.

Short title: A builder writes a skill with steps and an agent brief, and a chat follows the steps

## Story

As a builder, I want to write an agent as a short brief and its procedures as skills with numbered steps, so that the
agent follows each procedure one step at a time and a chat goes on from the step the last reply reached.

## People

| Person | Role | Does what |
|---|---|---|
| James Richardson | builder | Writes the skills and the brief, adds what the brief mentions, asks to publish, chats |
| Maya Okafor | approver | Approves the agent's publish, since a brief's never rules are reviewed by a second person |
| A member with read-only access | viewer | Opens the skill page and can change nothing (ui) |
| Priya Shah | admin | Changes the workspace's list of agent instruction sections and resets it |

## In this example

In this example we will freeze an account in three steps: read the account (a rule checks the result), confirm the
caller (a second skill, run as a step, whose sentence check a judge model decides) and place the freeze (a write that waits for a person, checked by a rule on
what the bank answered). It assumes a tool module
with a read and a write on a mock bank, published for the team, and platform sign-in with the seeded people.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A builder saves something else on an agent written before the brief, and its prompt stays as it was | api | 1 | 1 |
| S2 | A builder writes a brief, and the agent cannot publish until what the brief mentions is added | api | 2, 3, 4, 5 | 3 |
| S3 | A person chats, and each reply goes on from the step the last one reached | api | 6 | 6 |
| S4 | A developer does the same through the Python SDK | sdk | 7, 8 | 8 |
| S5 | A developer does the same from files through `opsai` | cli | 9 | 9 |
| S6 | A builder types `@` in a step of the skill, picks a tool, and the test chat shows the step | ui | 10, 17 | 10 |
| S7 | A builder adds Tone and a section of his own to a brief, and the prompt shows them in order with Never last | api | 24, 25, 26, 27 | 24 |
| S8 | An admin adds a section to the workspace's list, a builder adds it to an agent, and agents saved before keep their prompt | api | 29, 30, 31 | 29 |
| S11 | A builder splits a skill with parts into one skill per part; a reviewer cannot | ui | 36 | 36 |
| S12 | A builder uses the editor's button bar, insert dialog and Markdown view at 1440 and 390, and an edit leaves a table, an image, a link definition, a task list and blank lines as they were | ui | 37 | 37 |
| S13 | A builder adds an indented if line to a skill written as plain text, and it stays a plain line when the skill is opened again | ui | 38 | 38 |
| S14 | A builder pastes a table from a spreadsheet into a skill, and it saves as rows with tab-separated cells | ui | 39 | 39 |
| S15 | A builder's skill saves when a field is left and three seconds after the last change, not between | ui | 40 | 40 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL and OPA | `make db-up` |
| A read tool and a write tool that needs approval | The scripts publish a tool module on a mock bank (`lib/main_chains.py`, `publish_bank_module`) |
| The write of step 6 waits for someone other than James | James is not an Admin, and only an Admin approves their own request; nothing to set |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | James grants a tool to an agent that has no brief | The reply has `brief: null`, `promptMode: null` and the same `instructions` |
| 2 | James saves a brief on a second agent, renames it, then tries to save `instructions` alone | `promptMode` is `brief` and the instructions start with `# Who you are` and the agent's name; the rename rewrites them; the last save is refused, 422 `brief_owns_prompt` |
| 3 | The brief mentions a tool the agent lacks; James asks what blocks the publish, tries to publish, then adds the tool twice | The check lists `missing_reference` for that tool at `brief.howToAnswer`; the publish is refused, 422 `cannot_publish`; the first insert adds the tool and the second adds nothing and saves no version |
| 4 | James saves and publishes a one-step skill and a three-step skill that runs it, then adds the three-step skill to the agent. He also saves a write step with no rule check, and a step that only names a tool in its sentence | The read's and the write's checks are marked `rule`; the insert adds the skill, the skill it runs and the write tool it names. The write step with no rule is refused, 400 `write_needs_rule`; the step that only names a tool runs none and the publish check blocks on it (`bad_step`). A skill saved as text whose `if not result.balance > 0:` / `stop "..."` lines guard the read (api) stops a run on an account that owes money and holds the write after it (`skillRun.holds`); the write asked for in the next reply is refused: no person is asked and the bank receives no hold (api) |
| 5 | James asks to publish and Maya approves | The check is clear, the agent is live and `uses` counts 2 tools and 2 skills |
| 6 | James chats: asks for the freeze before any skill is started, then starts the skill, makes the read, asks an unrelated question, gives the date of birth so the judge passes the confirm step, asks for the freeze | The freeze asked for first is refused: no person is asked and the bank receives nothing. The replies' `skillRun` then reads step 1, step 2 inside the second skill, the same again, step 3, and step 3 while the write waits for a person; the bank has received no freeze. A rejected freeze ends the skill as failed with `why: denied`. A second skill, with each tool picked inside its step's sentence, ends as blocked on an account that owes money, the record giving the rule, the ending's meaning, step 1 and `inReply: true`; the next reply can start it again, and it goes on to step 2 on an account with money; the write its test chat waits on is listed in Human Tasks. On the dev stack, a step that asks another agent is refused without a rule check, the hand-off is refused before its skill starts, and it runs as the step |
| 7 | The SDK creates and publishes the two skills, then saves a write step with no rule check | The stored steps run a tool, a skill and a tool, the read's and the write's checks are rules, and the save without one is refused, 400 `write_needs_rule` |
| 8 | The SDK applies an agent definition with a brief, asks the publish check, adds the tool and the skill, publishes | One problem before, none after, and the agent is live |
| 9 | `opsai skills apply` and `publish`, `opsai agents apply`, `publish-check`, `add-reference`, `publish` | The same result from files, with the publish waiting for review or live; a file whose write step has no rule check is refused |
| 10 | James opens the three-step skill in the console, which draws its notes and steps as one plain text (a text editor, not a list of step cards), types `@` in the middle of step 2 and picks a tool. A skill written as text with an `if` line is opened too | The page draws the notes and three steps as one text; the tool is drawn once and saved as the step's `use`. The text's reading marks each `if` line `checked` when the tool above returns what it tests and `agent` when it is the agent's own words; the editor draws no mark on the line. A reviewer opens the same skill with the text read-only. With text unsaved and a newer version saved by someone else, his save is refused; Reload shows their text and name, keeps his text as a read-only copy he can open, and nothing saves over their text unless he copies from it or uses it; the next save holds their text and what he copied in |
| 17 | James opens the test chat, then a chat whose reply ended a skill on a reviewer's rejection | The panel shows the skill and the step it is on; the chat view shows, once under that reply, that the skill stopped at step 3 because a reviewer rejected the action |
| 20 | Two sessions read the same agent draft and both save (api) | The second save is refused, 409 `stale_base`, naming who saved and when, and a save that names no copy is refused, 400 |
| 21 | Two sessions save the same skill draft (api) | The second skill save is refused under the same version number |
| 22 | Two sessions send the skill as text (`source`, the text editor's save) from the same copy (api) | The second save is refused, 409 `stale_base` with the shared error shape naming who saved; the stored text is the first session's |
| 23 | James and Maya reach the workflows list and canvas, the skill page (James types a mention, then resizes) and Human Tasks by the sidebar's links at 1440 and 390; with skill publishes set to always need a review, Maya opens James's publish from Human Tasks (ui) | No console errors on any of those pages; the open task is the `review-sheet` with its `review-approve` button |
| 24 | James saves a brief with a custom section and Tone, in that order, and opens View prompt (the prompt route); he then names a custom section `never` | The reply's `brief.sections` holds both with `kind`, `name` (Tone's fixed title filled in) and `text`; the prompt's headings read Who you are, Tone, How to answer, his section, Hand off when, Never, ending with the never rule. The second save is refused, 422 `validation_failed`, the message naming `brief.sections`, and the stored sections stay |
| 25 | James saves a brief with no `sections`, as every brief before them | `brief.sections` is `[]` and the prompt's headings are the ones it had: Who you are, How to answer, Hand off when, Never |
| 26 | The SDK applies an agent definition whose brief has `sections`, reads it back and reads the prompt | The same two sections and the same heading order |
| 27 | `opsai agents apply` on a file whose brief has `sections`, then `export` | The export prints `brief.sections` and `instructions` with the headings in order |
| 29 | Priya reads the workspace's list of sections, adds Compliance notes straight after Tone and renames Tone to Voice; James and a viewer read the list and each tries to save and to reset it; James saves a brief with Compliance notes and Tone; Priya resets the list | The save is Priya's alone: James and the viewer read the new section and are refused, 403. The brief replies the sections named Compliance notes and Voice, and the prompt's headings read Who you are, Voice, Compliance notes, How to answer, Hand off when, Never. The agent of step 24 has the same `instructions` and prompt as before, still headed Tone. After the reset the list is the one first read. The list first read offers a Warm preset on Tone with an id, an icon and a sentence |
| 30 | The SDK reads and saves the list as Priya, saves it as a viewer, applies an agent whose brief has the added section, and resets the list | The viewer's save is refused, 403; the same two sections and heading order; the list read after the reset is the first one; the list read offers the Warm preset on Tone |
| 31 | `opsai agents sections`, `sections-apply` on a file as Priya and as a viewer, `agents apply` and `export`, then `sections-reset` | The viewer's command fails; the export prints the two sections and `instructions` with the headings in the list's order; `sections` prints the first list again |
| 36 | James opens a skill with two parts and presses Split skills, once at 1440 and once at 390; Maya, a reviewer, opens the same page (ui) | Each press makes one skill per part and the page names them; the page does not scroll sideways; Maya sees the parts and no Split skills button |
| 37 | James opens a skill whose text holds a table, an image, a link definition, a task list and blank lines, types five letters beside the blank lines, adds a heading and an If / else, inserts a tool from the dialog, then repeats the bar at 390 (ui) | The bar shows formatting, indent, Tool, Knowledge, Skill, If / else and both views; the Markdown view shows the saved text as it is and back changes nothing; five typed letters add five letters and every other byte stays; Insert tool shows what the tool is before it goes in and writes `@tool:id`; at 390 the bar is one menu with every insert and both views, the dialog fits and the page does not scroll sideways |
| 38 | James opens a skill written as plain text, types an indented line `    if the card is blocked: say so` under its last line, saves and opens the skill again (ui) | The line is a plain line of text, not a code block, and the saved text keeps its four leading spaces |
| 39 | In the same skill James pastes a table copied from a spreadsheet under its first line and saves (ui) | The saved text holds the table as plain lines, one row per line with its cells apart by tabs |
| 40 | James changes a skill's Use when and leaves the field, then types in it and waits (ui) | The skill saves when the field is left and again about three seconds after his last change, with no save in between; both changes are stored |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `agents-service/scripts/test-uc-757-api.py` | passes |
| sdk | `agents-service/scripts/test-uc-757-sdk.py` | passes |
| cli | `agents-service/scripts/test-uc-757-cli.py` | passes |
| ui | `agents-service/scripts/test-uc-757-ui.mjs` | see the registry row |

## Non-vacuous check

Step 6. The third reply calls no tool, and the fourth still finds the skill inside step 2. Without the record carried
between replies every reply starts with no skill running: with `carried_run` left out of the turn, step 6 failed with
the trail `(1, False), (None, None), (None, None), (None, False), (None, False)`, 13 of 14 checks passed. Step 3 is the
second: it pairs the refused publish with the publish that goes through once the tool is added.

Step 6 also runs a skill whose steps hold the tool picked inside each sentence, as the console saves them, on the
agent page's test chat. The account with money going on to step 2 is the paired check, so the skill does not end as
blocked for any other reason. The freeze asked for before any skill is started is paired with the same call reaching a
reviewer once the skill is on step 3.

Step 24 is the check for the added sections: they are saved with the custom section first and the prompt still reads
Tone before How to answer and the custom section after it, so a prompt written in saved order fails it. Step 25 is its
pair: the same brief without sections gains no heading.

Step 29 is the check for the workspace's list: Compliance notes is placed straight after Tone, so a prompt that writes
a new section after the ones the product ships fails the heading order, and Tone is renamed in the same save, so the
agent of step 24 fails the step if a change to the list rewrites a saved prompt. Priya's save going through is paired
with James's and the viewer's being refused.

The agent page's own steps, with the caller limits, the account picker and the added sections, are walked by
`uc-1015` (`a-builder-works-on-an-agent.md`).
