# A chat reply survives rare connection faults

Status: current. Id: `uc-1330`. Service: `agents-service`. Layers: ui.

Short title: A chat reply survives rare connection faults

## Story

As a person waiting on a long reply, I want the page to find that reply again whatever happens to its connection, and
to tell me in words when it cannot, so that I never send a question twice or lose one. The everyday side of the same
chat (its plan, Stop, a reload, a second tab, a short loss) is `uc-959`
([a test chat streams typed events and a turn can be stopped](a-test-chat-streams-typed-events.md)).

## People

| Person | Role | Does what |
|---|---|---|
| Maya Okafor | Branch member | Chats with the fraud assistant while her connection, her clock or the service misbehaves |

## In this example

In this example Maya asks the seeded fraud assistant (`ag_fraud`) "What can you help me with?". The scripted model holds
each reply for the seconds her message names ("(hold 60 seconds)"), and the browser or a relay plays the fault.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A person who leaves chat while the page is between two connections of a reply leaves no connection behind | ui | 1 | 1 |
| S2 | A person whose connection keeps dropping is told the answer stopped part-way, with nothing offered to send again | ui | 2 | 2 |
| S3 | A person sees a reply finish whole though the server closed its stream several times | ui | 3 | 3 |
| S4 | A person whose Stop failed is told, and can press Stop again | ui | 4 | 4 |
| S5 | A person whose reply says nothing for two minutes still sees it finish | ui | 5 | 5 |
| S6 | A person's Stop reaches the run that takes a reply over | ui | 6 | 6 |
| S7 | A person offered to send a message again knows it never arrived | ui | 7 | 7 |
| S8 | A person who sends again a message that did arrive sees its reply, and their question once | ui | 8 | 8 |
| S9 | A person who sends from a tab that did not know of a running reply sees that reply, and can send their message when it ends | ui | 9 | 9 |
| S10 | A person with the chat open sees a recovered reply arrive though it read as ended for a while | ui | 10 | 10 |
| S11 | A person who presses Retry on a message that did arrive sees the reply already written, not a second one | ui | 11 | 11 |
| S12 | A person is not told that a quiet reply failed while the server is still working on it | ui | 12 | 12 |
| S13 | A person who stopped a slow reply is offered Send once their next message will be taken | ui | 13 | 13 |
| S14 | A person whose stop is never confirmed is told so and can go on | ui | 14 | 14 |
| S15 | A person who asks to think harder gets one deeper reply though the connection drops | ui | 15 | 15 |
| S16 | A person who presses Stop while Retry looks up their message has nothing sent | ui | 16 | 16 |
| S17 | A person whose message was refused keeps it however the wait for the other reply ends | ui | 17 | 17 |
| S18 | A person's next reply is not closed by the late answer to an earlier Stop | ui | 18 | 18 |
| S19 | A person is not left on Stopping when the reply moves to a run stopped elsewhere | ui | 19 | 19 |
| S20 | A person told that no reply came in two minutes finds the reply with Retry | ui | 20 | 20 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL and OPA | `make db-up` |

## Steps and expected results

Each step has a window and a chat of its own, so they go on side by side.

| # | Step | Expected |
|---|---|---|
| 1 | Maya asks twice with a 60 second hold and reloads each time; the browser answers the follow (`GET /v1/threads/{id}/runs/{runId}/events?after=N&follow=true`) with a stream that closes with no frame. The first time the conversation read that comes next is held, she opens My connections from the sidebar, and the read is then answered. The second time the read is answered at once and she opens My connections within the one second pause after it, with later follows left unanswered | No follow request in the 5 seconds after the held read is answered; no follow request in the 3 seconds after she leaves during the pause, and none left open. A page that takes longer than the pause to leave says nothing about it, and the step asks again. Each reply is still running when checked |
| 2 | Maya asks with a 60 second hold and reloads; the browser fails every follow, as with the network gone | "Still working" shows; four follow requests in all (the first and three more) and none in the 5 seconds after; then "Still working" and Stop go and the reply reads "The answer stopped part-way" and that the connection dropped, with no Retry and nothing offering to send again. The reply is still running on the service |
| 3 | Maya asks with a 35 second hold and reloads; the browser answers the first follow with the frames the run has logged so far (`GET /v1/threads/{id}/runs/{runId}/events?after=0&follow=false`) and closes it, closes the next four with no frame, and lets later ones through. After the reply ends she reloads once more | The first follow asks `after=0` and each of the next five asks `after=` the last frame's `seq`; "Still working" stays through the five closes; the reply's text arrives once with no error. The reload after its end sends no follow |
| 4 | Maya asks with a 60 second hold, reloads, and presses Stop; the browser answers the first cancel with 500 and lets later ones through. She presses Stop again | "The reply could not be stopped. Try again." shows, the button reads "Stop" and can be pressed, and the line beside it reads "Still working"; the reply is still running and not stopping. After the second press the button reads "Stopping…" and the reply is stored as stopping; two cancels in all |
| 5 | Maya asks from another page with a 30 second hold and opens the conversation in a window whose clock the script controls; the browser leaves the window's first follow unanswered, and the clock is moved on 121 seconds | The window reads the conversation again and sends a second follow; the line still reads "Still working" and nothing offers to send again; the reply's text arrives once with no error |
| 6 | Maya asks for a wire hold with the model call held 30 seconds, reloads, and presses Stop. The browser stands in for a service whose process died: it answers that cancel itself, closes the first run's stream with no last frame, and has the conversation read name the reply under a second run, whose requests go to the run really writing it | One follow of each run, both from `after=0`; one cancel of each run; the button still reads "Stopping…" after the move; once the held call returns, the reply reads "Stopped." and is stored with `stopped: true` |
| 7 | In a new chat Maya types a question, the browser goes offline, and she presses Send; three seconds later it comes back, and she presses Retry | Offline, "The connection is lost. Waiting for it to come back…" and no Retry; once back, "The connection dropped before the message arrived. Send it again." with Retry, and the conversation holds no message. After Retry the reply arrives, the question shows once and is stored once |
| 8 | In a new chat Maya asks with a 35 second hold; the browser passes the message on, drops its connection, and answers the reads that follow, the one Retry makes included, as they were before the message. She presses Retry | The service answers Retry with 409 `run_active`; the page reads the conversation and shows "Still working"; the reply's text arrives once, and the question shows once and is stored once |
| 9 | Maya opens a new chat in a second tab, then asks in the first tab with a 30 second hold. The second tab still shows an empty chat; she sends another question there, and presses Retry when it is offered | The second tab's message is refused with 409 `run_active`; that tab reads the conversation once and shows the first question once, "Still working" and Stop. When the reply ends it reads "Another reply was being written when you sent it. Send it again."; after Retry both questions are stored and the second shows once |
| 10 | Maya asks with a 35 second hold and reloads; the browser leaves the running reply out of the conversation reads for a few seconds, as the service answers between a reply's process dying and another run taking it over | The question shows with no reply and Send is there; the page reads the conversation again by itself every five seconds, for at most 40 seconds; once it names the reply as running, "Still working" shows and the reply arrives whole with no further reload, the question once |
| 11 | In a new chat Maya asks a question; the browser passes it on, drops its connection, and answers the read that follows as it was before the message. She presses Retry once the reply has ended | "The connection dropped before the message arrived. Send it again." with Retry; after Retry the page reads the conversation and shows the reply: one message was sent, and the question is shown and stored once |
| 12 | In a window whose clock the script controls, Maya asks in a new chat with a 60 second hold; the clock is moved on 70 seconds three times, with a keep-alive of the server arriving in between | The page goes on waiting, with Stop and no Retry; the reply shows whole once; one message was sent, and the question is shown and stored once |
| 13 | Maya asks for a wire hold in a new chat with a 75 second hold, presses Stop, and sends another question once Send shows | "Stopping…" and no Send until the run has ended, then "Stopped." and Send within five seconds, without a reload; one cancel; the next question is answered |
| 14 | In a window whose clock the script controls, Maya asks with a 75 second hold and presses Stop; the browser answers the cancel itself, so the run goes on, and the clock is moved on past two and a half minutes. Then the run is really stopped, and she sends another question while it still waits for the model | "Stopping…" at first; then "The reply has not confirmed that it stopped. Reload the page to see how it ended." and Send, though keep-alives go on arriving. The question is refused with "The last reply is still ending.", and is offered with Retry once it has |
| 15 | Maya asks a question, then types "Think harder" twice. The first time the connection is cut two seconds into the reply and the first try to pick it up again fails; the second time it drops before the first word | No Retry either time; the page follows the reply to its end; one message sent each time, and the chat holds the question once with one reply |
| 16 | Maya's message is dropped before it arrives; she presses Retry, and Stop while the page reads the conversation | Nothing is sent; the message stays with Retry, which then sends it once |
| 17 | Maya sends a message while another page's reply is being written. Once the connection to that reply then drops for good, once her Stop on it is never confirmed | The message stays with Retry, under "The answer stopped part-way" or "Stop is not confirmed"; Retry sends it once the reply has ended |
| 18 | Maya presses Stop, the browser holds the cancel until that reply has ended and her next message is being answered, then answers it 409 | The next reply's stream stays open: no new follow request, Stop still shows, and the reply arrives whole |
| 19 | A page follows a reply; the browser then names another run in its place whose stop was pressed elsewhere, and the clock is moved on past two and a half minutes | "Stopping…", then "The reply has not confirmed that it stopped. Reload the page to see how it ended." and Send |
| 20 | The connection takes Maya's message and never answers; the clock is moved on two minutes, and she presses Retry while the reply is still being written | "No reply after 2 minutes. The agent may be busy; send it again.", then "Still working"; one message sent, the question and the reply shown once |
| Open | A reply whose process really died is taken over by another run | Step 6 has the browser stand in for it, and step 27 of `uc-959` kills the service with no worker beside it. The service's half is `services/agents-service/tests/api/test_chat_running_reply.py` and `tests/engine/test_chat_turns.py` |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| ui | `agents-service/scripts/test-uc-1330-ui.mjs` | written |

## Non-vacuous check

Step 1 fails while the page does not look, after the conversation read and after the pause, whether the person left: a
follow request comes about a second after the held read is answered, and the one opened as she leaves during the pause
stays open.

Steps 2 to 6 prove behaviour built before them. Each was seen red once with the line it names broken on purpose, step
3's last check and step 4's second press also before their fixes:

| Step | Fails while |
|---|---|
| 1, during the pause | The page does not look after the pause whether the person left: one follow comes and stays open |
| 2 | A dropped follow is tried without a limit: a fifth request comes and "Still working" stays |
| 3 | The browser saves a conversation it read mid-reply: the page reloaded after the end shows that copy first and sends a follow |
| 4 | The message that the stop failed covers the Stop button: the second press reaches no cancel |
| 5 | A silent follow is left open: one follow and no read |
| 6 | A Stop already pressed is not asked of the run that takes the reply over: one cancel, and the reply ends unstopped |

Steps 7 to 12 failed before their fixes. In step 7 the page offered Retry while still offline. In step 8 the refused
Retry left the error on the page with the question shown twice. In step 9 the second tab kept the refusal and showed no
reply and no Stop until a reload. In step 10 the page showed the question alone until a reload. In step 11 Retry sent the
message again at once: two messages were stored and two replies written. In step 12 the page read "No reply after 2
minutes" with Retry while the reply ran.

Step 13 fails while the page lets go of the reply 15 seconds after Stop. Steps 14 to 19 failed before their fixes: in
step 14 the page read "Stopping…" for as long as the run went on; in step 15 it offered Retry both times, and Retry had a
second reply written; in step 16 the message was sent after Stop; in step 17 the message and its Retry were gone; in step
18 the page closed the next reply's stream and opened a follow; in step 19 "Stopping…" stayed. Step 20 fails while Retry
sends the message without reading the conversation first.
