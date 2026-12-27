# Answer from your documents

Status: current.

If branch staff ask questions whose answers sit in manuals nobody can search quickly (the ATM limit, who opens a night
deposit bag, which form a payoff needs), this guide shows you how to put a manual into a knowledge base and get answers
that name the page they came from. It takes about ten minutes and you won't need an engineer. The steps run end to end
in the console, the CLI and both SDKs.

You upload the manual once, and from then on an agent answers from it. Each answer cites the document, the section and
the version it quoted, so a reviewer can check it against the page. Without a knowledge base, each question goes to
whoever happens to remember, and two people can give two different answers.

## The plan

<!-- site: steps -->
1. **Make a knowledge base** for one subject, such as branch procedures.
2. **Add the manual**, and write a page for any rule that isn't written down anywhere yet.
3. **Ask it** with **Test** and read the passage it returns.
4. **Check it against the manual**, which opens beside the text read from the file.
5. **Give it to an agent**, so your staff get the same cited answer in chat.

## Before you start

| You need | Why |
|---|---|
| The Builder role in your team | Builders make knowledge bases |
| A document with a text layer, without a password: Markdown, Word, a text PDF | A locked file or a scan with no readable text cannot be read |

## Try it in the console

<!-- site: steps -->
1. **Make the base.** Open **Knowledge bases**, press **New knowledge base**, give it a name such as Branch procedures, pick
   **Fewer, safer answers**, and press **Create knowledge base**. You land on the base's page.
2. **Add the manual.** Press **Add data source**, pick **Files** and upload a Markdown, Word or text-PDF manual (to follow the ATM
   question, use one that states the daily ATM limit). Once it is read, the **Documents** tab shows it as **Indexed**. If a file can't be read, the tab shows the reason instead, such as that a file is locked with a password or that some pages have no text.
3. **Write a page.** If a rule isn't written down in any document, press **Add data source**, pick **Typed text** and type the rule in, then press **Add page**. The page is indexed straight away.
4. **Ask it.** Press **Test** on the base's page and ask "What is the daily ATM withdrawal limit?". You get back an answer the base writes
   from the manual, citing the passages by number, and below it the passages with their section, version and page. If no
   model can write the answer, the passages come back with the reason. If you name a service the manual never mentions,
   such as "the clinic scheduling service", the sheet says the passages did not support an answer. It then shows the
   base's no-answer message.
5. **Check the manual.** On the base's **Documents** tab, open the manual. The original sits beside the text read from
   the file. Turn the pages, and choose a paragraph to highlight its lines on the page
   ([Open a document beside its text](../knowledge.md#open-a-document-beside-its-text)). If a card appears above the
   original, it names what the document is and the claims it makes, each with its page. If there is no card, the line
   above the original says why ([Read a document card](../knowledge.md#read-a-document-card)).
6. **Give it to an agent.** On an agent's page, add the base under **Knowledge** and publish. When your staff ask the agent
   in chat, it answers from the base and cites the section each answer came from. To check a citation, press it, then
   press the button in the popover. The button reads **Open at passage** followed by the passage number, or **Open at p.3**
   when the citation names only a page. [Open a cited passage](../knowledge.md#open-a-cited-passage) has the details.

![The test sheet answering from the branch manual, with the passage, its section and its page](https://opsai.chanl.ai/docs/usecases/knowledge/media/uc-096-playground-1440.png)

## From the CLI or SDK

```bash tab="CLI"
KB=$(opsai kb create "Branch procedures" --owner branch.ops@example.com --json | jq -r .id)
opsai kb add-file "$KB" ./branch-operations-manual.md
opsai kb add-text "$KB" --title "Night deposit" --text "A night deposit bag is opened by two tellers before 9 am."
opsai kb search "$KB" "What is the daily ATM withdrawal limit?"
opsai chat say --kb "$KB" -m "Who opens a night deposit bag?"
```

```python tab="Python"
from ops_ai import OpsAI

ops = OpsAI.from_login("builder")
kb = ops.knowledge.add_base("Branch procedures", owner="branch.ops@example.com")
ops.knowledge.add_page(kb["id"], "Night deposit", "A night deposit bag is opened by two tellers before 9 am.")
found = ops.knowledge.search({"kbIds": [kb["id"]], "question": "Who opens a night deposit bag?"})
print(found["passages"][0]["text"])
```

```ts tab="TypeScript"
import { OpsAI } from '@chanl-ai/ops-ai';

const ops = OpsAI.fromLogin('builder');
const kb = await ops.knowledge.addBase('Branch procedures', { owner: 'branch.ops@example.com' });
await ops.knowledge.addPage(kb.id, 'Night deposit', 'A night deposit bag is opened by two tellers before 9 am.');
const found = await ops.knowledge.search({ kbIds: [kb.id], question: 'Who opens a night deposit bag?' });
console.log(found.passages[0].text);
```

Expected: the first passage that comes back quotes the page you wrote, "A night deposit bag is opened by two tellers before 9 am."

## Expected result

You'll know it worked when three things are true. The manual shows as **Indexed** on the **Documents** tab. The test
sheet returns an answer with the passages it cites, each with its section, version and page. And an agent you gave the base to answers the same
question in chat, cites the same section, and opens the manual at that passage when you press the citation and then the
button in its popover. If the manual has no title of its own, the citation names it by its file name. When someone asks a question the base has no answer for, the agent
replies with the base's no-answer message instead of guessing.

## Without a knowledge base

Without a knowledge base, an agent answers from its instructions or from the model's general knowledge. There is no
page a reviewer can open to check what it said. So if the agent gets a limit or a form wrong, the answer can reach a
customer, and you have no source to trace the mistake back to.

## Document sources

| Source | Keeps itself current | Page |
|---|---|---|
| Files you upload | No. Upload a new version when the file changes | This guide |
| Pages you write | Saving the same title makes a new version | This guide |
| SharePoint and OneDrive | Yes, on a schedule, fetching only what changed | [SharePoint and OneDrive](../integrations/sharepoint.md) |
| Confluence | Yes, on a schedule | [Confluence](../integrations/confluence.md) |
| Salesforce Knowledge | Yes, daily | [Salesforce](../integrations/salesforce.md) |
| A website | Yes, from its sitemaps and links | [Website](../integrations/website.md) |

## Grounded answers

An agent searches only the knowledge bases you gave it, and every answer it gives carries a citation, so you can
always see where an answer came from.

<!-- site: sequence source caption="A question answered from the branch manual: the agent searches only its own bases and cites what it finds" -->
1. **Staff member → Agent**: Who opens a night deposit bag?
2. **Agent → Knowledge base**: Searches the bases the agent was given
   - A base the agent was not given is never searched.
3. **Knowledge base → Agent**: Returns the passage, its document, section and version
4. **Agent → Staff member**: Two tellers open it before 9 am, citing the manual's section
   - A question nothing answers gets the base's own no-answer message, set on its **Settings** tab.

## Limits

- On a base that gives back an answer, a reply that says the base does not hold the answer carries no citation, even
  when passages were found. A reply that answers and also names a gap keeps its citations.
- A file locked with a password is refused, and the document says so. Upload a copy saved without a password.
- When pages of a scan have no text that could be read, the document says how many and asks for a PDF with selectable text or the original document.
- A file whose pages are all pictures with no words (a floor plan) is indexed with a note that no text was found in its pictures. It is not a failure, and agents cannot cite it.
- To take one wrong document out of search without removing its source, open it from **Documents** and press **Delete**
  ([Delete one document](../knowledge.md#delete-one-document)).
- If an agent still cites a base you want to retire, Ops AI first names that agent, then asks you to type the base's
  name to confirm.

## Next

<!-- site: cards -->
- [Connect an app and use it in an agent](connect-an-app.md): Add Salesforce articles as a source.
- [Start the day from chat](chat-and-human-tasks.md): Where staff ask the agent.
