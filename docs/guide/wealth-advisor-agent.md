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
| A second publisher on your team | They approve a publish that changes instructions or tools; see step 5 |
| Salesforce connected for your team, and your own Salesforce sign-in | A team admin adds the Salesforce app; each person signs in the first time a tool calls it |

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

4. **Add the client lookups.** On the **Tools** section, press **Add tools**, search for each tool by name and tick it:
   `salesforce_search`, `salesforce_query` and `salesforce_account_cases` from the Salesforce app,
   `search_portfolios` and `get_portfolio` from the Wealth Portfolios app, and `list_meetings`, `get_meeting` and
   `search_mail` from the Calendar and Mail app. Ticks stay while you search; nothing is added until you press **Add**
   at the bottom of the dialog. In the instructions, say which to call in what order: the day's
   meetings first, asking which one when there are several; then the client's latest email; then the account, its
   open cases and recent activity; then the portfolio's holdings and drift. Asked for a brief without a client, the
   draft checks the calendar and asks which meeting. Salesforce calls run
   under each person's own Salesforce sign-in, which the draft's test chat cannot use yet, so try the lookups in chat
   after step 5.

5. **Publish.** Press **Publish**, say what changed and send it for review. A change to instructions or tools waits
   for another publisher on the team to approve it; once they do, the published version is the one the team chats
   with, and later edits stay in the draft until the next publish. In chat, ask for a brief: the agent asks which
   meeting, then answers from the client's email, Salesforce, the portfolio and the guide, and cites the guide on the
   points that apply one of its rules.

## Watch each step

The videos are recorded by script from a story file; to record them again, see [Record demo videos](demo-videos.md).

![Create the agent from a description of the job](https://opsai.chanl.ai/docs/media/client-meeting-prep-1-create.mp4)

![Attach the advisory guide as the agent's knowledge](https://opsai.chanl.ai/docs/media/client-meeting-prep-2-knowledge.mp4)

![Ask the draft a question and check the source of its answer](https://opsai.chanl.ai/docs/media/client-meeting-prep-3-try.mp4)

![Add the calendar, mail, Salesforce and portfolio lookups, then see the draft ask which meeting](https://opsai.chanl.ai/docs/media/client-meeting-prep-4-tool.mp4)

![Publish the agent, have a second publisher approve it, then ask for a brief in chat](https://opsai.chanl.ai/docs/media/client-meeting-prep-5-publish.mp4)

The whole agent in one take: its instructions, the client lookups and the knowledge attached, then a brief asked for
in chat and answered from all of them.

![The whole agent in one take, asked for a meeting brief in chat](https://opsai.chanl.ai/docs/media/client-meeting-prep-6-whole-agent.mp4)

## Related

- [Build an agent](use-cases/build-an-agent.md) walks the same steps with SDK, command line and HTTP samples.
- [Answer from your documents](use-cases/answer-from-documents.md) covers knowledge bases in depth.
