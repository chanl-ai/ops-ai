# A person's own chat message shows what they typed; everyone else reads it hidden

Status: draft for review, revised after a design review and the decision below. Today's behaviour was read from the code
on develop at e2129563c; no run was made, and nothing proposed here is built until its branch merges.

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
| A reconnected or replayed run serves the typed start frame | `routers/chat.py:1246` | Run reattach and run-id replay carry the typed text, besides the thread read |
| The sender's bubble | `message-view.tsx:45-113` | Draws `message.content` as served, with no wording helper |
| A reply | `kernel.py:1440-1473` | With `redactPii` on, what a turn shows and returns is masked; "what the model reads, and the history a pause keeps, are not" |
| What the model reads | `roles-and-permissions.md` E34 and D31 | "`redactPii` masks what people see; it defaults on and the model sees real values" |
| Team masking settings | `policies.py:381`, `roles-and-permissions.md:377` | `aiStepsMaskPersonalData` is a per-team switch, on until a team sets false |
| Logs | `ops_service_kit/logging.py:130` | Text is masked before it is written |

Consequences. The sender's bubble already shows what they typed, live and after a reload. On a team that lets people read
each other's conversations, the reader sees the typed value too, so the 2026-12-15 decision is not met for "other staff".
On a default team nobody else can open the thread, and the gap is limited to the replay routes above.

## Decision

Decided 2026-12-18: whether the AI reads the typed value real or masked is a team setting. The default is real, which is
what E34 and D31 already say. Other staff and logs read the value hidden under either choice. The setting sits with the
team's other masking settings. This replaces the 2026-12-15 wording that the value is hidden from the AI, which holds only
for a team that turns the setting on.

| Team setting | The AI reads | Other staff and logs read | The sender's note says |
|---|---|---|---|
| Off (default) | The value as typed | Hidden | "Hidden from other people and logs" |
| On | The masked form | Hidden | "Hidden from other people, logs and the AI" |

A team that turns it on accepts that an agent can no longer act on a number typed in chat, such as looking up a customer by
account number, until the person gives it by another route.

## Proposed behaviour

| # | Rule | Where |
|---|---|---|
| 1 | Nothing is stored differently: the typed text stays in the run input, so regenerate, edit-and-resend and the sender's own read keep it as typed. This is not a migration | `chat.py:904`, `chat.py:887` |
| 2 | A reader other than the sender gets the message text masked (`ops_pii.mask`, read only) when the agent has `redactPii` on; the sender gets it as typed with `maskedFromOthers: true` and `maskedFromAi` set from the team setting | `as_read` in `chat_frames.py` |
| 3 | Run reattach and run-id replay mask the typed start frame the same way for a reader who is not the sender | `chat.py:1246` |
| 4 | The team setting is a per-team, live policy, off when a team sets nothing, so a team that never touches it keeps today's behaviour. The plan confirms the permission cell that changes it; the cell `chatThreadsOwnerOnly` uses is the candidate | `policies.py` beside `aiStepsMaskPersonalData`; one row beside it at `roles-and-permissions.md:377` |
| 5 | With the setting on, the chat route passes the turn a flag; the kernel masks the typed message and the user turns of the history before the model call, and nothing else. The run input is untouched, so rule 1 still holds | `chat.py` graph input, `run_turn` in `kernel.py` |
| 6 | The sender's bubble shows the note for the setting in force when `maskedFromOthers` is true | `UserMessage` in `message-view.tsx` |
| 7 | A reader other than the sender sees a masked value through the one wording helper every other hidden value uses, never a raw `[account]` token | `UserMessage`, `masked-values.ts` |
| 8 | An agent with `redactPii` off serves the text as typed to everyone, sets no flag, shows no note, and the setting has no effect | `as_read`, `run_turn` |
| 9 | `maskedFromOthers` and `maskedFromAi` are fields of the thread message in the API contract, the SDK and the embed app, which draws the same bubble | openapi, `sdk/`, `apps/embed` |
| 10 | E34 and D31 gain the clause that the model sees real values unless the team turns the setting on | `roles-and-permissions.md:541`, `:607` |

Run traces and the model call log never hold the typed message, so they need no rule here.

## Where this meets the record numbers page

| Meeting point | Rule |
|---|---|
| `message-view.tsx` | The record numbers page (`design/cases/record-numbers-and-masking.md`) changes the wording of a hidden value in `AssistantMessage` (`:169`); this changes `UserMessage` (`:45-113`). Same file, different components; whichever merges second takes the other's lines |
| Hidden-value wording and `masked-values.ts` | Shared. `UserMessage` has no wording helper today, so a non-sender would read a raw token; rule 7 sends it through the helper that page changes, and this design adds no wording of its own for hidden values. The sender's two notes are fixed sentences |
| E34 in `roles-and-permissions.md:541` | Both pages edit this row, and rule 10 adds a clause to it. Whichever merges second rebases onto the other's text |
| The masker | This reads `ops_pii.mask`. It waits for the CRM custom field fix (pull request 711) and the change for more kinds of personal value only to inherit their rules; it does not edit them |
| Account and record ids | Whether a record number reads as typed is that page's decision; this design uses whatever `mask` returns |

## Tests, failure modes first

| # | Failure mode | Test |
|---|---|---|
| T1 | Another reader reads the sender's number | api, on a team with `chatThreadsOwnerOnly` off: the sender posts an account number; a second person who may read the thread gets it masked. Red today |
| T2 | The replay routes serve the typed text | api: run reattach and run-id replay as a second reader return it masked. Red today |
| T3 | The sender stops seeing what they typed | api: the thread read as the sender returns the number, `maskedFromOthers: true` and the right `maskedFromAi`, live and after a reload |
| T4 | Setting off (default): the AI loses the real value | agents-service: with a scripted model at the edge, the turn's model input, the next turn's history and a regenerate hold the typed text |
| T5 | Setting on: the AI still reads the real value, or the sender loses theirs | same scripted model: its input holds the masked message and masked user turns, while the sender's read still returns the typed text with `maskedFromAi: true` |
| T6 | A team that turned `redactPii` off gets a flag, a note or masking | api: no flag, no note, the model input as typed, with the setting on and off |
| T7 | The note is missing, wrong for the setting, or another reader sees a raw token | ui use case, sender and second reader at 1440 and 390, setting off then on: the sender sees the number and the matching note; the other person sees it hidden in words |

## Not in this card

Masking of ids and record numbers (the record numbers page), new kinds of personal value, and masking what tools return to
the AI.
