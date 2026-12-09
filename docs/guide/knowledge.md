# Knowledge

Status: current. Rows marked planned are designed and not built.

If your agents need to answer from your team's procedures, product sheets and handbooks, a knowledge base holds that content and keeps it in step with the place where it lives. The agent can then search it and name the page and section each answer came from. This page shows how to set one up, search it and keep it current.

A model only knows what it learned when it was trained, so an agent that answers from that memory can quote last year's cash limit with full confidence.

## Set up a knowledge base

<!-- site: steps -->
1. **Create a base** for one body of content, such as your branch policy or your claims wording.
2. **Add sources.** You can upload files, write pages, push items from another system, or read a website, SharePoint
   or Confluence.
3. **Search it** with **Test**, using a few real questions, and keep going until the passages it returns are the
   ones you expect.
4. **Give it to an agent.** The agent then answers from the base and cites the page each passage came from.

## Try it from the command line

You can create a base, add one written page and ask it a question with three commands. Sign in first with
`opsai login` ([Install the command line](install-cli.md)).

```bash
opsai kb create "Branch policy" --owner w.kamau@example.com
opsai kb add-text <kb-id> --title "Cash limits" --text "The daily cash withdrawal limit at a branch is 5,000."
opsai kb search <kb-id> "What is the daily cash withdrawal limit?"
```

`kb create` prints the id of the new base, which the other two commands take. The search prints the answer the base
writes from what it found, then the passages it used, each with its score. You can run the same search in the
console from the base's **Test** button under **Knowledge bases**.

To let an agent use the base, open the agent, add the base under **Knowledge** and publish the agent. From then on, its
answers cite the base.

## Keep answers current

```mermaid caption="How a knowledge base keeps answers current: sources are read and indexed, and an agent answers with a citation or says it has nothing"
flowchart TD
  A[Files, pages, websites] -->|Sync| B[Read, split, indexed]
  B --> C[Knowledge base]
  C --> D[Agent searches it]
  D -->|Found| E[Cited answer]
  D -->|Nothing| F[No-answer message]
```

Each source syncs on a schedule or whenever you ask it to, and an item that has not changed since the last sync is
skipped. Passages are indexed by meaning and by keywords together, and every search result shows which kind of search
found it.

Search by meaning needs an embedding model. A new install creates the alias for it when it starts, using the model
named in `OPS_PROVIDER_EMBEDDING_MODEL_ID`, or `text-embedding-3-small` on OpenAI, so its documents are embedded
without a setup step. On other providers, set the variable or no alias is created. Until the model answers, search uses
keywords alone, and the base's **Settings** tab says why under **Search uses keywords only**. See
[Set the embedding model](../deploy/install.md#set-the-embedding-model).

In the **Answers with sources** and **Fewer, safer answers** starting points, an answer without a citation is withheld by
default. An agent searches only the bases it has been given, unless its **All team knowledge bases** option is turned on. Each base belongs to a team, so
people and agents outside that team cannot search it.

## Read an answer and its passages

Bases started from **Answers with sources** or **Fewer, safer answers** write an answer from the passages they find and
cite those passages by number. In the **Test** sheet the answer appears under **Answer · written by this base**, and `opsai kb search` prints
it too. From code, the query route `POST /v1/knowledge-bases/{id}/query` returns it in `answer`, with the passages in
`chunks` and `citations`. If an answer cites nothing, the base shows its no-answer message instead.

When no model can write the answer, you get the passages on their own, and `answerSkipped` gives the reason. The
knowledge service may have no model service, the model may have taken too long, its answer may have been unreadable,
or it may not have answered at all. The **Test** sheet shows the same reason above the passages. A base that gives back
**Passages only** never writes an answer and returns passages alone.

Each passage in a search result names where it sits. `location` holds the page and section, such as `p. 3, Fees`, and
`chunkIndex` is the passage's place in the document's reading order, counted from 0. `pieceNumber` is the same
place counted from 1, which is the number the **Passages** tab shows, so a passage with `chunkIndex` 4 has `pieceNumber` 5
and is passage #5 there. Citations in a query answer, in chat and in an agent's **Test** panel carry `pieceNumber` too,
so a reader can find the cited passage without adding 1. A passage with no position has no `pieceNumber`, and neither
does a citation of a file attached in a chat or a message sent before this field existed. Your own app can use these fields to
open the document at the cited paragraph.

## Open a cited passage

If you want to check an answer against its source, press the citation in the chat. The popover names the section, page,
passage and version, and its button opens the document where the passage sits.

<!-- site: steps -->
1. **Press a citation marker** in the answer, or a document's name in the list of sources under the answer.
2. **Press the button in the popover.** It reads **Open at passage 5** when the citation names a passage, **Open at p.3**
   when it names only a page, and **Open document** otherwise.
3. **Read the marked passage.** The document opens on its **Passages** tab at the cited passage, marked **Cited passage**. If
   the passage is far down the list, press **Show earlier** to load the passages above it.

A passage number belongs to one version of a document. If the document has changed since the answer cited it, the
passage number may now point to a different passage. In that case the document opens at the cited page instead, marked
**Cited page**. A citation of a file attached in the chat shows **Open in Files** instead of these buttons.

An uploaded file is cited by the title stored in the file. When a file has no title, or has a placeholder such as
"(anonymous)", "Untitled" or "Microsoft Word - fees.docx", it is cited by its file name, extension included. A
spreadsheet is cited by the title in its file properties, and a workbook without one is cited by its file name, because
the name of its first sheet is not a title. A file already indexed under a placeholder title such as "(anonymous)" takes
its file name the next time its source syncs. A file whose own name looks like a placeholder, such as `Untitled.pdf`,
keeps that name.

## Open a document beside its text

When you open a document from a base's **Documents** tab or a source's **Items** tab, you see the text that was
indexed. For a PDF, you also see its pages. Choose a paragraph to highlight its lines on the page, or choose a highlight
to find its paragraph.

A page with no text layer, such as a diagram, goes to a model that writes out its words and describes it. This happens
only when a security admin has turned on **Page images to the model** for your team under **Governance › Policies**
([Data handling and masking](../security/data-handling-and-masking.md)). Otherwise the page keeps what text recognition
read. The paragraphs a model wrote are marked **Read by a model**, so check them against the page before you rely on
them.

Word files and slide decks open as pages as well, when your operator has set up the
[converter worker](../deploy/converter.md). A slide is a page, and a paragraph of a Word file sits on the page it is
drawn on. Choosing a paragraph highlights its whole slide or page. Without the converter, a Word file or deck shows its
text only, and a slide that is only a picture is not described.

A file that cannot be read stops processing and shows the reason on the document, in plain words:

| Reason shown | What to do |
|---|---|
| The file is locked with a password. This covers a PDF that needs a password to open and a Word, Excel or PowerPoint file saved with one | Upload a copy saved without a password |
| A number of pages have no text that could be read | Upload a PDF with selectable text, or the original document. A scan on a server without OCR gets the same message without a page count |
| The document has no text to index | Check that the file is the right one |

## Delete one document

If one wrong document is giving bad answers, you can take it out without removing its whole source. You need to be a
builder or admin of the team that owns the base.

<!-- site: steps -->
1. **Open the document.** Use the base's **Documents** tab, or the **Items** tab of its source, and select the row.
2. **Press Delete** on the document's sheet, and confirm.

The document and its attachments leave search in every base its source feeds. What happens at the next sync depends on
the source:

| Source | After the delete |
|---|---|
| File, Text, Push | The document is gone from the source, including its earlier versions. Upload the file, write the page or push the item again to bring it back |
| Website, SharePoint, Confluence | The next sync skips the document until you allow it again under **Removed addresses** on the source's **Sync history** tab |

A delete is refused with 409 `sync_running` while the source is syncing or rebuilding, so retry when the run ends.
From code, call `DELETE /v1/items/{id}`, which answers 204, or `ops.raw.kb.items_delete(item_id)` in Python.

## Sources

| Source | What it reads | Status |
|---|---|---|
| File | Files uploaded to the base, including scans, read by OCR | built |
| Text | Pages written in the console or with `opsai kb add-text`; the same title saves a new version | built |
| Push | Items another system sends one at a time with `opsai kb push`, each with an optional link that search cites | built |
| Website, SharePoint, Confluence | Pages read through an installed plugin, picked in **Add source** | built, not yet run against a customer's own tenant |

## Settings

Each base's settings are grouped into five sections: retrieval, answer, sync, source defaults and enrichment. When you
pick a starting point when you create the base, it fills in all five sections at once. The base does not remember which
one it started from, and every value stays editable on **Settings**.

| Starting point | What it does |
|---|---|
| Answers with sources (default) | Up to 8 passages, an answer with citations, an uncited answer withheld |
| Fewer, safer answers | Up to 5 passages with higher match floors, an answer with citations, an uncited answer withheld |
| Passages only | Up to 10 passages with lower floors, returned as passages; nothing withheld |

| Sync setting | What it does |
|---|---|
| Hold changes for review | A changed item waits under **Changes** until a person accepts it |
| Keep removed items | An item removed at the source stays and is flagged instead of deleted |
| Alert on failure | A failing sync raises an alert; can be turned off |

## Not built yet

- Per-item visibility, which sets who may see a single document, is stored but not enforced. Until it is, anyone who
  may search a base sees every item in it. Enforcement is planned.
- Drafting and then publishing knowledge content, a query log and a list of unanswered questions are all planned.
- Search runs on PostgreSQL only. It is not built for SQL Server yet, so a search there returns no passages and reports
  that both kinds of search were skipped.
- Pages that need a browser to render, such as pages built with heavy JavaScript, are not read yet. Support is planned.

## Expected result

When you search a base, you get passages with their scores and the page each one came from. An agent given the base
cites those pages in its answers. When it finds nothing to cite, the base can withhold the answer and send its
no-answer message instead. Because a page that changes at the source is read again on the next sync, the agent's
answers keep up with the handbook.

## Without a knowledge base

Without a base, an agent answers from what the model remembers. The answer may read well, but nobody can see where it
came from, so a wrong figure can reach a customer before anyone notices.

## Next

<!-- site: cards -->
- **[Agents](agents.md)**: Give an agent a knowledge base and publish it.
- **[Chat and channels](ops-assistant.md)**: How answers show their sources in a chat.
- **[Tools and apps](apps.md)**: Read live data from your systems instead of a copy.
