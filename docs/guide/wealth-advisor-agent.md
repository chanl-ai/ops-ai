# Build a wealth advisor agent

Status: current. The videos were recorded on the console as it ships, with invented clients and data.

An adviser preparing for a client meeting gathers the same things every time: the firm's house view, the notes from
the last meeting and the client's current holdings. This guide builds a staff-only agent, Client Meeting Prep, that
gathers them in one answer. Firm-wide rules come from knowledge; facts about one client come from tools, so a client's
records never sit in a knowledge base. You write the agent, give it the advisory guide as knowledge, try it as a draft,
add the client lookups as tools and publish it so the team can chat with it. Each step has a short video of the console.

## Before you start

| You need | Where to get it |
|---|---|
| Ops AI running and you signed in | [Quickstart](quickstart.md), about ten minutes on one machine |
| The Builder role on your team | A team admin grants it ([Teams and access](teams-and-access.md)) |
| A second person with the Reviewer role | They approve the first publish; see step 5 |

## Steps

<!-- site: steps -->
1. **Create the agent.** Open **Agent Builder › Agents**, press **New agent** and describe the job: prepare an adviser
   for a client meeting, for staff only; ask which client and why first; take client facts only from tools and firm
   rules from the knowledge base.
   Accept or change each part the chat drafts, then press **Create agent**. The agent starts as a draft that only its
   builders can chat with.

2. **Add knowledge.** On the agent's **Knowledge** section, attach a knowledge base that holds the firm's house view
   and advisory guide. Keep it to content that applies to every client; notes about one client belong in the systems
   the tools read. The agent answers from these documents and names the document each answer came from.

3. **Try the draft.** Ask the draft a policy question in the test chat beside the editor, such as when to rebalance a
   Balanced portfolio and where excess cash goes first. Hover a source under the reply to see the passage it came from. Change the instructions and
   ask again until the answer reads the way an adviser needs it.

4. **Add the holdings tool.** On the **Tools** section, add the holdings lookup. The agent now looks up the client's
   holdings and compares them with the target mix before it writes the brief.

5. **Publish.** Press **Publish**, say what changed and send it for review. Once a reviewer approves, the published
   version is the one the team chats with; later edits stay in the draft until the next publish.

## Watch each step

![Create the agent from a description of the job](https://opsai.chanl.ai/docs/media/wealth-agent-create.mp4)

![Attach the advisory guide as the agent's knowledge](https://opsai.chanl.ai/docs/media/wealth-agent-knowledge.mp4)

![Ask the draft a question and check the source of its answer](https://opsai.chanl.ai/docs/media/wealth-agent-try.mp4)

![Add the holdings lookup and see the agent use it](https://opsai.chanl.ai/docs/media/wealth-agent-tool.mp4)

![Publish the agent so the team can chat with it](https://opsai.chanl.ai/docs/media/wealth-agent-publish.mp4)

The whole agent in one take: its instructions, the holdings tool and the knowledge attached, then a file added to the
test chat and a question answered from all of them.

![The whole agent in one take, tested with an attached file](https://opsai.chanl.ai/docs/media/wealth-agent-whole-agent.mp4)

## Related

- [Build an agent](use-cases/build-an-agent.md) walks the same steps with SDK, command line and HTTP samples.
- [Answer from your documents](use-cases/answer-from-documents.md) covers knowledge bases in depth.
