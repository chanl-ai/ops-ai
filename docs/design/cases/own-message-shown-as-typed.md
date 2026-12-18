# A person's own chat message shows what they typed; everyone else reads it hidden

Status: draft for review. Today's behaviour was read from the code on develop at e2129563c; no run was made, and nothing
proposed here is built until its branch merges.

A person who types an account number into a chat sees their own words. Today every other person who may open that
conversation sees the same number, because the message is stored as typed and served as stored. The team decided on
2026-12-15 that masking hides personal data from other staff and from logs while the sender's own bubble shows what they
typed, with a small note saying it was hidden. This page says what that takes and where the decision conflicts with the
masking rule already written down.

## Pitch

| | |
|---|---|
| Problem | A claims lead who opens a colleague's conversation reads the number the colleague typed; the sender has no sign that others will not |
| Journey | Maya types "my account is 4417 1234 5678 9010". Her bubble shows it as typed, with "Hidden from other people and logs". Ravi opens the same conversation and reads "my account is (account number hidden)" |
| Thinnest solution | Mask the message text when it is read by anyone but its sender; keep what was typed for the sender and for the model; add the note to the sender's bubble |

## Today

| What | Where | Behaviour |
|---|---|---|
| A message is stored as typed | `routers/chat.py:897` | `content=question`; no masking at write |
| A thread is served as stored to every reader who may open it | `routers/chat.py:522-548`, `chat_frames.py:78-92` | `as_read` shapes approval cards and Ops cards; it does not touch a message's text |
| The sender's bubble | `message-view.tsx:45-111` | Draws `message.content` as served |
| A reply | `kernel.py:1440-1473` | With `redactPii` on, what a turn shows and returns is masked; "what the model reads, and the history a pause keeps, are not" |
| What the model reads | `roles-and-permissions.md` E34 and D31 | "`redactPii` masks what people see; it defaults on and the model sees real values" |
| Logs | `ops_service_kit/logging.py:130` | Text is masked before it is written |

Two consequences. The sender's bubble already shows what they typed, live and after a reload. A teammate who may read
the conversation reads the typed value too, so the 2026-12-15 decision is not met for "other staff".

## The decision against the written rule

The decision says masking hides personal data "from the model, logs and other staff". E34 and D31 say the model sees real
values, and the kernel is built that way: an agent that looks a customer up by the account number typed in chat needs the
value. The note on the sender's bubble has to be true, so the two cannot both stand.

| Option | The model reads | The note says | Cost |
|---|---|---|---|
| A (recommended) | The real value, as E34 and D31 say | "Hidden from other people and logs" | No contract change; the agent keeps working by typed account number |
| B | A masked value | "Hidden from other people, logs and the AI" | Reverses E34 and D31; an agent can no longer act on a typed number; the kernel masks its input and history |

Recommendation: A. It meets the decision for other staff and logs, which is where the exposure is, and leaves the model
contract alone. B needs the owner to say that an agent should not act on values people type.

## Proposed behaviour (option A)

| # | Rule | Where |
|---|---|---|
| 1 | At write, the stored message keeps the text as typed in `typed` and the masked text in `content`, only when masking changed something | chat route; masker is `ops_pii.mask`, read only, so this does not change `packages/ops_pii` |
| 2 | A reader other than the sender gets `content`; the sender gets `typed` as `content`, with `maskedFromOthers: true` | `as_read` in `chat_frames.py` |
| 3 | The model's history on later turns uses `typed`, as it uses the real value today | `history_entry` |
| 4 | The sender's bubble shows the note "Hidden from other people and logs" when `maskedFromOthers` is true | `UserMessage` in `message-view.tsx` |
| 5 | An agent with `redactPii` off stores `content` as typed, sets no flag and shows no note | chat route |
| 6 | Edit and resend starts from what the sender typed | `UserMessage` draft |
| 7 | Run traces and the call log read `content`, never `typed` | `run_trace.py`, `run_story.py` |

Storage: `typed` sits in the message record the thread already keeps, so the raw value is stored where it is stored
today, once, and is served to one reader. Whether the message record is a JSON column or has its own columns decides if
this is a migration; the plan confirms it before any code.

## Where this meets the record numbers page

| Meeting point | Rule |
|---|---|
| `message-view.tsx` | The record numbers page (`design/cases/record-numbers-and-masking.md`) changes the wording of a hidden value in `AssistantMessage` (`:169`); this changes `UserMessage` (`:45-111`). Same file, different components; whichever merges second takes the other's lines |
| Hidden-value wording and `masked-values.ts` | Not shared: the note here is a fixed sentence and calls no token word |
| The masker | This reads `ops_pii.mask`. It waits for the CRM custom field fix (pull request 711) and the change for more kinds of personal value only to inherit their rules; it does not edit them |
| Account and record ids | Whether a record number reads as typed is that page's decision; this design uses whatever `mask` returns |

## Tests, failure modes first

| # | Failure mode | Test |
|---|---|---|
| T1 | Another reader of the thread reads the sender's number | api: the sender posts a message with an account number; a second person who may read the thread gets it masked. Red today |
| T2 | The sender stops seeing what they typed | api: the same thread read as the sender returns the number and `maskedFromOthers: true`, live and after a reload |
| T3 | The model loses the real value on a later turn | agents-service unit: the second turn's history holds the typed text |
| T4 | A team that turned `redactPii` off gets a note | api: no flag, no note |
| T5 | The trace shows the raw value | api: run trace for the turn holds the masked text |
| T6 | The note is missing or wrong on screen | ui use case, admin and member at 1440 and 390: sender sees the number and the note; the other person sees it hidden |

## Not in this card

Masking of ids and record numbers (the record numbers page), new kinds of personal value, and any change to what the model reads
(option B).

## Open question

Does the owner want the model to stop reading values people type (option B)? The recommendation is no.
