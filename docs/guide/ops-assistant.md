# Chat and channels

Status: current. Rows marked planned are designed and not built.

If your staff ask the same questions all day, such as which customers have a dispute open, what the branch cash limit is or who owns a case, this page shows how they can ask in plain words in a chat instead of opening three systems and copying the result across. It also shows how other systems can reach the same agents without a person passing the request along.

## Chats and channels

A chat is a conversation with one of your team's agents or with the team's Ops Assistant. The assistant looks things up
in your team's apps and replies with what it read. A channel is the route by which that conversation, or a workflow
run, arrives.

## From question to action

<!-- site: steps -->
1. **Ask.** Open **Chat** and type your question the way you would say it out loud.
2. **Check the answer and its sources.** The reply streams in, along with the passages and tool results it drew on.
3. **Approve any change.** When the answer needs a change in an app, the assistant reads the change back to you and
   makes it only after you choose **Save**.
4. **Connect other channels.** Point a mailbox, the HTTP API or a due date at the same agent, so work can start without
   anyone typing.

## Ask your first question

Open **Chat** in the console and ask a question. You can also ask from the command line:

```bash
opsai chat say -m "Which customers have a card dispute open?"
opsai chat say --agent "Branch policy" --test -m "What is the daily cash limit at a branch?"
opsai chat say --thread <thread-id> -m "And who owns the first one?"
```

The reply streams in with its sources, and the command prints a link to the same conversation in the console. Because
the assistant acts as you, it can reach only what your own sign-in allows.

## Request sources

| Channel | What comes in | Status |
|---|---|---|
| The console's chat | People chatting with the team's agents and the Ops Assistant | built |
| A chat on your own pages | The same chat in an iframe on an intranet page ([Chat on your own pages](../console/embedding-the-chat.md)) | built; the installer does not run it yet |
| A team mailbox | Emails that start a workflow, read once each, over IMAP, Gmail or Microsoft 365; replies go from the mailbox's address | built |
| The HTTP API | Other systems starting a run or an agent with a team API key | built |
| MCP | AI assistants calling the team's tools | partial: the team's address lists read tools, and a link can add writes that wait for a person. Calls are test runs. Off until the `mcp_gateway` feature flag is on |
| A due time | A run that starts when a date passes | built. A workflow also runs on a repeating schedule ([Schedule a workflow](schedule-a-workflow.md)); an agent itself has only a one-time run, by the API or the Python SDK |
| A webhook from another system | A signed incoming request that starts a run | planned |

## In a chat

### Checklists for longer requests

When a request needs several lookups, more than one app, or a change, the assistant shows a short checklist above the
answer. It ticks off each step as it finishes it.

### Sign in to an app

If a step needs an app you have not connected yet, the assistant pauses at that step and shows a **Connect** card. Press
it and sign in, and the chat picks up again at the same step, so you do not need to retype anything.

### Think harder

When a reply needed a plan or several lookups, it offers **Think harder**. Pressing it answers the same question again
using the deeper model. You get the same result by writing "think harder" in a message, either on its own or alongside
your question.

### Approve a change to an app

Before the assistant changes anything in an app, it reads the change back to you, and it makes the change only after you
choose **Save**. Until you do, nothing in the app has changed.

### Retry a failed reply

If a reply stops because of a temporary problem, such as a busy model or an app that could not be reached, the failed
reply shows a **Retry** button. When you press it, the reply runs again from the step that failed. Answers the model
already gave are reused, and a change already made in an app is not made a second time, so you are not charged again
for those calls. The conversation shows your question once, and the new reply replaces the failed one.

**Retry** appears only on the latest reply. It does not appear when the same failure would happen again, for example
when a key was refused. A reply that came after you approved a change, or after you agreed to go on past a spent budget,
cannot be resumed from the failed step. For those, **Retry** asks your question again from the start, and every model
call is made and charged again. If you press **Retry** and a newer message has been sent in the meantime, it is refused
with a message saying why, and the failed reply stays as it was.

One more case is charged again. If the agent read the same thing from an app twice within five minutes, on your own
sign-in and in the same process, the model call after that second read is made and charged again.

You retry a reply in the console. The command line has no chat retry, and the SDKs reach it only through their raw
operation `threads_messages_retry`, which is `POST /v1/threads/{thread_id}/messages/{message_id}/retry`.

### Follow-up questions

- For 5 minutes, a chat reuses what it has already read from an app with your own sign-in, so follow-up questions are
  answered faster. It does not reuse a read made on the team's account, because the team's account may see different
  records from the ones you can see. The reply tells you when it used an earlier read. Saving a change to that app
  clears the reused reads, so the next lookup reads the app afresh.
- Under a reply, short suggestion chips offer likely next questions. Press one to ask it.
- The assistant may suggest things to remember, but it asks you first. It does not store a memory without asking.

### Files you attach

When you attach a file in a chat, it is read once and the assistant receives its full text, up to about 24,000
characters for that turn. This works for scanned pages, partly scanned pages, images of text and filled-in forms,
including the typed values in a form's fields. Scans are read by OCR, so a long scan can take a moment before the
assistant answers. If a file is longer than the limit, or could not be read, the reply tells you so in plain words.

To attach a whole folder, press **Attach** in the chat box and then **Choose a folder**, or drop the folder on the
dashed box above that button. Every file the chat takes goes in, those in subfolders too. One line says how many files
were left out and why, and it opens to their names. Choosing the same folder again adds nothing twice. If the
connection drops during the upload, **Retry** sends the files that did not arrive.

**Attach** takes up to 50 files for one message unless your administrator set another number. Files already attached
count. From a bigger folder the first files by name are added and the others are named, so you can choose those files for your next
message. The limit of 24,000 characters is for all files of the turn together: with many or long files, the assistant
receives the text of the first ones and only the names of the rest, and the reply names the files it could not read in
full.

You can attach a file you uploaded or one a teammate shared in the team's files. You cannot attach a file that
belongs to a knowledge base unless your role holds **knowledge.view**, the permission a knowledge search needs. The
chat refuses a knowledge file you name on a new message. If one was attached earlier in the thread, the agent is told it
could not read it. A Chat user can always open the files they attached themselves
([Who opens a file](teams-and-access.md#who-opens-a-file)).

### Choose the knowledge a chat searches

If your role holds **knowledge.view**, the chat's header shows an **Add knowledge** button (**Knowledge** once a
knowledge base is chosen). It opens the bases the agent was given, and the bases you tick are the ones the next answer
searches.

If your role does not hold **knowledge.view**, such as a Chat user, the button is not there. The chat searches the
bases its agent holds, and you cannot choose among them or see which ones they are. Their ids and names are left out of
the chat, its settings, its filters, its run details and its events, although the agent still searches them.

A request that names a knowledge base is refused with the message that your role cannot view knowledge bases, so a
person without the permission cannot steer which bases the chat searches. A request that names none is allowed. A chat
opened from an [embedded widget](../console/embedding-the-chat.md) with a public key is not checked this way, because
the widget's own key decides what it may use.

### Roles that cannot chat

A person whose role cannot chat can still read their earlier conversations, but a new message from them is refused.

### No matching source

If no knowledge passage matched your question, the reply still keeps its lists and paragraphs, and a note appears under
it: "No knowledge passage matched this question." The reply is often a complete answer anyway, such as a question back
to you or a plan.

The assistant states facts about your organisation (policies, processes, timelines, fees, products, teams, customers)
only when your knowledge or a tool result in the chat supports them. When neither does, it tells you it does not have
that information and suggests what it can do instead.

If a reply that draws on knowledge is missing its source numbers, the chat adds them, and it never replaces a correct
answer with "nothing found". A reply that answers and also names a gap keeps its source numbers. A reply that says the
knowledge does not hold the answer shows no source numbers, whatever the base's settings. If
the base has its own no-answer message, the chat says that message in full. Any other reply that says the knowledge
cannot answer is shortened to what is missing.

### Choose apps and accounts

- A chat uses the apps your team has turned on. You can use the **Connectors** button in the chat box to leave an app
  out of a chat, either before you start or partway through.
- The button shows the icons of the apps in use, up to four and then a count. The list stays open while you tick and
  untick apps, and each row shows the app's icon. If an app needs your sign-in, its row has a **Connect** button.
- If you have two accounts for the same app connected and neither is the default, the assistant asks which one to use.
  The one you pick becomes the default for any call that does not name an account.
- If your team has turned an app off, you see a card with **Ask an admin**.

You manage your sign-ins on **My connections** ([Apps](apps.md#your-own-sign-ins)).

## Expected result

A member of staff asks a question in the console, and the reply streams in with its sources, drawing only on what that
person's own sign-in allows. Any change to an app waits until they choose **Save**. Meanwhile a mailbox, the HTTP API or
a due date can start the same agent without anyone typing.

## Without chat and channels

Without a chat, each question becomes a ticket for a person who then opens the same three systems. Without channels,
every system that needs an answer ends up with its own copy of the agent, and over time those copies drift apart.

## Next

<!-- site: cards -->
- **[Agents](agents.md)**: Build the agent people chat with.
- **[Knowledge](knowledge.md)**: The sources a reply cites.
- **[Human tasks and approvals](human-tasks.md)**: What happens when a chat asks to change something.
