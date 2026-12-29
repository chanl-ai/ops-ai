# Workflows as agent tools

Status: in code 2026-10-11 (child threads, agent-step reviews); uc-020 in progress. How an agent in a
conversation starts a published workflow and gets its result, so a person can chat with the workflows. Parent
page: [runtime.md](runtime.md).

## The shape

| Step | What happens |
|---|---|
| Offer | An agent whose tool list names `workflow:<id>` is offered a tool `workflow__<id>` while that registry workflow is published. Its input schema is the definition's input, the email its nodes read (`sender`, `subject`, `body`, `attachments`) |
| Call | The kernel calls it like any tool. Its access class is `workflow`, which the kernel does not gate: the workflow's own review steps are the gate |
| Start | The call finds or creates a child thread on the workflow's graph, keyed by the tool call's idempotency key, with `parent_thread_id` set to the agent's thread and the parent run id in the child's metadata. It runs under the child's own lease, pinned to the published version |
| Finish | A child that ends returns its final status and outputs as the tool result, and the agent answers from it in the same turn |
| Pause | A child that stops at a review returns a handle (`threadId`, `status: waiting_review`). The agent's turn ends with that answer; the child's review appears in Cases and Reviews and is decided there like any workflow review |

## A workflow on the runner

A v2 workflow runs on the workflow runner's queue, so a call to it answers with a run (`runId`), not a child thread. The
call waits up to 30 seconds (`child_runs.ENGINE_WAIT_SECONDS`) for the run to end or pause, and then returns the run's
state. A turn nobody is in (a workflow's agent step, a schedule) waits three times as long (`child_runs.wait_seconds`):
no card shows its run and no next message reads it. A run that has not ended is a call that worked, with no result and no error. A workflow that ends inside the wait
gives its result in the reply; a longer one gives it on the call's card. The whole reply has 120 seconds and makes its
calls one after the other, so two calls that each wait in full leave it 60 seconds to answer.

| The run | The call's `status` | What else it carries |
|---|---|---|
| Queued or running | `queued`, `running` | A `note`, first in the output: do not start it again, it was still going with no result when the call returned, and it may have ended since |
| Paused at a review | `waiting_review` | `reviewId`, `waitingFor: person` and the note |
| Paused for anything else | `waiting` | `waitingFor` (`time`, `runs` for runs it started, `event`, or `person` for an account to connect) and the note |
| Stopped part-way | `stuck` | A note that someone can retry it |
| Finished | `finished` | `outcome` |
| Failed or cancelled | `failed`, `cancelled` | `error`; the call is a failed call |

In the console the call's card reads the run (`GET /v1/runs/{id}?inChat=true`) with the reader's own rights. Its values are
masked when the chat's agent masks personal data or the run's team does; the run's own page follows the team's setting
alone. The card shows the run's state from then on (`lib/chat-run.ts`, `useChatRun`): its status, what a paused run waits for with a link to the task when that is a
person, a stuck run's reason, and the run's own result once it has ended. It reads only while the tab is in view, less
often the longer the card is open (in fixed steps, so drawing the card again does not restart its timer), and stops when the run ends or after an hour. When a later read fails the card keeps
the last state and says it could not check again. A reader who may not open the run sees that, with the state it had when
the reply ended.

A run that has not ended (queued, running, stopped part-way, or waiting for a set time, for runs it started or for
something outside) does not finish the plan step or the skill step whose call started it. A run that waits for a person
does: it is answered in Human Tasks. Another call that works in the same step does not finish it either: a plan step is
done when every run it started has ended.

### Where a chat keeps its runs

On the run's own row, written in the same statement that creates the run, so no way a reply can end (an approval, a
refusal, a question, Stop, the time limit) loses it:

| Column of `engine_runs` | Holds |
|---|---|
| `chat_id` | The main conversation's thread, also when a helper agent on its own thread makes the call; null for a run no chat started, and for every run from before the columns existed |
| `chat_step` | The id of one attempt at a skill step, when a skill step made the call (the kernel tells the tool's owner through `ports.stepping`), else null. An opaque id, compared whole |

`RunStore.of_chat(chat, since, ids)` reads a chat's runs for its next reply: those not ended, those that ended since the
message before was sent (or since the reply that paused), and those a plan step names. `ChildRuns.of_chat` gives them to
the turn as they stand now (`TurnRequest.earlier_runs`), for a new message and for a reply that goes on after a
decision. The plan and the skill only point to runs: a plan row carries `runIds` in its part's data, redrawn as soon as
the call answers, and the skill record keeps the id of its present attempt (`RunningSkill.attempt_id`), which is matched
with `chat_step`.

The reply says so too, before the wait: as soon as the run exists, the thread's event log gets the call a second time,
still running, with its `runId`, and the plan's step with the run (`KernelPorts.told`). A reply whose service was killed
while it waited never writes the call's end, and its card and plan still follow the run. A reader replaces a call by its
id: `tool_start` may come twice for one call.

The attempt's id is new each time the record changes and leaves the skill on a step that starts a workflow: another
start of the skill, another customer, a step tried again or gone back to. So a run passes or fails only the attempt it
belongs to, once. An agent the conversation is handed to in the same reply names its own attempts. The id is on the
record before the call is made, so a reply that fails after the run was written still knows it. A step whose call meets
an open run with the same input takes that run over (`RunStore.set_chat_step`, inside the transaction that found it); a
call no skill step makes leaves the run as it is.

| Known limit | Effect |
|---|---|
| A workflow whose input does not name what it is about (the customer) | The next request with the same input is answered with the run still open for the first |
| A helper agent's step whose run the main chat's step takes over | The helper's step no longer passes on that run |

Rollback: an older build does not start on this schema, so restore the database with the image. If the migration is
taken down by hand instead, an older build cannot read a chat that ever stored `attemptId`, nor a chat list page that
holds one.

| The runs of the step being worked, when the turn begins | The plan step | The skill step |
|---|---|---|
| One still goes | Stays being worked (drawn running, with who is asked to approve when the reply stops for an approval); an answer closes nothing | Stays the current step |
| All finished, or waiting for a person | Done, the next step being worked; an answer that reads nothing leaves the rest open | Passes on the run's result, as its call's result would have (rule and judge checks included), once |
| One failed or was cancelled | Failed with "its run failed" or "its run was cancelled", and it stays so for that reply; the plan stays open | Fails as a failed call does (one attempt used), once |
| One can no longer be read (deleted, another team's) | As a run that failed | Not waited on |

The model is told each run's state in its instructions, with the result once there is one. A run that waits for a person
is told as not ended, waiting for a person in Human Tasks, though it holds no step.

### The same call

The same call is the same chat, the same workflow (any version) and the same input once the trigger's schema has typed
it, while that run has not ended. It is answered with that run and starts nothing, in the same reply, in a later
message, after a decision, in a reply made again and from a helper agent of the same chat. Once the run has ended, or
was cancelled, the same call starts a new run. Other inputs start another run, except from a skill step whose own run,
made by the same attempt, is still open: that call is refused ("Not run: ..."), one attempt holding one run at a time;
within one reply the kernel refuses it before it reaches the workflow. A call refused while the
attempt's run goes on uses up no attempt: the step still waits for its run.

Two guards make this hold. The run's key is the tool call's key, so a turn replayed after a crash meets the run it made.
And the check for a same call and the write of the new run are one short transaction that first takes the row lock of
the main chat's thread (`EngineTransactions.holding_thread`, the store's `locked` helper on both databases), so two same
calls at one moment give one run. The wait for the run starts after that transaction has committed. The other writers
that lock a thread row (`GraphStore.merge_meta` with `lock`: the stop flag, routing, who asked, a parent's children)
lock that one row and nothing after it, so the order is always the thread, then the engine's rows.

A call the reply's time limit cuts off while it waits is stored as started, with its run, not as a call that never
ran: the workflow's owner tells the kernel the run exists before it starts waiting (`ports.started`).

A workflow called from a thread that is no chat (a schedule, a workflow's agent step) remembers no chat: every call
there starts its own run, as before. Version 1 workflows (child threads) are not covered by this.

### What the person may not run

A workflow the agent holds but the turn's person may not run is not offered to that turn. The turn tells the model so
(`ChildRuns.withheld`, `TurnRequest.withheld`, the heading "Not available to this person"), so its answer names the
reason and does not claim the workflow does not exist. The sentence names the workflow, with no workflow or team id. A chat
on an embedded page is told nothing of it: its visitor is not told what the agent could do for somebody else.

## Rules

| Rule | Why |
|---|---|
| Only published workflows, only when granted | An unpublished, paused or deleted workflow is not offered, and a call to one is refused with the registry's reason |
| The child's key is the tool call's key | A turn retried after a crash finds the same child instead of starting a second one. After a hand-over the key names the agent too, so two agents of one reply that ask for different inputs each get their own run ([the same call](#the-same-call) is one run) |
| The child is a test or live as the chat that started it | A test chat's workflow uses the app's test account when it has one, and a real chat's never does. The kind is stored with the child, so it is the same after a review, a timer or a restart (`api/run_kind.py`) |
| The child is its own thread | Its leases, fencing, approval tokens, SLA timers and decide path are unchanged; the parent holds a reference, not its state |
| No result is invented for a paused child | The parent turn reports the handle; the outcome arrives through the child's own thread |
| A gated write inside a workflow's agent step is a review | The step stops at an `approval` review of that exact call (the agent wrapper's payload), shown in Cases and Reviews; decide resumes the agent and the step continues to its targets. A parent agent gets the review handle |
| A chat turn starts a workflow as its person | The turn's person must hold `workflows.run` in the workflow's team, at the offer and again at the start (`child_runs.py`, `TURN_PERSON`) |
| A turn with no person acts as its agent, in its own team | One rule for workflows and for agents asked as tools (`child_runs.refused_with_no_person`). A scheduled or otherwise unattended run reaches what its thread's team owns and what no team owns; another team's is refused `other_team`. A chat turn whose person is not known (resumed after a decision) reaches nothing, `person_required`. Both teams are the server's: the thread's from its starter's token, the target's from its registry |
| The graph layer does not import the API | The tool reaches the API through a `WorkflowRunner` port on `GraphDeps`, implemented in the agents service |

## Open

Telling the parent conversation when a paused child later finishes (a follow-up message, or an event on the
team stream) is not built; today the person reads the child in Cases, or a runner workflow's state on the call's card.

A version 1 workflow paused at a review can still be started a second time by the same call in a later reply: its
child thread is found by the tool call's key alone.
