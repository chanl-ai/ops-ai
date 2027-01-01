# ADR-0019 Words sent mid-reply are read before the next step

Status: accepted, decided 2026-12-28. Not in use: no reply takes words yet. Real models have not yet been shown to
follow words placed this way.

## Context

A chat takes one reply at a time. A person who sees the agent going the wrong way can stop it, or wait and send the
correction afterwards. Stopping loses the work in progress, and waiting lets the wrong work finish.

The harness builds each reply from the stored conversation, and one server at a time holds the conversation's lease. The
loop library calls a public hook, `BeforeModelCallEvent`, before every model call. The `thread_inbox` table already
stores input that arrives while a conversation is busy.

## Options

| Option | Good | Bad |
|---|---|---|
| A. Keep the words and send them as the next message | No change to the core | The correction arrives after the wrong work |
| B. Stop the reply and start again with the words added | Small change | Work is lost, and a change already made may be asked for again |
| C. Place the words before the next model call of the running reply | The agent changes course and keeps what it has done | One optional port in the kernel |

Chosen: C, with A as the other choice a person has on each message.

## Decision

### What a person gets

| Part | Rule |
|---|---|
| Choice | For each message the person picks: read at the next step, or send after this reply. Stop stays visible beside both |
| Place | The words go in as the person's own message, after the results of the last tool calls and before the next model call. A running tool is not cut off |
| Shown as read | Only after the AI has answered with them. Otherwise they stay unsent |
| Send after | When the reply finishes, the console sends the waiting words as one new message through the normal send route. After Stop, a failure or a closed browser they stay visible as waiting. No server job starts a reply |
| Take back | A person may take words back until they are placed |
| Approvals | Words do not join a reply that is paused for an approval, nor one that goes on after it: they wait until that reply ends and are sent after it. Words never count as an approval or a sign-in |
| Limits | At most 5 waiting messages for a conversation, each up to 8,000 characters. Added words give the reply no extra steps, and they are not taken when no step is left to act on them |

### Who may add words

| Part | Rule |
|---|---|
| Person | Only the signed-in person the reply runs for, by the same check as sending a message. Being able to read the conversation, or being an admin, gives no right to add |
| Not covered | A visitor of an embedded chat, an API key, a schedule, a workflow step, and the conversation of a helper agent |
| Checked again | Permission is rechecked when the words are taken. If denied, they are refused and the person is told; if unknown, they are held |
| Blocked topics | The words pass the same check as a new message, with the blocked topics of the skills loaded so far. Blocked words are refused and the person is told. If the check cannot run, they are not sent and keep waiting |

### How it is stored

| Part | Rule |
|---|---|
| Store first | The words are stored before anything else happens, and the send can be repeated safely |
| Queue | `thread_inbox` is only the queue. Words from a chat have their own kind and their own statuses, never `queued` or `delivered`. Channel delivery selects its own kind only, and the channel route does not accept the chat kind |
| Record | Taken words become the person's message in the conversation's event log, with their place, in the same transaction that marks them taken |
| Races | Storing takes the conversation's lock. Taking, marking, releasing and refusing check the lease generation in the same transaction. Taking and taking back are each one conditional update, so only one of them wins |
| No reply running | Words that arrive when no reply runs are answered as such, and the console sends them as a normal message |
| Another server takes over | It puts the recorded words back at their places and takes no new ones |
| Retry | A retry keeps the words that were read. Unread words wait |
| Deleted conversation | Its waiting words are never sent |
| Cannot be recorded | If the words or their place cannot be recorded or read back, the reply ends as failed with the code `unavailable`, which can be retried. No request is sent without them |

## Consequences

| Consequence | Detail |
|---|---|
| Core | One optional port in the kernel and one hook in the Strands driver. A turn without the port sends the requests it sends today |
| Instructions | A turn with the port has one more paragraph in its instructions, which tells the model that a message may arrive between its steps |
| Stored data | No migration. One new kind and its statuses in `thread_inbox`. A reply that took words and then pauses keeps each with a note, its id, in the saved pause. The note is never sent to a model, and pauses saved before it are read as before. It is reviewed and built, not in use. The release that reads the note may go out before the one that writes it |
| Contract | One new pair of routes for waiting messages, and one new stream event |
| Turning it on | One installation setting, off by default. It is switched on once every server runs the release: an older server does not know the new statuses and leaves the words waiting |
| Budget | The added words cost tokens from the conversation's budget, as any message does |

## Questions answered

| Question | Answer |
|---|---|
| What if we can't mark the words as used? | The reply ends as failed and can be retried. Going on without them would show the person an answer that ignored their words |
| What does a rerun see? | The same added words in the same places, nothing new |
| Who answers "may this person still use the agent"? | agents-service, through the port: yes, no or unknown. The kernel asks no service itself |

## Open

| Question | What it decides |
|---|---|
| Do the connected models follow words placed after tool results? | Whether this record is accepted. Checked on real models before any screen is built |
