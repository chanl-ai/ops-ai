# A builder works on an agent's page with its limits and accounts

Status: current. Id: `uc-1015`. Service: `agents-service`. Layers: ui.

Short title: A builder works on an agent's page with its limits and accounts

## Story

As a builder, I want to write an agent's brief, its caller limits and the accounts its apps use on one page, so that
what I change is saved beside what a colleague changes at the same time and nothing of either is lost.

## People

| Person | Role | Does what |
|---|---|---|
| James Richardson | builder | Writes the brief and its added sections, sets the limits and the accounts, tests and publishes |
| Priya Shah | admin | Saves the same agent while James works on it, and changes the workspace's list of sections |
| Maya Okafor | approver | Opens the agent page and changes nothing |
| A member with read-only access | viewer | Reads the workspace's list of sections and cannot change it |

## In this example

In this example we will write a dispute desk's brief, add the tool it mentions from the `@` menu, limit what callers may
change, choose the account of one app and add a Tone section. It assumes a published tool the agent does not hold, a
model that takes a temperature, and platform sign-in with the seeded people. The skill page and the api, sdk and cli
layers of briefs and sections are `uc-757` (`a-builder-writes-a-skill-with.md`); the steps here keep the numbers they
had there.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A builder types `@` in the brief and adds a tool the agent lacks | ui | 11, 12, 13, 14, 15 | 13 |
| S2 | A builder leaves the page after a change and the change is stored, or the page asks first | ui | 16 | 16 |
| S3 | Two people change one agent's brief, limits and accounts, and both changes are kept | ui | 20, 21 | 20 |
| S4 | A reviewer opens the page and can change nothing | ui | 18 | 18 |
| S5 | A builder adds Tone and a section of his own, and the prompt shows them in order with Never last | ui | 28 | 28 |
| S6 | An admin adds a section to the workspace's list and a builder adds it to an agent | ui | 32 | 32 |
| S7 | A builder finds a section in a grouped menu he can search, and a preset writes a sentence he can edit | ui | 33 | 33 |
| S8 | A builder picks connectors before the first test message, and the test panel stays beside the settings he scrolls | ui | 34, 35 | 34 |
| S9 | A builder publishes right after an edit, and the edit is in what is published | ui | 41 | 41 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL and OPA | `make db-up` |
| A tool the agent does not hold | The demo stack the script starts publishes one |
| An app account named through the API | The script writes it to the agent before James opens Tools |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 11 | James opens the agent page, then an agent with an empty brief at 390 and presses Add beside Examples | The brief has its headings and the Uses line is a link. At 390 an empty optional block is one line with an Add link, and the block Add draws is as tall as its hint |
| 12 | On the agent page James types `@` in the brief | The menu lists a tool the agent lacks and says what picking it adds |
| 13 | James picks the tool | The tool is added to the agent and the brief saves |
| 14 | James waits | The brief saves on its own and the page says it is saved |
| 15 | James reads the agent again | The agent holds the tool and its brief mentions it |
| 16 | On Settings James changes Thinking with no model chosen, leaves by a link, by Back while the save fails, and while a good save is still on its way | The model, thinking, rules and limits are drawn, and the change saves. Leaving by a link stores it with no question; when the save fails Back offers Save and leave or Discard, and Discard drops the change; a good save on its way is waited for with no question |
| 18 | Maya opens the agent page | It is view only, with no Edit as plain text; she can open what the agent uses and its model and limits, with the fields off |
| 19 | The walk ends | No page logged an error and no request failed, apart from those a step refuses on purpose |
| 20 | Priya saves a new Goal in the brief and switches parallel reads off while James has the agent page open, and he changes the brief's Purpose and Thinking; on an agent whose model takes a temperature, James empties Highest under "Callers may set temperature", sets Temperature under Model, then fills Highest or switches the limit off; Priya lowers Highest while he raises Lowest, changes Highest while he empties Default and changes another limit, changes another limit while he switches the temperature limit off and on, and changes another limit while he resets Temperature under Model; on Tools, with an account named for one app through the API, James picks another app, chooses its account, puts it back on its default, then picks no app | The page says who saved and keeps his change, and Reload saves his Purpose and Thinking with her Goal and her parallel reads; nothing saves while Highest is empty, and the one save that follows stores the Model's temperature; each of his limit changes is refused once, and after Reload one save holds her limit beside his, a range he switched off stays off, and the agent's own temperature is unchanged unless he reset it, which stays reset; the account picker changes only the app it shows, and picking an app or none saves nothing |
| 21 | James saves the agent from elsewhere, then changes a field on the page | The page reads the agent again and saves with no message |
| 28 | James opens an agent whose brief has no sections, picks Tone from Add section and then Add custom section, names it and writes both; he opens View prompt; Maya opens the same agent (1440 and 390) | The agent opens with no added section and View prompt reads as the service writes it. Both sections save and are drawn, each with a Remove control; View prompt shows Tone before How to answer, his section after it and Never last; at 390 nothing scrolls sideways. Maya reads both sections and sees no Add section and no Remove |
| 32 | Priya opens Settings, Agent instructions and adds Compliance notes; the list then places it before Tone and renames Tone to Voice; James picks Compliance notes from Add section on an agent and opens View prompt, then opens the agent of step 28; a viewer opens the settings page; Priya presses Reset to default (1440 and 390) | The list holds Compliance notes as a menu section. The Add section menu shows one Your sections group, holding Compliance notes and Add custom section. View prompt reads Compliance notes, Voice, How to answer, Hand off when, Never last. The agent of step 28 shows the prompt it had, headed Tone. The viewer reads the list with no Add section and no Reset to default; at 390 nothing scrolls sideways. After the reset the list is the first one |
| 33 | James opens an agent with no sections, opens Add section, searches it, picks Tone, presses its Warm preset, types into the sentence it wrote and opens View prompt (1440) | The menu has a search field and lists the sections under Voice and style, Context and Behaviour, each with its example line; a search for tone lists Tone first and a word no section has lists none. The preset's sentence is drawn as text, saves with the words he typed, and View prompt shows it under Tone |
| 34 | James opens an agent he has never tested and presses Connectors on the test panel before sending anything (1440) | Connectors is on the panel from the start and no test chat exists yet; pressing it makes one test chat for the agent and opens the list |
| 35 | James scrolls the settings beside the test panel at 1440, then at 390 | At 1440 the panel reaches the end of the page with no room under the composer and stays whole in view, not covered, while the settings scroll; at 390 it sits under the settings and scrolls with them |
| 41 | James edits the brief and presses Publish while the save is still on its way | The publish waits for that save, and what is published holds the edit |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| ui | `agents-service/scripts/test-uc-1015-ui.mjs` | passes |

## Non-vacuous check

Step 20 pairs each refused save with the save that follows Reload: her value and his must both be stored, so a page
that drops either side fails. The saves are counted while Highest is empty, so a page that saves an unfinished range
fails too, and each choice in the account picker that must save nothing is paired with the one that does.

In step 28 the builder seeing Add section and two Remove controls is paired with the person who cannot edit seeing none
on the same agent. In step 32 moving a section with the page's own control is not walked: the move is saved through the
list's route (TODO: walk the control by hand).

Step 33 is the check for presets: James types into the sentence the Warm preset wrote, so a preset kept as a
setting beside the text, or drawn as text he cannot edit, fails the save. The search listing Tone is paired with a
word no section has listing none.

Step 34 is the check for Connectors on a new test: the button is looked for before any message, paired with no test
chat having been made yet, so a panel that makes one as it opens fails. Step 35 counts only when the settings moved
more than 100px at 1440, and at 390 the panel must move exactly as far as they do. The 32px and 48px limits in step 35
are assumed from the page's padding, not from a written rule (TODO: confirm them when the layout is built).
