# A test chat streams typed events and a turn can be stopped

Status: current. Id: `uc-959`. Service: `agents-service`. Layers: api, sdk, ui. Design id: uc-agents-5.

Short title: A test chat streams typed events and a turn can be stopped

## Story

As a developer reading a thread's stream, I want each event's data described in the API, and a way to stop a turn
that is still running, so that my reader knows what a plan looks like and a person can stop a reply they no longer
want. As a person waiting on a long reply, I want it to finish in front of me after I reload the page or come back to
it, so that I do not ask again.

## People

| Person | Role | Does what |
|---|---|---|
| Maya Okafor | Branch member | Asks the fraud assistant to hold a wire, then chats |
| Nadia Petrov | Branch member | Tries to stop a turn in Maya's chat |

## In this example

In this example Maya asks the fraud assistant to hold wire W-48213. The automatic loop plans before any write, so
the stream carries a plan event, which is checked against the schema in the agents API description. It assumes the
scripted model and the seeded fraud assistant (`ag_fraud`).

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A developer reads a plan event that matches the schema the API describes | api | 1-2 | 2 |
| S2 | A person cannot stop a turn that already ended | api | 3 | 3 |
| S3 | A teammate cannot stop a turn in a chat they cannot read | api | 4 | 4 |
| S4 | A chat screen knows which run to stop from the turn's first frame | api | 5 | 5 |
| S5 | A person sees the turn's plan, each step with its state, after a reload too | ui | 6 | 6 |
| S6 | A person opens the steps of a helper the agent asked | ui | 7 | 7 |
| S7 | A person sees where the conversation was handed to another agent, and whose reply follows | ui | 8 | 8 |
| S8 | A person stops a running turn: one cancel, the reply stopped, no tool step after it | ui | 9 | 9 |
| S9 | A person reloads during a slow reply and sees the same reply finish | ui | 11 | 11 |
| S10 | A person stops a reply after reloading the page | ui | 12 | 12 |
| S11 | A person leaves chat during a reply, comes back, and sees it finish | ui | 13 | 13 |
| S12 | A person's Stop on a reloaded page still stops the reply when the server refuses the first cancel | ui | 14 | 14 |
| S13 | A person who leaves chat while the page is between two connections of a reply leaves no connection behind | ui | 15 | 15 |
| S14 | A person whose connection keeps dropping is told the answer stopped part-way, with nothing offered to send again | ui | 16 | 16 |
| S15 | A person sees a reply finish whole though the server closed its stream several times | ui | 17 | 17 |
| S16 | A person with the conversation open in two tabs sees the reply finish in both | ui | 18 | 18 |
| S17 | A person whose Stop failed is told, and can press Stop again | ui | 19 | 19 |
| S18 | A person who reloads after pressing Stop sees the reply is stopping | ui | 20 | 20 |
| S19 | A person whose reply says nothing for two minutes still sees it finish | ui | 21 | 21 |
| S20 | A person's Stop reaches the run that takes a reply over | ui | 22 | 22 |
| S21 | A person whose connection drops during the reply they asked for sees it finish once the connection is back | ui | 23 | 23 |
| S22 | A person offered to send a message again knows it never arrived | ui | 24 | 24 |
| S23 | A person who sends again a message that did arrive sees its reply, and their question once | ui | 25 | 25 |
| S24 | A person who sends from a tab that did not know of a running reply sees that reply, and can send their message when it ends | ui | 26 | 26 |
| S25 | A person whose reply was cut off by a service restart can use the chat again | ui | 27 | 27 |
| S26 | A person with the chat open sees a recovered reply arrive though it read as ended for a while | ui | 28 | 28 |
| S27 | A person who presses Retry on a message that did arrive sees the reply already written, not a second one | ui | 29 | 29 |
| S28 | A person is not told that a quiet reply failed while the server is still working on it | ui | 30 | 30 |
| S29 | A person who stopped a slow reply is offered Send once their next message will be taken | ui | 31 | 31 |
| S30 | A person whose stop is never confirmed is told so and can go on | ui | 32 | 32 |
| S31 | A person whose next message is refused at once keeps its text and can send it again | ui | 33 | 33 |
| S32 | A person who asks to think harder gets one deeper reply though the connection drops | ui | 34 | 34 |
| S33 | A person who presses Stop while Retry looks up their message has nothing sent | ui | 35 | 35 |
| S34 | A person whose message was refused keeps it however the wait for the other reply ends | ui | 36 | 36 |
| S35 | A person's next reply is not closed by the late answer to an earlier Stop | ui | 37 | 37 |
| S36 | A person is not left on Stopping when the reply moves to a run stopped elsewhere | ui | 38 | 38 |
| S37 | A person told that no reply came in two minutes finds the reply with Retry | ui | 39 | 39 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL and OPA | `make db-up` |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Maya starts a thread on `agent:ag_fraud` and streams "Hold wire W-48213 please" through `POST /v1/threads/{id}/runs/stream` | A `plan` event whose envelope matches the `plan` member of the stream's declared union in `openapi.json`; `seq` counts 0, 1, 2 and so on |
| 2 | The same plan event with its `steps` removed is checked against that member | Refused: the schema requires the steps |
| 3 | Maya posts `POST /v1/threads/{id}/runs/{runId}/cancel` on the run, which stopped for a review | 409 `run_finished` |
| 4 | Nadia posts the same cancel | 404: she cannot read Maya's thread |
| 5 | Maya sends "Hello" in a chat | The `start` frame carries `runId` |
| 6 | Maya opens a chat on the fraud assistant in the console and sends "Hold wire W-48213 please", then reloads | The reply shows the plan, each step with its state (Done, In progress, Not started), before and after the reload |
| 7 | Maya sends a message that makes the team's default agent ask the disputes agent, then follows "See Card Dispute Resolver's steps" | The helper block links to `/chat/{thread}/runs/{run}`, and that page shows the helper's run. A reader who may not view the helper sees why instead; its trace answers 404 (`test_team_default_agent.py`, helper steps test) |
| 8 | The branch agent becomes a swarm that may hand to the disputes agent; Maya sends a hand-over | A divider reads "Handed over to Card Dispute Resolver · it answers from here", and the reply after it is credited to that agent |
| 9 | Maya sends a wire hold whose model call is held 8 seconds ("(hold 8 seconds)" in the message holds the scripted model), and presses Stop twice | Within a second of the first press the button reads "Stopping…" and is disabled; one `POST /v1/threads/{id}/runs/{runId}/cancel`; the reply reads "Stopped." and is stored with `stopped: true` and no tool call |
| 10 | Her reply drops after its second frame; she picks it up from that frame's `seq` | Each later frame arrives once, in order, ending at `done` |
| 11 | Maya asks "What can you help me with?" with the model call held 30 seconds, and reloads the page while it runs | "Still working" shows; then the reply's text arrives once and "Still working" goes, with no further reload, no error and one message sent |
| 12 | Maya asks for the wire hold again with the model call held 30 seconds, reloads, and presses Stop | One `POST /v1/threads/{id}/runs/{runId}/cancel`; once the held call returns, the reply reads "Stopped." and is stored with `stopped: true` |
| 13 | Maya asks again with a 30 second hold, opens My connections from the sidebar, and goes back | "Still working" shows; then the reply's text arrives once, with one message sent |
| 14 | Maya asks for the wire hold again with the model call held 30 seconds, reloads, and presses Stop; the browser answers the first cancel with 409 `run_finished`, as the service does when the run named is no longer the one writing the reply, and lets later ones through | The button still reads "Stopping…" after the refusal; a second `POST /v1/threads/{id}/runs/{runId}/cancel` goes out for the run the conversation names as running; the reply reads "Stopped." and is stored with `stopped: true` |
| 15 | Maya asks twice more with a 60 second hold and reloads each time; the browser answers the follow (`GET /v1/threads/{id}/runs/{runId}/events?after=N&follow=true`) with a stream that closes with no frame. The first time the conversation read that comes next is held, she opens My connections from the sidebar, and the read is then answered. The second time the read is answered at once and she opens My connections within the one second pause after it, with later follows left unanswered | No follow request in the 5 seconds after the held read is answered; no follow request in the 3 seconds after she leaves during the pause, and none left open. A page that takes longer than the pause to leave says nothing about it, and the step asks again. Each reply is still running when checked |
| 16 | Maya asks again with a 40 second hold and reloads; the browser fails every follow, as with the network gone | "Still working" shows; four follow requests in all (the first and three more) and none in the 5 seconds after; then "Still working" and Stop go and the reply reads "The answer stopped part-way" and that the connection dropped, with no Retry and nothing offering to send again. The reply is still running on the service |
| 17 | Maya asks again with a 40 second hold and reloads; the browser answers the first follow with the frames the run has logged so far (`GET /v1/threads/{id}/runs/{runId}/events?after=0&follow=false`) and closes it, closes the next four with no frame, and lets later ones through. After the reply ends she reloads once more | The first follow asks `after=0` and each of the next five asks `after=` the last frame's `seq`; "Still working" stays through the five closes; the reply's text arrives once with no error. The reload after its end sends no follow |
| 18 | Maya asks, then asks again with a 40 second hold; while it runs she opens the conversation in a second tab, and in the first tab rates the earlier answer "Good answer", which reads the conversation again | The second tab shows "Still working", sends one follow from `after=0` and no `POST` to a run; the first tab sends no follow though the conversation it read names the reply as running; both tabs show the reply's text once per answer, with no error; two messages sent |
| 19 | Maya asks again with a 40 second hold, reloads, and presses Stop; the browser answers the first cancel with 500 and lets later ones through. She presses Stop again | "The reply could not be stopped. Try again." shows, the button reads "Stop" and can be pressed, and the line beside it reads "Still working"; the reply is still running and not stopping. After the second press the button reads "Stopping…" and the reply is stored as stopping; two cancels in all |
| 20 | Maya asks for the wire hold again with the model call held 45 seconds, reloads, presses Stop, and reloads again while the held model call keeps the reply running | The cancel answers 200 and the conversation names the reply `running` and `stopping`. After the reload the line beside the button reads "Stopping…" and the button is disabled, with the reply still running; no second cancel in the next 3 seconds; the reply reads "Stopped." and is stored with `stopped: true` |
| 21 | Maya asks again with a 40 second hold and opens the conversation in a second window whose clock the script controls; the browser leaves that window's first follow unanswered, and the clock is moved on 121 seconds | The window reads the conversation again and sends a second follow; the line still reads "Still working" and nothing offers to send again; the reply's text arrives once with no error |
| 22 | Maya asks for the wire hold again with the model call held 30 seconds, reloads, and presses Stop. The browser stands in for a service whose process died: it answers that cancel itself, closes the first run's stream with no last frame, and has the conversation read name the reply under a second run, whose requests go to the run really writing it | One follow of each run, both from `after=0`; one cancel of each run; the button still reads "Stopping…" after the move; once the held call returns, the reply reads "Stopped." and is stored with `stopped: true` |
| 23 | Maya asks again with a 50 second hold; while the reply runs its connection is cut and the browser goes offline, and it comes back four seconds after the page noticed; then the same again for nine seconds under the joined reply | Offline, the page reads "The connection is lost. Waiting for it to come back…" with no Retry; once back, one read of the conversation, then "Still working"; the second time "Connection lost" stands beside Stop, nothing says the answer stopped, and "Still working" returns; the reply's text arrives once; the question shows once and one message was sent |
| 24 | In a new chat Maya types a question, the browser goes offline, and she presses Send; three seconds later it comes back, and she presses Retry | Offline, the same words and no Retry; once back, "The connection dropped before the message arrived. Send it again." with Retry, and the conversation holds no message. After Retry the reply arrives, the question shows once and is stored once |
| 25 | In a new chat Maya asks with a 40 second hold; the browser passes the message on, drops its connection, and answers the reads that follow, the one Retry makes included, as they were before the message. She presses Retry | The service answers Retry with 409 `run_active`; the page reads the conversation and shows "Still working"; the reply's text arrives once, and the question shows once and is stored once |
| 26 | Maya opens a new chat in a second tab, then asks in the first tab with a 40 second hold. The second tab still shows an empty chat; she sends another question there, and presses Retry when it is offered | The second tab's message is refused with 409 `run_active`; that tab reads the conversation once and shows the first question once, "Still working" and Stop. When the reply ends it reads "Another reply was being written when you sent it. Send it again."; after Retry both questions are stored and the second shows once |
| 27 | Maya asks again with a 60 second hold; the agents service is killed while the reply runs and started again 20 seconds later, past the reply's 15 second lease, with no worker to take the reply over. She reloads the page and sends another question | The page reads "The reply stopped before anything of it was written. Send it again." with Retry, the question shows once, and there is no "Still working" and no Stop, before or after the reload; the conversation names no reply as running; the next question is answered. A stop asked of the dead reply answers 200 `stopping`, kept for a run that recovers it, and 409 `run_finished` once the next question was sent |
| 28 | Maya asks again with a 50 second hold and reloads; the browser leaves the running reply out of the conversation reads for a few seconds, as the service answers between a reply's process dying and another run taking it over | The question shows with no reply and Send is there; the page reads the conversation again by itself every five seconds, for at most 40 seconds; once it names the reply as running, "Still working" shows and the reply arrives whole with no further reload, the question once |
| 29 | In a new chat Maya asks a question; the browser passes it on, drops its connection, and answers the read that follows as it was before the message. She presses Retry once the reply has ended | "The connection dropped before the message arrived. Send it again." with Retry; after Retry the page reads the conversation and shows the reply: one message was sent, and the question is shown and stored once |
| 30 | In a second window whose clock the script controls, Maya asks in a new chat with a 75 second hold; the clock is moved on 70 seconds three times, with a keep-alive of the server arriving in between | The page goes on waiting, with Stop and no Retry; the reply shows whole once; one message was sent, and the question is shown and stored once |
| 31 | Maya asks for the wire hold in a new chat with a 75 second hold, presses Stop, and sends another question once Send shows | "Stopping…" and no Send until the run has ended, then "Stopped." and Send within five seconds, without a reload; one cancel; the next question is answered |
| 32 | In a window whose clock the script controls, Maya asks with a 90 second hold and presses Stop; the browser answers the cancel itself, so the run goes on, and the clock is moved on past two and a half minutes. Then the run is really stopped, and she sends another question while it still waits for the model | "Stopping…" at first; then "The reply has not confirmed that it stopped. Reload the page to see how it ended." and Send, though keep-alives go on arriving. The question is refused with "The last reply is still ending.", and is offered with Retry once it has |
| 33 | Maya sends another question as soon as a reply has ended; the browser holds back the page's read of the conversation and refuses the question with 429 | "Too many messages. Wait a moment." with Retry, which stay once the read is answered; Retry sends the question |
| 34 | Maya asks a question, then types "Think harder" twice. The first time the connection is cut two seconds into the reply and the first try to pick it up again fails; the second time it drops before the first word | No Retry either time; the page follows the reply to its end; one message sent each time, and the chat holds the question once with one reply |
| 35 | Maya's message is dropped before it arrives; she presses Retry, and Stop while the page reads the conversation | Nothing is sent; the message stays with Retry, which then sends it once |
| 36 | Maya sends a message while another page's reply is being written. Once the connection to that reply then drops for good, once her Stop on it is never confirmed | The message stays with Retry, under "The answer stopped part-way" or "Stop is not confirmed"; Retry sends it once the reply has ended |
| 37 | Maya presses Stop, the browser holds the cancel until that reply has ended and her next message is being answered, then answers it 409 | The next reply's stream stays open: no new follow request, Stop still shows, and the reply arrives whole |
| 38 | A page follows a reply; the browser then names another run in its place whose stop was pressed elsewhere, and the clock is moved on past two and a half minutes | "Stopping…", then "The reply has not confirmed that it stopped. Reload the page to see how it ended." and Send |
| 39 | The connection takes Maya's message and never answers; the clock is moved on two minutes, and she presses Retry while the reply is still being written | "No reply after 2 minutes. The agent may be busy; send it again.", then "Still working"; one message sent, the question and the reply shown once |
| Open | A message sent while a rejoined reply runs keeps its own turn | No step: the composer offers only Stop while a reply runs, so nothing can be sent from the screen then |
| Open | A reply whose process really died is taken over by another run | Step 22 has the browser stand in for it, and step 27 kills the service with no worker beside it. The service's half is `services/agents-service/tests/api/test_chat_running_reply.py` and `tests/engine/test_chat_turns.py` |
| Open | A turn held at a tool call is stopped and starts no further call | Covered by `services/agents-service/tests/engine/test_turn_stop.py`: no public route holds a scripted call open |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `agents-service/scripts/test-uc-959-api.py` | written |
| ui | `agents-service/scripts/test-uc-959-ui.mjs` | written |

## Non-vacuous check

Step 2 fails if the plan event's data is declared as an open object. Before the stream union was declared, step 1
failed with `declared: False`. Step 9 fails while Stop only closes the browser's stream: no cancel is sent, and the
server goes on to the tool call. Steps 11 to 13 fail while the page rejoins a reply only after a dropped connection:
the reloaded page shows no "Still working" and the reply appears only after another reload. Step 14 fails while the
page reads every 409 on a cancel as "the reply ended": one cancel is sent, "Stopping…" goes and the reply runs to its
end unstopped. Step 15 fails while the page does not look, after the conversation read and after the pause, whether
the person left: a follow request comes about a second after the held read is answered, and the one opened as she
leaves during the pause stays open.

Steps 16 to 22 prove behaviour built before them. Each was seen red once with the line it names broken on purpose, step
17's last check and step 19's second press also before their fixes:

| Step | Fails while |
|---|---|
| 15, during the pause | The page does not look after the pause whether the person left: one follow comes and stays open |
| 16 | A dropped follow is tried without a limit: a fifth request comes and "Still working" stays |
| 17 | The browser saves a conversation it read mid-reply: the page reloaded after the end shows that copy first and sends a follow |
| 18 | A page follows a reply it is already streaming: the first tab sends a follow after it reads the conversation |
| 19 | The message that the stop failed covers the Stop button: the second press reaches no cancel |
| 20 | The page ignores `stopping` on the reply it joins: the line reads "Still working" and Stop can be pressed |
| 21 | A silent follow is left open: one follow and no read |
| 22 | A Stop already pressed is not asked of the run that takes the reply over: one cancel, and the reply ends unstopped |

Steps 23 to 30 failed before their fixes. In step 23 the page offered Retry as soon as its stream broke and never looked
at the conversation again; with that alone fixed, the second loss ended in "The answer stopped part-way". In step 24 it
offered Retry while still offline. In step 25 the refused Retry left the error on the page with the question shown
twice. In step 26 the second tab kept the refusal and showed no reply and no Stop until a reload. In step 27 the dead
reply read as running for good, so the page offered only Stop. In step 28 the page showed the question alone until a
reload. In step 29 Retry sent the message again at once: two messages were stored and two replies written. In step 30
the page read "No reply after 2 minutes" with Retry while the reply ran. In step 32 the page read
"Stopping…" for as long as the run went on. Step 31
fails while the page lets go of the reply 15 seconds after Stop, and in step 33 the refused question and its Retry went.
Steps 34 to 38 failed before their fixes: in step 34 the page offered Retry both times, and Retry had a second reply
written; in step 35 the message was sent after Stop; in step 36 the message and its Retry were gone; in step 37 the page
closed the next reply's stream and opened a follow; in step 38 "Stopping…" stayed. Step 39 fails while Retry sends the
message without reading the conversation first.
