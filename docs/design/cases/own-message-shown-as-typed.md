# A person's own chat message shows what they typed; everyone else reads it hidden

Status: draft for review, revised after a design review. Today's behaviour was read from the code on develop at
e2129563c; no run was made, and nothing proposed here is built until its branch merges.

A person who types an account number into a chat sees their own words. A teammate who is allowed to open that
conversation reads the same number, because the typed text is kept as typed and served as kept. The team decided on
2026-12-15 that masking hides personal data from other staff and from logs while the sender's own bubble shows what they
typed, with a small note saying it was hidden. This page says what that takes and where the decision conflicts with the
masking rule already written down.

## Pitch

| | |
|---|---|
| Problem | A claims lead who is allowed to open a colleague's conversation reads the number the colleague typed; the sender has no sign that others will not |
| Journey | Maya types an account number. Her bubble shows it as typed, with "Hidden from other people and logs". Ravi, whose team lets him read Maya's conversations, sees that number hidden, worded the way every other hidden value is |
| Thinnest solution | Mask the message text when it is read by anyone but its sender, at read time; keep the typed text as it is for the sender and for the model; add the note to the sender's bubble |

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
| Logs | `ops_service_kit/logging.py:130` | Text is masked before it is written |

Consequences. The sender's bubble already shows what they typed, live and after a reload. On a team that lets people read
each other's conversations, the reader sees the typed value too, so the 2026-12-15 decision is not met for "other staff".
On a default team nobody else can open the thread, and the gap is limited to the replay routes above.

## The decision against the written rule

The decision says masking hides personal data "from the model, logs and other staff". E34 (dated 2026-10-19) and D31 say
the model sees real values, and the kernel is built that way: an agent that looks a customer up by the account number
typed in chat needs the value. The note on the sender's bubble has to be true, so the two cannot both stand.

| Option | The model reads | The note says | Cost |
|---|---|---|---|
| A (recommended) | The real value, as E34 and D31 say | "Hidden from other people and logs" | No contract change; the agent keeps working by typed account number |
| B | A masked value | "Hidden from other people, logs and the AI" | Reverses E34, D31 and the lines of `mcp-server.md` (:40, :293, :491) that say the same; an agent can no longer act on a typed number; the kernel masks its input and history |

Recommendation: A. It meets the decision for other staff and logs, which is where the exposure is, and leaves the model
contract alone. B needs the owner to say that an agent should not act on values people type.

## Proposed behaviour (option A)

| # | Rule | Where |
|---|---|---|
| 1 | Nothing is stored differently: the typed text stays in the run input, so the model, regenerate and edit-and-resend keep reading it as typed. This is not a migration | `chat.py:904`, `chat.py:887` |
| 2 | A reader other than the sender gets the message text masked (`ops_pii.mask`, read only) when the agent has `redactPii` on; the sender gets it as typed with `maskedFromOthers: true` | `as_read` in `chat_frames.py` |
| 3 | Run reattach and run-id replay mask the typed start frame the same way for a reader who is not the sender | `chat.py:1246` |
| 4 | The sender's bubble shows the note "Hidden from other people and logs" when `maskedFromOthers` is true | `UserMessage` in `message-view.tsx` |
| 5 | A reader other than the sender sees a masked value through the one wording helper every other hidden value uses, never a raw `[account]` token | `UserMessage`, `masked-values.ts` |
| 6 | An agent with `redactPii` off serves the text as typed, sets no flag and shows no note | `as_read` |
| 7 | `maskedFromOthers` is a field of the thread message in the API contract, the SDK and the embed app, which draws the same bubble | openapi, `sdk/`, `apps/embed` |

Run traces and the model call log never hold the typed message, so they need no rule here.

## Where this meets the record numbers page

| Meeting point | Rule |
|---|---|
| `message-view.tsx` | The record numbers page (`design/cases/record-numbers-and-masking.md`) changes the wording of a hidden value in `AssistantMessage` (`:169`); this changes `UserMessage` (`:45-113`). Same file, different components; whichever merges second takes the other's lines |
| Hidden-value wording and `masked-values.ts` | Shared. `UserMessage` has no wording helper today, so a non-sender would read a raw token; rule 5 sends it through the helper that page changes, and this design adds no wording of its own for hidden values. The sender's note is a fixed sentence |
| E34 in `roles-and-permissions.md:541` | Both pages edit this row. Whichever merges second rebases onto the other's text |
| The masker | This reads `ops_pii.mask`. It waits for the CRM custom field fix (pull request 711) and the change for more kinds of personal value only to inherit their rules; it does not edit them |
| Account and record ids | Whether a record number reads as typed is that page's decision; this design uses whatever `mask` returns |

## Tests, failure modes first

| # | Failure mode | Test |
|---|---|---|
| T1 | Another reader reads the sender's number | api, on a team with `chatThreadsOwnerOnly` off: the sender posts an account number; a second person who may read the thread gets it masked. Red today |
| T2 | The replay routes serve the typed text | api: run reattach and run-id replay as a second reader return it masked. Red today |
| T3 | The sender stops seeing what they typed | api: the thread read as the sender returns the number and `maskedFromOthers: true`, live and after a reload |
| T4 | The model loses the real value | agents-service unit: the next turn's history and a regenerate still hold the typed text |
| T5 | A team that turned `redactPii` off gets a note | api: no flag, no note |
| T6 | The note is missing, or another reader sees a raw token | ui use case, sender and second reader at 1440 and 390: sender sees the number and the note; the other person sees it hidden in words |

## Not in this card

Masking of ids and record numbers (the record numbers page), new kinds of personal value, and any change to what the model
reads (option B).

## Open question

Should the AI read the real values people type (option A, recommended) or masked ones (option B)? The 2026-12-15 card
decision and the 2026-10-19 rule in E34 disagree, and both are dated.
