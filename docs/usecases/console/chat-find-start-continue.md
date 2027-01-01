# A banker finds, starts and continues chats

Status: current. Id: `uc-087`. Service: `console`. Layers: ui.

James chats with an agent the way he uses ChatGPT: he starts a chat from the chat home, regenerates an answer, stops a
slow reply, types the next message while a reply runs, retries a refused send, scrolls his chats column and finds an old chat by what he asked. The list's search and
paging run on the server (`GET /chat/threads` with `search` and `cursor`). Design: [chat](../../console/chat.md).

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL :5477 and OPA :8181 | `make db-up` |
| Free use-case ports | the runner picks free ports and a database of its own |

The script starts platform-service and the agents service on the scripted model; no model key is needed. A slow or
refused reply is made in the browser by holding or refusing the request, so neither the console nor a service has a
test-only branch; step 10's reply is a real one the scripted model takes 10 seconds over.

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | James opens Chat with no chats and opens the folded chats column (Show chats) | The column says "No chats yet. Ask something to start one." |
| 2 | He types a first message on the chat home and sends it | A thread starts with that message and is answered; the chats column has closed |
| 3 | Regenerate | The answer is replaced: still one answer, with a new id |
| 4 | Send while the request is held; Tab from the message box to Stop and press Space; ask once more and click Stop | Stop and "Thinking…" show; each time Stop cancels the run once it starts; the question is stored with a stopped reply, Send comes back and the message box has the focus |
| 5 | Send while the server refuses with 503 | "Your message wasn't sent" with the reason; Retry sends it |
| 6 | 33 more chats; search "saskatchewan" | Only the oldest chat, past the first page, is found by its question; its title does not hold the word |
| 7 | Clear the search, scroll to the end of the column | 30 chats, then the next page as the end comes into view, all of them, none twice |
| 8 | The list request fails | "Couldn't load chats. Try again" on a button; pressing it loads the list |
| 9 | He opens `/chat` and an open conversation at 1440 and at 390 wide, with the read of his teams held | The frame the console draws while it waits is as tall as the chat page that replaces it, within 2 px, in all four cases |
| 10 | In the open conversation he asks a question whose reply takes 10 seconds, types the next message while it runs and presses Enter; once the reply has ended he presses Enter again | The first Enter does nothing: Stop stays, the reply is stored whole and the typed message stays in the box; the second sends it, and it is answered once |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| ui | `console/scripts/test-uc-087-ui.mjs` | passing |

## Non-vacuous check

Step 6: the matching chat is the oldest, so it is not among the 30 rows loaded when the search runs, and its title
stops before the word. A column that filtered its loaded rows in the browser finds nothing; an API that searched titles
only finds nothing. Removing the question clause from `matching_ids` (chat_threads.py) fails the same case in
`tests/api/test_chat_list_and_overrides.py`.

Step 9: both heights are read in the same browser at the same viewport, the frame while the teams read is held and the
chat layout once its height has held for half a second after the release, and the step prints each case's two heights. Held, the frame stays up; a console that
gives a chat route the table page skeleton draws a frame of another height, and the step fails naming both. A hold that
matches no request, or no frame on screen, also fails: a cell is never skipped.

Step 10: Enter is pressed while Stop is on screen. A message box whose Enter presses the button beside it stops the
reply, so Stop goes, and the step fails.
