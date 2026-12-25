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

In the console the call's card reads the run (`GET /v1/runs/{id}`) with the reader's own rights and shows its state from
then on (`lib/chat-run.ts`, `useChatRun`): its status, what a paused run waits for with a link to the task when that is a
person, a stuck run's reason, and the run's own result once it has ended. It reads only while the tab is in view, less
often the longer the card is open (in fixed steps, so drawing the card again does not restart its timer), and stops when the run ends or after an hour. When a later read fails the card keeps
the last state and says it could not check again. A reader who may not open the run sees that, with the state it had when
the reply ended.

A call whose run is queued, running or stopped part-way does not itself finish the plan step or the skill step that made
it. The step stays the one being worked (a plan draws it as running, not as failed or waiting for the person), and it
keeps the call: the plan in its part's `hint.heldBy`, the skill in its record's `running.held`, each a `HeldCall` (the
call's id, its tool and its answer, which names the run). Another call that works in the same step still finishes it,
and so does a call whose run is paused.

The next message reads that run again before its first model step (`WorkflowRunner.earlier`, `TurnRequest.earlier_runs`,
`kernel._read_earlier`), and the step follows the run, never the words of the reply:

| The run now | The plan step | The skill step | The workflow's tool |
|---|---|---|---|
| Still queued, running or stopped part-way | Stays being worked; an answer that makes no call closes nothing | Stays the current step | Refused whatever the input, with the reason; no second run starts |
| Finished | Done, the next step being worked; an answer that reads nothing leaves the rest open | Passes on the run's result, as its call's result would have (rule and judge checks included) | Offered again where a step calls it |
| Failed or cancelled | Failed with "its run failed"; the plan stays open | Fails as a failed call does (one attempt used) | Offered again, so the step can be tried again |
| Cannot be read (deleted, another team's) | Worked again as any step | No longer waits | Offered again |

The model is told each such run's state in its instructions, with the result once there is one. This holds over any
number of messages: a reply that made no call carries the held call on.

Within one reply, while a run holds a skill step its workflow is not offered again, and a further call of it with other
inputs is refused. The same call with the same inputs is answered from the first one. After an approval, or when a step
runs again after a review, a call with other inputs can start another run. A workflow called outside a plan step or a
skill step is not held: a later message can start it again.

## Rules

| Rule | Why |
|---|---|
| Only published workflows, only when granted | An unpublished, paused or deleted workflow is not offered, and a call to one is refused with the registry's reason |
| The child's key is the tool call's key | A turn retried after a crash finds the same child instead of starting a second one |
| The child is its own thread | Its leases, fencing, approval tokens, SLA timers and decide path are unchanged; the parent holds a reference, not its state |
| No result is invented for a paused child | The parent turn reports the handle; the outcome arrives through the child's own thread |
| A gated write inside a workflow's agent step is a review | The step stops at an `approval` review of that exact call (the agent wrapper's payload), shown in Cases and Reviews; decide resumes the agent and the step continues to its targets. A parent agent gets the review handle |
| A chat turn starts a workflow as its person | The turn's person must hold `workflows.run` in the workflow's team, at the offer and again at the start (`child_runs.py`, `TURN_PERSON`) |
| A turn with no person acts as its agent, in its own team | One rule for workflows and for agents asked as tools (`child_runs.refused_with_no_person`). A scheduled or otherwise unattended run reaches what its thread's team owns and what no team owns; another team's is refused `other_team`. A chat turn whose person is not known (resumed after a decision) reaches nothing, `person_required`. Both teams are the server's: the thread's from its starter's token, the target's from its registry |
| The graph layer does not import the API | The tool reaches the API through a `WorkflowRunner` port on `GraphDeps`, implemented in the agents service |

## Open

Telling the parent conversation when a paused child later finishes (a follow-up message, or an event on the
team stream) is not built; today the person reads the child in Cases, or a runner workflow's state on the call's card.
