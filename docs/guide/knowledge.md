# Knowledge

Status: current.

If your agents need to answer from your team's procedures, product sheets and handbooks, a knowledge base holds that content and keeps it in step with the place where it lives. The agent can then search it and name the page and section each answer came from. This page shows how to set one up, search it and keep it current. It also covers how to check an answer against its
source document and how to add model-written steps to a source.

A model only knows what it learned when it was trained, so an agent that answers from that memory can quote last year's cash limit with full confidence.

## Set up a knowledge base

<!-- site: steps -->
1. **Create a base** for one body of content, such as your branch policy or your claims wording.
2. **Add sources.** You can upload files, write pages, push items from another system, or read a website, SharePoint
   or Confluence.
3. **Search it** with **Test**, using a few real questions, and keep going until the chunks it returns are the
   ones you expect.
4. **Give it to an agent.** The agent then answers from the base and cites the page each chunk came from.

## Try it from the command line

You can create a base, add one written page and ask it a question with three commands. Sign in first with
`opsai login` ([Install the command line](install-cli.md)).

```bash
opsai kb create "Branch policy" --owner w.kamau@example.com
opsai kb add-text <kb-id> --title "Cash limits" --text "The daily cash withdrawal limit at a branch is 5,000."
opsai kb search <kb-id> "What is the daily cash withdrawal limit?"
```

`kb create` prints the id of the new base, which the other two commands take. The search prints the answer the base
writes from what it found, then the chunks it used, each with its score. You can run the same search in the
console from the base's **Test** button under **Knowledge bases**.

To let an agent use the base, open the agent, add the base under **Knowledge** and publish the agent. From then on, its
answers cite the base.

### Narrow one search

A search can be kept to part of a base for one question, as the **Test** sheet's filters do:

```bash
opsai kb search <kb-id> "How much notice ends a lease?" --collection leases
opsai kb search <kb-id> "Who covers the night shift?" --filter site=hull-depot --filter region=north --match any
opsai kb search <kb-id> "What does a missed visit cost?" --keyword-floor 0.7 --meaning-floor 0.5
```

| Option | What it does |
|---|---|
| `--collection <name>` | Returns only chunks from sources in that collection |
| `--filter <key>=<value>` | Returns only chunks whose document detail `key` is exactly `value`. Repeat it for several conditions |
| `--match all` or `--match any` | With several filters, a chunk must pass all of them (the default) or any one |
| `--keyword-floor <0 to 1>` | Raises the keyword floor for this question |
| `--meaning-floor <0 to 1>` | Raises the meaning floor for this question |
| `--limit <1 to 20>` | Returns at most this many chunks |

These options only narrow. They apply on top of the base's own scope and filters, and a floor under the base's own or a
limit over it changes nothing. A filter written without `=` is refused before anything is searched.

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
skipped. Chunks are indexed by meaning and by keywords together, and every search result shows which kind of search
found it. [How search works](how-search-works.md) explains each step and its limits.

When a scheduled sync fails, it is tried again after 15 minutes, then after 30, then every hour, until it works or its
next scheduled time comes. A source you sync by hand, a paused source, a sync you cancelled and an account that must be
signed in again are not tried again early.

Search by meaning needs an embedding model. A new install creates the alias for it when it starts, using the model
named in `OPS_PROVIDER_EMBEDDING_MODEL_ID`, or `text-embedding-3-small` on OpenAI, so its documents are embedded
without a setup step. On other providers, set the variable or no alias is created. Until the model answers, search uses
keywords alone, and the base's **Settings** tab says why under **Search uses keywords only**. See
[Set the embedding model](../deploy/install.md#set-the-embedding-model).

In the **Answers with sources** and **Fewer, safer answers** starting points, an answer without a citation is withheld by
default. An agent searches only the bases it has been given, unless its **All team knowledge bases** option is turned on. Each base belongs to a team, so
people and agents outside that team cannot search it.

### Keep documents trusted

| Task | What happens |
|---|---|
| Verify a document | It is marked **Verified** and gets a review date: the day you choose, or the base's review period from today |
| Set or clear a review date | Past the date the document reads **Review overdue** and shows in its owner's **Needs my check** view. It still answers. No message is sent; a workflow can start from the event `knowledge.document.review_due` |
| Flag a document | Anyone who can read the base can say it looks outdated or needs a check. It shows in its owner's **Needs my check** view, and answers do not change until a builder or admin acts |
| Mark a document outdated | Search and answers leave it out until the mark is cleared. A base can turn that off in **Settings**. A document skipped as a copy of it is read again |
| Retire a document | It leaves search, answers and the default list, with its attachments, until you restore it. A sync keeps it retired |
| Find unused documents | The **Unused** filter lists documents no search has returned in 90 days. It stays empty until the team has been counted that long |

The document list also runs these on several documents at once.

### Say which documents to follow

Two documents can answer the same question differently, such as a returns policy and an old blog post. Give the source
you rely on **High** trust, or the other one **Low**, under **Trust** on the source's **Settings** tab. Every source
starts at **Normal**.

Add an exception for documents that differ from the rest of their source: a path or address pattern such as `/blog/**`,
or words in the title. The first row that matches a document decides its trust. For a web page the pattern is matched
against the whole address and against the part after the host.

| Step | What trust does |
|---|---|
| Search | Nothing. Trust never makes a chunk match |
| Rerank | Among chunks scored 6 or more out of 10, the more trusted come first. The rest follow in the order of their scores. With rerank off or skipped, the order does not change |
| Answer written by the base | The model is told which chunks are more or less trusted. When two chunks give different answers, it follows the more trusted, then says what the other states and cites both. With equal trust it follows the more specific one and still says what the other states. A small model can miss a difference that is not a plain other amount, date or period |
| Agent's own answer | The agent gets the chunks in this order. It is not told their trust |

A change applies to the next question and rebuilds nothing. The **Test** sheet marks each chunk that is not at normal
trust. From code, send `trust` in a source update and read `trust` on each passage:

```json
{"trust": {"level": "high", "rules": [{"field": "path", "value": "/blog/**", "level": "low"}]}}
```

### Leave a text out

A page can hold words that are not facts, such as a sample chat or a customer quote, and an answer can use them. Mark
the text once and the whole source skips it.

1. Open the document and find the paragraph or heading under **Text**.
2. Point at it and choose **Leave out**, then confirm.

Every heading, paragraph, list item or table of the source with the same words leaves search and answers, now and after
each sync. Spacing, line breaks, letter case and list markers do not count. Words inside a longer sentence stay. Text
under a heading you leave out stays too, under the heading above it. The files do not change; the source's chunks are
rebuilt from the text already read.

To put a text back, turn on **Show removed text** in the document and choose **Put back**, or open **Cleaning** on the
source's **Settings** tab, where **Left out** lists every text and takes new ones. **Try it** there shows what a new
text would remove from one document before you save. From code, send the whole list in a source update:

```json
{"cleaning": {"leaveOut": ["Rated 4.8 by our customers"]}}
```

A source leaves out up to 200 texts of up to 10,000 characters each.

### Questions to fix

A base lists the questions it could not answer and the answers marked wrong, on its **Changes** tab under **Questions to
fix**. A question whose search could not finish, because a model was down for example, is not listed. Personal data is removed, no asker is kept, and a question nobody asks again for 90 days is dropped. A builder or
admin of the base's team assigns a question, marks it solved or discards it; viewers do not see the list. Turn **Keep
unanswered questions** off in a base's **Settings** to stop listing them.

## Read an answer and its chunks

Bases started from **Answers with sources** or **Fewer, safer answers** write an answer from the chunks they find and
cite those chunks by number. In the **Test** sheet the answer appears under **Answer · written by this base**, and `opsai kb search` prints
it too. From code, the query route `POST /v1/knowledge-bases/{id}/query` returns it in `answer`, with the chunks in
`chunks` and `citations`. If an answer cites nothing, the base shows its no-answer message instead. In a chat, an
answer told from a record the agent looked up is kept without a citation.

When no model can write the answer, you get the chunks on their own, and `answerSkipped` gives the reason. The
knowledge service may have no model service, the model may have taken too long, the model provider may not have been
reachable (`model_unavailable: provider_unreachable`, where a slow provider reads `provider_timeout`), its answer may
have been unreadable, or it may not have answered at all. The **Test** sheet shows the same reason above the chunks. A base that gives back
**Chunks only** never writes an answer and returns chunks alone.

`opsai kb search` also says which steps did not run and why, one line each, such as `skipped rerank: timeout`. Its last
line is what the question cost, in tokens by step: `cost: 6 embedding, 226 rewrite, 1,940 rerank, 410 answer tokens`. A
step that asked no model is not named. From code, read them in `cost`.

Three behaviours shape what a search returns and what the base says.

| Behaviour | What the base does | Where you change it |
|---|---|---|
| Rerank | A model scores the best chunks from 0 to 10 for how well they answer the question, and the chunks follow its order. Test scores 20, and an agent's search scores twice the chunks it returns. A new base starts with it on | **Settings › Search › Rerank** |
| Subject check | A question that names a subject by two or more words before a word such as service, platform, portal, redesign, project, system or team (such as "the clinic scheduling service") gets the base's no-answer message when none of the cited chunks mention it, however sure the answer reads | **Settings › Answer › Decline a question about a subject no chunk names** |
| A reply that cannot answer | On a base that gives back an answer, a reply that says the base does not hold the answer, such as "The provided documents do not say", is replaced by the base's no-answer message and cites nothing. In a chat such a reply cites nothing whatever the base's settings. A reply that answers and also names a gap keeps its citations | **Settings › Answer › Gives back** |

Rerank waits 6 seconds for the model. If the model is slower or cannot answer, the chunks keep the order the search
gave them, and the **Test** sheet's trace says why.

Rerank applies to the **Test** sheet, `opsai kb search`, the query route, and an agent or a workflow that searches a
base. Those two wait only about 5 seconds for the whole search, so their rerank gets what is left of that time; when none is left, they read the search order.

The subject check matches English words, so turn it off for a base written in another language.

Each chunk in a search result names where it sits. `location` holds the page and section, such as `p. 3, Fees`, and
`chunkIndex` is the chunk's place in the document's reading order, counted from 0. `pieceNumber` is the same
place counted from 1, which is the number the **Chunks** tab shows, so a chunk with `chunkIndex` 4 has `pieceNumber` 5
and is chunk #5 there. Citations in a query answer, in chat and in an agent's **Test** panel carry `pieceNumber` too,
so a reader can find the cited chunk without adding 1. A chunk with no position has no `pieceNumber`, and neither
does a citation of a file attached in a chat or a message sent before this field existed. Your own app can use these fields to
open the document at the cited paragraph.

## Open a cited chunk

If you want to check an answer against its source, press the citation in the chat. The popover names the section, page,
chunk and version, and its button opens the document where the chunk sits.

<!-- site: steps -->
1. **Press a citation marker** in the answer, or a document's name in the list of sources under the answer.
2. **Press the button in the popover.** It reads **Open at chunk 5** when the citation names a chunk, **Open at p.3**
   when it names only a page, and **Open document** otherwise.
3. **Read the marked chunk.** The document opens on its **Chunks** tab at the cited chunk, marked **Cited chunk**. If
   the chunk is far down the list, press **Show earlier** to load the chunks above it.

A chunk number belongs to one version of a document. If the document has changed since the answer cited it, the
chunk number may now point to a different chunk. In that case the document opens at the cited page instead, marked
**Cited page**. A citation of a file attached in the chat shows **Open in Files** instead of these buttons.

The popover shows the open button only to a reader whose role holds **knowledge.view**. A Chat user does not hold it, so
the popover still names the title, section, page and version and quotes the chunk, but it has no button. That role
also cannot choose which knowledge bases a chat searches, and it is not told which ones the chat uses, because the chat
uses the agent's own bases without naming them ([Choose the knowledge a chat
searches](ops-assistant.md#choose-the-knowledge-a-chat-searches)).

An uploaded file is cited by the title stored in the file. When a file has no title, or has a placeholder such as
"(anonymous)", "Untitled" or "Microsoft Word - fees.docx", it is cited by its file name, extension included. A
spreadsheet is cited by the title in its file properties, and a workbook without one is cited by its file name, because
the name of its first sheet is not a title. A file already indexed under a placeholder title such as "(anonymous)" takes
its file name the next time its source syncs. A file whose own name looks like a placeholder, such as `Untitled.pdf`,
keeps that name.

## Open a document beside its text

When you check an answer against its source, you can open the document from a base's **Documents** tab or a source's
**Items** tab. The page shows the original on the left and the text read from the file on the right, split into
sections under the document's headings. At a phone's width the two are tabs, **Text** and **Original**. The page's
header shows **Read by** and then who read the file: **Text**, **Text read from the page**, **Text and text read from
the page** or **A model**.

Opening a knowledge base's file needs the same **knowledge.view** permission that searching the base needs
([Who opens a file](teams-and-access.md#who-opens-a-file)).

You can do three things on this page, in any order:

- **Choose a paragraph** in the text. Its lines are highlighted on the original page, and the original turns to that
  page. When the original is on another tab, a message says it turned, with a **Show** button that opens it.
- **Choose a highlight** on the original to find its paragraph in the text.
- **Turn the pages** with the arrow buttons **Previous page** and **Next page** above the original, on either side of
  "Page 3 of 12". The left and right arrow keys, Page Up and Page Down do the same unless you are typing in a field. At a
  phone's width the buttons float near the bottom of the screen.

The address carries the page, as in `?page=3`, so a reload or a link you share opens the same page. A page number
beyond the last opens the last page.

A paragraph that runs on from the bottom of one page to the top of the next shows as one paragraph on both pages, and
choosing it highlights its lines on both. The two parts are joined only when the first ends without closing punctuation
and the second starts with a lower-case letter. A page that ends in a phone number, a link or a label therefore keeps it
as its own paragraph.

A page with no text of its own, such as a diagram, goes to a model that writes out its words and describes it. A page
that text recognition (OCR) read as very little text, such as the labels of a diagram, goes to the model too.

This happens only when a security admin has turned on **Page images to the model** for your team under
**Governance › Policies** ([Data handling and masking](../security/data-handling-and-masking.md)). A file's first 20
such pages are described. Otherwise the page keeps what text recognition read, and the text pane says why a page was
not described. The paragraphs a model wrote are marked **Read by a model**, so check them against the page before you
rely on them.

Word files and slide decks open as pages as well, when your operator has set up the
[converter worker](../deploy/converter.md). A slide is a page, and a paragraph of a Word file sits on the page it is
drawn on. Choosing a paragraph highlights its whole slide or page. Without the converter, a Word file or deck shows its
text only, and a slide that is only a picture is not described. A Word file with bold or numbered lines and no heading
styles is split into sections at those lines.

A sheet of an Excel workbook that holds only a picture is described too, under the sheet's name, with or without the
converter. When it is not, the document says which sheet and why. A chart on a sheet of its own is not described.

### Fix an unreadable file

A file that cannot be read stops processing and shows the reason on the document, in plain words:

| Reason shown | What to do |
|---|---|
| The file is locked with a password. This covers a PDF that needs a password to open and a Word, Excel or PowerPoint file saved with one | Upload a copy saved without a password |
| A number of pages have no text that could be read (the document is labelled "No readable text", where a locked or damaged file is labelled "Parse") | Upload a PDF with selectable text, or the original document. A scan on a server without OCR gets the same message without a page count |
| The document has no text to index | Check that the file is the right one |
| Cleaning removed all of this document's text, with the number of characters removed | Turn off Remove page furniture, Main content only or Lines repeated across the site in the source's settings |

A file made only of pictures (a floor plan, a photograph) is not a failure. Every page was looked at and none holds
words, so the document is indexed with no chunks and a note that no text was found in its pictures. Nothing needs
fixing; agents cannot cite it.

### Read a document card

Above the original, a document can show a card that a model wrote from the document: what kind of document it is, its
author and date, a summary, and the claims it makes. Each claim has a link such as **Page 4**, which opens that page
and selects the paragraph that states it, or **Show in text** when the document has no pages. The card is marked
**Written by a model**.

The card shows an author or a date only when the document's own text contains those words, so a name or date the model
guessed is left out. A claim stays only when the words it quotes appear in the document. The card is written again only
when the document's text changes.

When there is no card, the page says why. The first two lines below start with what a card is and end with
**Open the source's settings**, a link to the place that changes it:

| Line shown | What to do |
|---|---|
| It is off for this source | Choose **Document cards** under **AI steps** on the source's **Settings** tab |
| It is chosen for this source, and the source's AI steps are not approved yet | Choose **Approve AI steps** on the source's **Settings** tab, or ask someone who may change the source ([Add AI steps to a source](#add-ai-steps-to-a-source)) |
| No card has been written for this document yet | Approving the source's AI steps starts the cards, so wait for that to finish. A new document gets its card at the next sync |
| No card has been written for this version of the document yet | The stored card describes older text. Wait for the next sync. A run that reached its spend ceiling or could not reach the model writes none |
| This document could not be read, so it has no card | Fix the file ([Fix an unreadable file](#fix-an-unreadable-file)) |

### Read the text from code

`opsai kb sources` lists sources and their ids, and `opsai kb items <source-id>` lists a source's items and their ids.
For one item:

```bash
opsai kb text <item-id> --page 3
opsai kb card <item-id>
```

`kb text` prints the document section by section, under its headings. Each paragraph carries its page and who read it:
`text` (the file's own text), `ocr` (text recognition) or `model`. It reads every page unless you pass `--page`.
`kb card` prints the type, author and date on one line, then the summary, then each claim with its page. With `--json`
both print the whole reply.

From code, `ops` is the client set up on the [Python SDK](../sdk/python.md) and
[TypeScript SDK](../sdk/typescript.md) pages:

```python
text = ops.knowledge.text(item_id, page=3)
card = ops.knowledge.card(item_id)
```

```typescript
const text = await ops.knowledge.text(itemId, 3);
const card = await ops.knowledge.card(itemId);
```

The service answers one page of text at a time, and the command joins the pages for you. Without a page, `text` of a
paged file returns only the first page. The reply's `pages` field lists the file's pages, so you can ask for the rest.
A paragraph that runs over a page break is in the reply for each page it is on, with the same id.
A card reply has `status` set to `none`, with a `reason`, when no card was written for the current text.

## Add AI steps to a source

A source can call a model at each sync to clean its text or to write extra material beside it. A call costs money, so the
steps wait for approval, which is given once with the cost in view. The console calls the approver the knowledge owner,
and any builder or admin of the team that owns the source can give it. If that is not you, ask one of them.

| Step | What the model does | Review |
|---|---|---|
| Clean with AI | Names the sample data shown in pictures of a screen, which is left out before the split ([Clean with AI](#clean-with-ai)) | Try it on a document first |
| Likely questions | One to five questions each chunk answers. Search matches them, and the chunk is returned and cited | None |
| FAQ drafts | Question and answer pairs, each citing its chunk | A person approves each under **Changes** |
| Document cards | One card for each document, shown above it ([Read a document card](#read-a-document-card)) | None |

<!-- site: steps -->
1. **Choose the steps.** Open the source, go to its **Settings** tab, find **AI steps**, switch on the steps you want
   and save.
2. **Read the cost estimate.** After you save, the **Settings** tab shows a **Cost estimate**: how many of the source's
   items it sampled, about how many model calls and tokens the whole source needs, and which model makes them.
3. **Press Approve AI steps.** Until it is pressed, syncs run without the steps. **Take approval back** stops them
   again.

A new source starts with **Document cards** chosen. It writes none until someone approves the steps. A card costs one
model call for each document, and one more each time the document's text changes. Turning cards on or off changes no
chunk.

One sync or rebuild stops asking the model once it has spent the source's ceiling, and the rest of the run goes on
without the steps. The ceiling is 5 by default in the price table's currency. Change it, from 0.1 to 500, under
**Spending limit per run** on the source's **Settings** tab, or as `aiCeiling` in a source update,
`PATCH /v1/sources/{id}`. **Model**, beside it, picks which model runs the steps; a change writes them again. Your
operator reads the cost from the models service's call log
([Model calls](../security/model-calls.md)), where likely questions appear under the step `kb:questions` and cards under
`kb:card`.

Each sync's run sheet shows its **Model use**: the number of calls and the tokens in and out, and under it the calls
of each step, **Cards** and **Likely questions**. The run's counts in the API hold the same split, with
`modelCalls.card` for cards and `modelCalls.questions` for likely questions and FAQ drafts. When a file is still being read at the end of its sync, the calls made once its reading finishes are added to
that sync's run.

### Clean with AI

A page about a product often draws its screens with made-up people, chats, scores and answers. A search can then answer
from them: a sample chat that promises a refund reads like a refund policy. **Clean with AI** leaves that sample data out.

- Only five or more short lines in a row, under one heading, can be left out. Prose, lists, tables and headings stay.
- A model can judge the same page differently from one sync to the next, so a picture may stay now and then. Try a
  document more than once before you rely on it.
- A line goes only when two answers of the model name it. A line that states an amount of money always stays.
- What stays is the page's own text, word for word. If the model cannot be reached, the text stays as it is and the
  run's log says so.

To try it, switch it on and press **Try it**. The model reads one document, and its text shows what would go, marked
**Sample data**. Choose another document and press **Try it** there to check more. Nothing is saved. This calls the model a few times
before the steps are approved, within the source's spending limit. On the command line, use
`opsai kb preview-split` with `--ai-cleaning`.

Small models differ here. Choose one that reasons, at a low effort, and try it on a page with prices before you approve
it: some small models take out real facts. A page that is nothing but a picture may keep some of its sample data.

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
From code, call `DELETE /v1/items/{id}`, which answers 204, or `ops.raw.kb.items_delete(item_id)` in Python. From the
command line, run `opsai kb delete-document <id>` with the id `opsai kb documents` lists.

## Sources

| Source | What it reads | Status |
|---|---|---|
| File | Files uploaded to the base, including scans, read by OCR | built |
| Text | Pages written in the console or with `opsai kb add-text`; the same title saves a new version | built |
| Push | Items another system sends one at a time with `opsai kb push`, each with an optional link that search cites | built |
| Website, SharePoint, Confluence, Zendesk | Pages read through an installed plugin, picked in **Add data source** | built, not yet run against a customer's own tenant |

In the console, a base shows its documents and what feeds them on two tabs:

| Tab | What it lists | How a document there changes |
|---|---|---|
| **Documents** | Every document, with its **Origin**: Uploaded or Synced. The **Origin** filter keeps one of them | Uploaded: choose **Upload again** in the row's menu, or write the page again with the same title. It never syncs. Synced: choose **Refresh**, which syncs its source |
| **Sources** | The websites, apps and pushes that keep feeding the base, each with its schedule, last sync and health | On its schedule, or with **Sync now** |

To take uploaded files out of a base all at once, choose **Detach** in the menu of any of them on **Documents**. From
code, ask for one kind with `GET /v1/knowledge-bases/{id}/documents?feed=uploaded`, or `feed=synced`.

### Add files and folders

`opsai kb add-file` uploads files from disk into a base and syncs them. A folder stands for every file in it:

```bash
opsai kb add-file <kb-id> lease-unit-4.pdf shift-rota.md
opsai kb add-file <kb-id> ./handbook
```

| What you add | What the base keeps |
|---|---|
| A file named by itself | A document under the file's name |
| A folder | One document for each file in it, named by its path from the folder, such as `handbook/leases/unit-4.md`, so two files of one name in different subfolders stay two documents |
| Two folders with the same name, such as `north/docs` and `south/docs` | Each folder's documents, named with as many parent folders as it takes to tell the two apart: `north/docs/fees.md` and `south/docs/fees.md`. A folder added alone keeps the short name, `docs/fees.md` |
| A hidden file or folder, whose name starts with a dot | Nothing. It is left out |
| A system file or folder (`Thumbs.db`, `desktop.ini`, `__MACOSX`, `node_modules`), or an open document's lock file (`~$fees.docx`) | Nothing. It is left out |
| A file the service refuses, or one whose path is longer than 400 characters | Nothing. The command prints one line with the reason, adds the other files, and exits 3 |
| A link that leads out of the folder | Nothing. The command never reads or sends anything outside the folder you named, and prints one line for each link it left out, with the code `outside_folder` |
| A link to a file or folder inside the same folder | Nothing more. The file it points at is sent once, under its own path |

The lines about what was left out go to the error stream, so `--json` still prints the service's reply alone.

### Connect an app

Connect an app reads a space, a library or a help centre into a base and keeps it current. In the console, open the
base and choose **Add data source > Connect an app**. Every app that offers knowledge is listed with its state and its
next step:

| The app is | Who | Do this |
|---|---|---|
| Not turned on for the team | An admin of the team's apps | **Turn on**. Confluence asks for its address, an account's email and an API token. For SharePoint or Zendesk, press **Sign in the team login** next and sign in on the page that opens |
| Without a sign-in set up | An admin of the team's apps | **Add an auth config** with the client id and secret from the app |
| On, with no account signed in | An admin of the team's apps | **Sign in** |
| Connected | Anyone who may add a source | **Choose** |

Each step is done in the dialog, and once the app is connected the dialog goes on to **Set it up**. Name the source,
pick what it reads, such as one space, choose a schedule, and press **Create and sync**. The first sync starts at once
and shows on the base's **Sources** tab. Anyone else sees **Ask an admin** on an app that is not connected.

A sync takes files up to 50 MB. A larger one is named on the source's **Sync history** tab with its size, the others
still come in, and a copy brought in before stays searchable. One sync brings in at most 2 GB; the next one continues
where it stopped.

### Push an item with its link

A push source takes one item at a time from another system, and the source's history marks each run as `pushed`. `--url` stores the address of the page the item came
from, and a chunk of the item carries it, so an answer that cites the chunk links back to that page:

```bash
opsai kb add-source "Depot notices" --kb <kb-id>
opsai kb push <source-id> --name notices/gate-hours --title "Gate hours" \
  --text "The Hull depot gate is open from 06:00 to 20:00." --url https://intranet.example/depots/hull/gate-hours
```

The same name with the same text again answers `unchanged`, and new text under the same name is the item's next
version. An item pushed without `--url` has no link until it is pushed again with one. From code, pass `url` to
`ops.knowledge.push` ([Python SDK](../sdk/python.md#knowledge-templates-and-connectors),
[TypeScript SDK](../sdk/typescript.md#knowledge-templates-and-connectors)).

### Add a website source

A source read through an installed app is made with `--plugin`, `--source` and one `--value` for each of its inputs:

```bash
opsai kb add-source "Clinic help pages" --kb <kb-id> --plugin opsai.web --source site \
  --value start=https://help.clinic.example/ --value follow_links=true --value max_pages=200 --value rate=2
```

Each value is sent in the type the source declares for that input, as **Add source** in the console sends it:

| The input is | Write it as | Example |
|---|---|---|
| A yes or no | `true` or `false` | `--value follow_links=true` |
| A whole number or a number | The number | `--value max_pages=200`, `--value rate=0.5` |
| A list, such as start pages, include rules or picked sites | The items with commas between them | `--value include=/fees/**,/opening-hours/**` |

A value that does not fit its input's type, such as `max_pages=many`, is refused with the input named, and no source
is made. An input the source does not declare is sent as a list and the service decides. `opsai kb scopes` lists
what a picker offers, such as a SharePoint site's libraries.

### Change a source's settings

`opsai kb source <source-id>` prints a source with its settings, and `opsai kb set-source` changes them. It saves only
the options you name. `opsai kb add-source` takes the same options when it makes a source.

```bash
opsai kb set-source <source-id> --collection leases --sensitivity confidential --tags depot,north
opsai kb set-source <source-id> --ocr always
opsai kb set-source <source-id> --furniture on --split structure,context_headers,table_rows
opsai kb set-source <source-id> --settings @source-settings.json
opsai kb add-source "Shift rotas" --kb <kb-id> --collection rotas --ocr off
```

| Option | What it sets | After a change |
|---|---|---|
| `--collection`, `--owner`, `--sensitivity` | The collection a search can be kept to, the person who answers for the source, and how sensitive its documents are | |
| `--tags a,b` | The source's tags, replacing the ones it has. `--tags ""` removes them all | |
| `--ocr off`, `auto` or `always` | Whether text is read from page pictures: never, when a page needs it, or always | Every file of the source is read again |
| `--furniture`, `--main-content`, `--site-repeats`, each `on` or `off` | What is removed before splitting: page headers, footers and page numbers; everything but a page's main content; lines repeated across a website's pages | The stored readings are split again. No file is read |
| `--duplicates flag` or `skip` | What happens to a document whose text another document already holds | The stored readings are split again. No file is read |
| `--split <step>,<step>` | The steps documents are split by, such as `structure,context_headers,table_rows`. The list replaces the one the source has, so name every step to keep. The reply's `ingest.preset` names the preset those steps match | The stored readings are split again. No file is read |
| `--settings @file.json` | Settings with many parts, written as the source update of the API takes them: `rules`, `metadataMapping`, `schedule`, `cleaning`, `ingest`, `aiCeiling`, `trust`. A named option wins over the same setting in the file. A file that names the source itself, such as its `name` or `type`, is refused | A change to `metadataMapping` or to `cleaning.leaveOut`, the texts to [leave out](#leave-a-text-out), splits the stored readings again. Rules apply at the next sync, `trust` at the next question |

#### Try settings on one document first

`opsai kb preview-split` splits one of the source's documents with other cleaning and split settings and prints what
would change. Nothing is saved.

```bash
opsai kb preview-split <source-id> --item <document-id> --furniture on --split fixed
```

It prints how many chunks the document has now and how many it would have, the first ones, and each part cleaning would
remove with the reason. It takes `--furniture`, `--main-content`, `--site-repeats`, `--split`, and `--settings` with
`cleaning` or `ingest` in the file. A step that asks a model, such as likely questions, is left out and named. The
document must have been read already. You need the right to change the source.

#### What happens after a change

Reading again and splitting again run in the background. The command with no option is refused, because it would save
nothing. AI steps are approved in the console ([Add AI steps to a source](#add-ai-steps-to-a-source)).

## Settings

A base's **Settings** tab lists its sections beside the settings; choose one to go to it. A dot marks a section with
unsaved changes, and an alert marks one with a value to correct. The sections are:

| Section | What it controls |
|---|---|
| **Chunks** | Defaults for each new source of the base: how it is split into chunks. A source keeps its own copy |
| **Embedding** | The one embedding model for the whole installation, so every base can be searched together |
| **Search** | How every search of the base works: the mix of keywords and meaning, the **Keyword floor** and **Meaning floor**, the scores that count as an answer, how many chunks come back and how many from one document, **Rerank** and rewriting the question |
| **Filters** | Which documents a search of the base looks at: collections, sources, tags and metadata conditions. A filter is not access |
| **Answer** | What a search gives back |
| **Sync** | How the base takes changes from its sources |
| **Trust and upkeep** | The review period of verified documents, whether outdated documents are left out, and whether unanswered questions are kept |
| **Access** | Everyone in the team may search the base, and its builders and admins change it |

A floor is the least a chunk must match to be returned: the **Keyword floor** is the share of the question's words it
must hold, and the **Meaning floor** is how close in meaning it must be.

The starting point you pick when you create the base fills in how many chunks come back, the floors and what the base
gives back. The base does not remember which one it started from, and every value stays editable on **Settings**. Every
base also starts with **Rerank** and **Decline a question about a subject no chunk names** on.

| Starting point | What it does |
|---|---|
| Answers with sources (default) | Up to 8 chunks, an answer with citations, an uncited answer withheld |
| Fewer, safer answers | Up to 5 chunks with higher floors, an answer with citations, an uncited answer withheld |
| Chunks only | Up to 10 chunks with lower floors, returned as chunks; nothing withheld |

`opsai kb set <kb-id>` changes the **Search** settings from the command line. It saves only the options you name and
leaves the rest as they are:

```bash
opsai kb set <kb-id> --keyword-floor 0.6 --passages 5
opsai kb set <kb-id> --rerank on --query-model default
opsai kb set <kb-id> --rewrite rewrite --rewrite-instructions "Use the terms of the tenancy handbook."
```

| Option | Search setting | Takes |
|---|---|---|
| `--mode` | Keywords, meaning or both | `keyword`, `meaning` or `hybrid` |
| `--meaning-weight` | The mix of keywords and meaning in a hybrid search | 0 (all keywords) to 1 (all meaning) |
| `--keyword-floor` | **Keyword floor** | 0 to 1 |
| `--meaning-floor` | **Meaning floor** | 0 to 1 |
| `--passages` | How many chunks come back | 1 to 50 |
| `--chunks-per-document` | **Chunks from one document**: the most that come back (3 unless set) | 1 to 5 |
| `--answer-keyword-floor` | **Keyword score that answers** (0.65 unless set) | 0 to 1 |
| `--answer-meaning-floor` | **Meaning score that answers** (0.45 unless set) | 0 to 1 |
| `--rerank` | **Rerank** | `on` or `off` |
| `--rank-floor` | **Lowest rerank score** a chunk comes back with (1 unless set) | 0 to 10 |
| `--query-model` | The model alias rerank and rewrite call | An alias name |
| `--rewrite` | Rewriting the question before it is searched | `rewrite` or `off` |
| `--rewrite-instructions` | What the rewrite is told | Up to 1,000 characters |

The command with no option is refused, because it would save nothing. A value out of range is refused by the service,
and the command prints its reason. When no chunk that comes back reaches an answer floor, or the lowest rerank score
after a rerank, a search says that nothing answers the question and returns the chunks as weak matches. Filters, and the **Answer**, **Sync** and **Access** sections, are set in the console.

The **Answer** section holds four settings:

| Answer setting | What it does |
|---|---|
| Gives back | **An answer with citations**, or **Chunks only** |
| Withhold an answer with no cited chunk | An answer that cites nothing from this base is replaced by the no-answer message. In a chat, an answer told from a record the agent looked up is kept, and so is the reply to a plain greeting or thank-you. Shown only when the base gives back an answer |
| Decline a question about a subject no chunk names | A question naming a service, platform, portal, redesign, project, system or team that no cited chunk mentions gets the no-answer message. It covers the answer the base writes itself, not an agent's reply. The check reads English words, so turn it off for a base in another language. Shown only when the base gives back an answer |
| When nothing is found | The no-answer message, said when no chunk passes the floors or an answer is withheld |

The **Sync** section holds three settings:

| Sync setting | What it does |
|---|---|
| Changes from syncs | **Wait in Changes for review** holds a changed item until a person accepts it, and the version before it stays searchable. **Apply at once** puts it in search when it is indexed |
| Removed at its source | **Keep and flag it** leaves the last version searchable, marked Removed at source. **Remove it from search** takes it out |
| Raise an event when syncs keep failing | After two failed syncs in a row, an event naming the source and its owner is recorded. No message is sent. Can be turned off |

`opsai kb changes` lists the changes that wait for review. Each line shows the change's id, where it came from (`source_sync` for a
sync, `generated_faq` for an FAQ draft), its status, the document's title and a summary of what changed. `--view` takes `open` (the default),
`mine`, `resolved` or `all`, and `--kb <kb-id>` keeps the changes to one base's documents. `opsai kb change <id>`
prints one change in full.

## Tables in a file

A file source splits each lookup table into one chunk per row, so an answer that cites a fee or a rate cites its
whole row, down to the last cell. A lookup table has at least two columns, at least two rows with a cell filled and at
most 500 rows. Any other table stays in the text of its section. The **Table rows** switch under **Chunks**, on a base
or on one source, turns this off.

The knowledge schedule moves a source that was saved with the old default (headings and context headers only) to table
rows, once. It rebuilds the source's items in the background from their stored readings and fetches nothing from where
they came from. The new row chunks are searched by keyword at once and by meaning once they are embedded. A source
on any other steps, and a website's pages, are not moved, and a person who turns **Table rows** off on a moved source is
not moved again. A document card keeps a claim only while one chunk holds its quote whole, so a claim whose quote
spans cells, in one row or in two, is dropped from its card, and the run's log counts the cards that lost one.

Table rows are off for the whole install: `OPS_KB_TABLE_ROWS_DEFAULT` is `false` in the code and in the deploy
files, so a fresh install, a local stack included, keeps the old split and moves nothing. There is no per-team switch.
After the table eval shows row chunks score no lower, **Table rows** is turned on for one source at a time, in that
source's own **Chunks** settings. Setting the variable to `true` and restarting the knowledge service turns rows on as the
default for every source on the install, which starts the move below.

| The switch is | What happens |
|---|---|
| Turned on | New file sources get the table rows steps, and the next pass of the schedule moves the sources still on the old steps, once each |
| Turned off again | New file sources get the old steps, and the next pass moves back the sources the schedule moved, once each |
| Turned on again after that | A source the schedule moved back stays on the old steps: it was decided both ways already. A person turns **Table rows** on for it |
| Off, as a deploy ships it | A base cannot turn **Table rows** on: its source defaults read as the old steps whatever it saved. A single source can be set to table rows, and the schedule leaves that choice alone |

## Not built yet

- Per-item visibility, which sets who may see a single document, is stored but not enforced. Until it is, anyone who
  may search a base sees every item in it. Enforcement is planned.
- Drafting and then publishing knowledge content and a query log are both planned.
- Pages that need a browser to render, such as pages built with heavy JavaScript, are not read yet. Support is planned.

## Expected result

When you search a base, you get chunks with their scores and the page each one came from. An agent given the base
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
