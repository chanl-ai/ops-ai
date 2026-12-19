# A person's own chat message shows what they typed; everyone else reads it hidden

Status: draft for review, revised after two design reviews and the decisions below. Today's behaviour was read from the
code on develop at e2129563c; no run was made, and nothing proposed here is built until its branch merges.

A person who types an account number into a chat sees their own words. A teammate who is allowed to open that
conversation reads the same number, because the typed text is kept as typed and served as kept. The team decided on
2026-12-15 that masking hides personal data from other staff and from logs while the sender's own bubble shows what they
typed, with a small note saying it was hidden. That decision also said the AI does not read the value, which conflicts
with the rule already written down; the decision further down settles it as a team setting.

## Pitch

| | |
|---|---|
| Problem | A claims lead who is allowed to open a colleague's conversation reads the number the colleague typed; the sender has no sign that others will not |
| Journey | Maya types an account number. Her bubble shows it as typed, with "Hidden from other people and logs". Ravi, whose team lets him read Maya's conversations, sees that number hidden, worded the way every other hidden value is |
| Thinnest solution | Mask the message text when it is read by anyone but its sender, at read time; keep the typed text for the sender; add the note to the sender's bubble; let a team choose whether the AI reads the typed value or its masked form |

## Today

| What | Where | Behaviour |
|---|---|---|
| The typed text is kept in the run's input, not in a message record | `routers/chat.py:904` (graph input), `:722` (recorded) | A thread's messages are rebuilt from the run on every read (`chat_threads.py:621-627`); `chat.py:897` only builds the start frame |
| A thread is served as rebuilt to whoever may read it | `routers/chat.py:522-548`, `chat_frames.py:78-92` | `as_read` shapes approval cards and Ops cards; it does not touch a message's text |
| Who may read another person's thread | `policies.py:172`, `check.py:145` | `chat.view` is own-only and `chatThreadsOwnerOnly` is on by default, so another reader exists only on a team that turned it off |
| Other routes that carry the typed text | `routers/chat.py:1246` (run-id replay), `routers/events.py:94` (reattach to a run's events), `routers/graphs.py:351` (the thread state read, whose `values` hold the run's input) | Each serves the typed text to whoever may read the thread |
| The thread title, list preview and search row | `routers/chat.py:1074`, `chat_threads.py:975-985`, `routers/activity.py:145` | The title is the first 48 characters of the typed question, and the search row and list preview hold the question too; they reach admins in thread lists, search and the activity page when `chatThreadsOwnerOnly` is off |
| The sender's bubble | `message-view.tsx:45-113` | Draws `message.content` as served, with no wording helper |
| A reply | `kernel.py:1440-1473` | With `redactPii` on, what a turn shows and returns is masked; "what the model reads, and the history a pause keeps, are not" |
| What the model reads | `roles-and-permissions.md` E34 and D31 | "`redactPii` masks what people see; it defaults on and the model sees real values" |
| Memory | `memory.py:308-359` | Memory extraction is its own model call (alias `memory-extract`) over the typed message and the history; saved memories reach later turns of every agent on the team |
| Team masking settings | `policies.py:381`, `roles-and-permissions.md:377` | `aiStepsMaskPersonalData` is a per-team switch, on until a team sets false |
| Logs | `ops_service_kit/logging.py:130` | Text is masked before it is written |

Consequences. The sender's bubble already shows what they typed, live and after a reload. On a team that lets people read
each other's conversations, the reader sees the typed value too, so the 2026-12-15 decision is not met for "other staff".
On a default team nobody else can open the thread, and the gap is limited to the routes above.

## Decisions

Decided 2026-12-18: whether the AI reads the typed value real or masked is a team setting. The default is real, which is
what E34 and D31 already say. Other staff and logs read the value hidden under either choice. The setting sits with the
team's other masking settings. This replaces the 2026-12-15 wording that the value is hidden from the AI, which holds only
for a team that turns the setting on.

Decided 2026-12-18: the settings permission cell changes the setting, and each change is audited through the existing
policy save. Memories saved before a team turns the setting on stay as they are, with no backfill; memory extraction from
then on follows the setting.

| Team setting | The AI reads | Other staff and logs read | The sender's note says |
|---|---|---|---|
| Off (default) | The value as typed | Hidden | "Hidden from other people and logs" |
| On | The masked form | Hidden | "Hidden from other people, logs and the AI" |

A team that turns it on accepts that an agent can no longer act on a number typed in chat, such as looking up a customer by
account number, until the person gives it by another route.

## The setting

| Part | Value |
|---|---|
| Key | `chatMaskTypedValuesForAi` |
| Title and screen line | "Hide typed personal data from the AI in chat" with the default shown as "Off for every team" |
| Default | `{}`: off, so a team that sets nothing keeps today's behaviour |
| Scope | per team, live |
| Changed by | `settings.manage` in the acting team: turning the setting off loosens masking, so it sits with the cell that governs loosening settings, not with `workflows.manage` as `aiStepsMaskPersonalData` does |
| Audit | Each change is saved through `PUT /v1/policies/{key}`, which audits it (roles page, policy header) |
| Where it is written down | A row beside `roles-and-permissions.md:377`; a row beside `docs/services/platform-service/overview.md:116`; a `policy-default` line beside `aiStepsMaskPersonalData` in `access-exceptions-allowlist.txt:65` |

## Proposed behaviour

| # | Rule | Where |
|---|---|---|
| 1 | Nothing is stored differently: the typed text stays in the run input, so regenerate, edit-and-resend and the sender's own read keep it as typed. This is not a migration | `chat.py:904`, `chat.py:887` |
| 2 | A reader other than the sender gets the message text masked (`ops_pii.mask`, read only) when the agent has `redactPii` on. The sender gets it as typed; `maskedFromOthers: true` is set only on a message that masking changed, so a plain message has no flag and no note, and `maskedFromAi` is set from the setting | `as_read` in `chat_frames.py` |
| 3 | The same masking applies, for a reader who is not the sender, to run-id replay, to reattach through the events route, and to the thread state read | `chat.py:1246`, `events.py:94`, `graphs.py:351` |
| 4 | The thread title, the list preview, the search row and the activity line drawn from them are masked for a reader who is not the sender; the plan confirms whether the activity page draws the title | `chat.py:1074`, `chat_threads.py:975-985`, `activity.py:145` |
| 5 | The team setting is as in the table above | `policies.py` beside `aiStepsMaskPersonalData` |
| 6 | With the setting on, the chat route passes the turn a flag. The kernel masks the typed message and the user turns of the history before the model call, and memory extraction reads the masked message and history, so memories saved from then on hold the token. Regenerate, edit-and-resend and retry pass the same flag. The run input is untouched, so rule 1 still holds | `chat.py` graph input (`:863`, `:996`), `run_turn` in `kernel.py`, `memory.py` |
| 7 | With the setting on, the tool arguments the model writes carry the token, and tool results are not masked (E34), so the setting covers the typed value only | none: stated so nobody reads it as covering tool results |
| 8 | The sender's bubble shows the note for the setting in force when `maskedFromOthers` is true | `UserMessage` in `message-view.tsx` |
| 9 | A reader other than the sender sees a masked value through the one wording helper every other hidden value uses, never a raw `[account]` token | `UserMessage`, `masked-values.ts` |
| 10 | An agent with `redactPii` off serves the text as typed to everyone, sets no flag, shows no note, and the setting has no effect | `as_read`, `run_turn` |
| 11 | `maskedFromOthers` and `maskedFromAi` are fields of the thread message in the API contract, the SDK and the embed app, which draws the same bubble | openapi, `sdk/`, `apps/embed` |
| 12 | E34 and D31 gain the clause that the model sees real values unless the team turns the setting on; D36 (`roles-and-permissions.md:612`) needs no change | `roles-and-permissions.md:541`, `:607` |

Run traces and the model call log never hold the typed message, so they need no rule here.

## Where this meets the record numbers page

| Meeting point | Rule |
|---|---|
| `message-view.tsx` | The record numbers page (`design/cases/record-numbers-and-masking.md`) changes the wording of a hidden value in `AssistantMessage` (`:169`); this changes `UserMessage` (`:45-113`). Same file, different components; whichever merges second takes the other's lines |
| Hidden-value wording and `masked-values.ts` | Shared. `UserMessage` has no wording helper today, so a non-sender would read a raw token; rule 9 sends it through the helper that page changes, and this design adds no wording of its own for hidden values. The sender's two notes are fixed sentences |
| E34 in `roles-and-permissions.md:541` | Both pages edit this row, and rule 12 adds a clause to it. Whichever merges second rebases onto the other's text |
| The masker | This reads `ops_pii.mask`. It waits for the CRM custom field fix (pull request 711) and the change for more kinds of personal value only to inherit their rules; it does not edit them |
| Account and record ids | Whether a record number reads as typed is that page's decision; this design uses whatever `mask` returns |

## Tests, failure modes first

Six tests, each red before its change and run through the real routes. The new use case takes the next free id in the
agents area when it is written; `uc-058` (another person's chat stays private) is unchanged, because it runs with
`chatThreadsOwnerOnly` on.

| # | Layer | Given, when, then | Revert to see it fail |
|---|---|---|---|
| T1 | api | Given `chatThreadsOwnerOnly` off and a sender who typed an account number, when a second reader reads the thread, reattaches to the run, replays the run id, reads the thread state, the thread list and a search over threads, then each answer, title, list preview and search row holds the mask token and none holds the number | the masking in `as_read`, in the three routes and in the title, preview and search row |
| T2 | api | Given the same message and a plain one, when the sender reads the thread live and after a reload, then the account message reads as typed with `maskedFromOthers: true` and `maskedFromAi` as the setting says, and the plain message has no flag | the changed-text check on the flag |
| T3 | api | Given the setting off, when a scripted model at the edge answers a turn, the next turn, a regenerate and a memory extraction, then each sees the typed text | the rule that off means typed |
| T4 | api | Given a member without `settings.manage` and one with it, when each turns the setting on, then the first is refused with 403 and the second succeeds with an audit entry; after that the model input, history, regenerate and memory extraction hold the token, the sender still reads the typed text, and memories saved earlier are unchanged | the cell check, the kernel and memory masking |
| T5 | api | Given an agent with `redactPii` off, when the setting is off and then on, then everyone reads the text as typed, no flag is set and the model input is as typed | the `redactPii` guard on the flag and the kernel mask |
| T6 | ui | Given the real services, when the sender and a second reader open the thread at 1440 and 390 in the console and the embed, with the setting off and then on, then the sender sees the number and the note for that setting, and the second reader sees the helper's wording and no bracket token | the note, or the helper in `UserMessage` |

## Not in this card

Masking of ids and record numbers (the record numbers page), new kinds of personal value, and masking what tools return to
the AI.
