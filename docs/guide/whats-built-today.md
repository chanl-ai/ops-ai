# What's built today

Status: current.

If you are deciding whether Ops AI covers your use case, this page lists what runs in this release and what does not.
Every row says which kind it is, and each row is read from the code of this release, so you do not plan around a
capability that is only designed. Built means the feature runs and an automated use case or test
covers it. Partial means part of it runs, and the row says which part. Planned means it is designed and not yet in the
code. Read the area your use case touches, then start with the [Quickstart](quickstart.md) to try what is built.

## Agents and chat

| Capability | Status |
|---|---|
| Chat with an agent: streamed answers, citations, tables and charts in the conversation | Built |
| Tool calls from chat, with a person approving each write and a fresh sign-in for payments | Built |
| Knowledge bases with answers cited by page and section | Built: search by meaning and keywords together, each result saying which kind of search found it and where its chunk sits (page and section), on PostgreSQL with pgvector. The same search passes its tests on SQL Server 2025, where a full install is not yet proven ([Azure SQL](azure-sql.md)). A citation in chat opens the document at the cited chunk, and an uploaded file with no title of its own is cited by its file name |
| A base's own written answer in the Test sheet and on the query route | Built for bases started from Answers with sources or Fewer, safer answers. When no model can write the answer, the chunks come back with the reason |
| Rerank, the subject check and replies that cannot answer | Built: rerank is on in a new base and scores the best 20 chunks (an agent's search scores twice the chunks it returns), with a 6 second wait before the search order is kept. It runs in the Test sheet, `opsai kb search` and the query route, and in an agent's or a workflow's search within the 4 seconds that search's model steps share (`OPS_KB_SEARCH_WAIT_S`). A question about a subject no chunk names gets the no-answer message, and a base can turn that check off. The check reads English words only. On a base that gives back an answer, a reply that cannot answer cites nothing ([Read an answer and its chunks](knowledge.md#read-an-answer-and-its-chunks)) |
| A document opened beside its original | Built: split view with a page stepper, highlights both ways, the page in the address and, at phone width, tabs. A page with no text of its own is described by a model when the team's policy allows page images, up to 20 pages a file ([Open a document beside its text](knowledge.md#open-a-document-beside-its-text)) |
| A document card, likely questions and FAQ drafts written by a model at sync | Built: a source chooses the steps, a builder or admin of the team approves them once with a cost estimate, and cards are billed under their own step. A card shows an author or date only when the document's text states one ([Add AI steps to a source](knowledge.md#add-ai-steps-to-a-source)) |
| Reading a document's text and card from code | Built: `opsai kb text` and `kb card`, with `text` and `card` in both SDKs |
| Who may open a knowledge file | Built: opening, downloading or attaching a knowledge base's file needs **knowledge.view**, and listing files needs **files.view**. A person always opens their own chat attachment, and any member of the team can open a teammate's from its link ([Who opens a file](teams-and-access.md#who-opens-a-file)) |
| Deleting one document from a knowledge source | Built. A builder or admin of the team can do it, and the document leaves search in every base the source feeds |
| Skills: versioned instructions an agent loads when they match, published through review | Built |
| Editing a skill's steps in a rich editor with a button bar, indented paths and pasted tables kept | Built ([Step-by-step skills](examples/step-by-step-skills.md)) |
| Guardrails: blocked topics with a written scope, checked before and after each answer, failing closed | Partial: blocked topics; other kinds, such as required citations or an output shape, planned |
| Personal data masked in what people see | Built: emails, national ID, card, phone and account numbers; names planned |
| Agent memories, with a retention setting | Built |
| Agents know today's date | Built: the console chat sends your time zone and the agent works from the date there. A call that sends no time zone, as the SDKs and command line do, gets the date in UTC |
| Testing a draft agent on its own page before publishing | Built: the Test panel shows the mode, the plan with each step's status, the helper asked and any hand-over, and a Run trace of the reply's steps |
| How an agent works through a request: automatic, single step, plan then carry out, supervisor, hand-overs and checked answer | Built: Fixed workflow and Long running are listed on the Loop tab and cannot be chosen yet |
| Helper agents: called as tools, or given the conversation with shared notes | Built. An agent names up to 12 helpers, and hand-overs stop at the limit set for each message |
| An agent as one file: check, preview, save a draft, apply, export | Built |
| Describing an agent in a chat and getting a draft to edit | Built: **New agent** in the console drafts it part by part, and `opsai agents draft` writes the agent file. In the console nothing is saved until you press **Create agent**, and the install needs a model set for drafting ([Agents](agents.md#or-start-from-a-description)) |
| An owner, a sponsor and a data class on an agent | Built: shown on the agent's page and set there or through the API, with each change in the audit log. No command line verb sets them |
| Eval cases saved on an agent, run before it publishes | Built |
| Discarding an agent's draft | Built: **Discard draft** on the Versions tab returns to the live version, and is off while a publish request waits for review ([Agents](agents.md#discard-a-draft)) |
| Stopping a reply while it runs | Built: the **Stop** button in the console, the SDKs and the command line |
| Retrying a failed chat reply from the step that failed | Built in the console. Model calls that already returned an answer are reused, and a change already sent to an app is not sent again. If the agent read the same thing from an app twice within five minutes, the model call after that read is made again. No command line retry, and the SDKs reach it only through the raw route. A reply that followed an approval or a budget answer is asked again from the start instead |
| Caller limits on an agent: the models, temperature range and budget a caller may use | Built: Settings tab of the agent ([Agents](agents.md#caller-limits)) |
| An agent as a workflow step, and a published workflow as an agent's tool | Built: a write the step needs approved waits in Human Tasks and runs once when approved |
| Starting a published agent from code, waiting for it, streaming it or running it in the background | Built: REST API, Python and the command line; TypeScript planned. A background run is lost if the program that started it exits first |
| Chat widgets on your other web pages ([Chat on your own pages](../console/embedding-the-chat.md)) | Partial: widgets are configured, published and keyed in the console, and the embed app is built; the installer does not run it yet |
| Agents that run on a schedule toward a goal and report back, with no chat | Partial: a workflow runs on a repeating schedule set from the console or a script, and an agent runs on one through a workflow made from its Channels tab; an agent still has no goal of its own |

## Workflows, tasks and cases

| Capability | Status |
|---|---|
| A visual editor over typed steps: triggers, data steps, branches, joins, waits, AI steps, human tasks, tool calls, child workflows, cases | Built: 33 step types ([workflow example coverage](workflow-example-coverage.md)) |
| AI steps with no saved agent: classify, summarise, extract from text, draft | Built |
| Human tasks from versioned task types: what the person sees and the actions they can take | Built |
| Cases from versioned case types: one record per piece of work, with its tasks, actions and history | Built |
| Deadlines on tasks, waits and reminders | Built on PostgreSQL |
| A child workflow per item, with the parent waiting for all of them | Built |
| Crash safety: every step journaled, a write made once, a dead worker's run taken over | Built |
| Versions pinned per run; publishing through a second person's review | Built |
| Starting a run in the console as a test or a live run, and cancelling it | Built: the start dialog opens on a test run for anyone who may edit workflows. A cancelled run withdraws the review it waits on, and its waiting step shows as Withdrawn ([Workflows](workflows.md#start-a-run-in-the-console)) |
| Retrying a failed workflow run from the step that failed | Partial: **Retry** on a failed run in the console, the API route, `ops.runs.redrive` in TypeScript, and `opsai runs bulk redrive` for the runs a filter matches, at most 500 a call, oldest first. Retrying one run with `opsai runs redrive` or the Python SDK fails today ([Workflows](workflows.md#publish-and-run)) |
| Triggers: an API request, a team mailbox, an event from another service | Built |
| Triggers: a due time on the platform clock, one run per key | Built |
| Triggers: a recurring schedule | Built: set on the Schedule trigger in the console, the CLI or the SDKs |
| Triggers: an incoming webhook, polling a system | Planned |
| Code steps | Partial: formulas and transforms in a bounded sandbox; no general code runtime |
| Load figures for many concurrent runs | Planned |

## Channels

| Capability | Status |
|---|---|
| Team mailboxes over IMAP, Gmail or Microsoft 365, with replies over SMTP, Microsoft Graph or a mail API, each message read once | Built |
| A REST API for other systems, with API keys scoped to a team | Built |
| A task API: another system opens a typed human task and reads the decision | Built |
| AI assistants calling the team's tools over MCP | Partial: the team's address lists read tools only. A link made on **Channels › MCP** lists the tools and workflows picked for it, writes included, and a write to an app waits for a person. Calls are test runs that use an app's sandbox account when it has one. Off until an install turns it on with the `mcp_gateway` feature flag |
| Webhooks to tell another system a run finished or is waiting | Planned: callers poll today |

## Files and documents

| Capability | Status |
|---|---|
| Files: upload, type judged from the bytes, size and type limits, one stored copy per content | Built |
| Storage on a volume, S3 or Azure Blob, chosen per upload purpose | Built |
| Retention classes, a delete-after date, WORM object lock, legal holds | Built |
| Deleting files automatically when their retention ends | Planned |
| Malware scanning | Partial: a hook for your scanner; no scanner ships |
| Document types, versioned, with fields, checks and a score floor | Built |
| Reading a document: layout, OCR for scans, fields with the place on the page each came from | Built |
| Fillable PDF forms | Built: a value typed into the form fills the document type's field of the matching name with no model call. Other fields are read as usual |
| Macro-enabled Office files (`.docm`, `.xlsm`, `.pptm`) | Built: read into a knowledge base, and their macros are never run |
| Old Word files (`.doc`) | Partial: read only where the install runs the [document converter](../deploy/converter.md), which is off by default in Docker Compose and included in the Kubernetes manifests. Without it they are refused, and `.xls` and `.ppt` are always refused |
| A person checking a doubtful read beside the page, and corrections taught back as examples | Built |
| Fields in groups and repeating lists (such as the lines of an invoice), checks on rows, balances and formats, and a rejecting check that fails a read | Built through the API and SDKs; the console has no screen for them yet ([Read documents into fields](reading-settings.md)) |
| Fast and accurate reading tiers, a cost estimate per page, and the kept Markdown served with its tier | Built through the API and SDKs; the team's tier is set in Governance › Policies |
| Correcting a cell and adding or removing a row of a read | Built through the API and SDKs |
| Splitting one file into several documents, and moving pages between them | Built through the API, SDKs and CLI; the console has no screen for it yet ([Split a document packet](use-cases/split-a-document-packet.md)) |
| Accuracy per field | Planned |

## Data gateway and tools

| Capability | Status |
|---|---|
| Tool modules from OpenAPI 3.0 and 3.1, from an MCP server, or written in the console; versions and a Security review for major changes | Built |
| App accounts, with a sandbox account for test runs: API key, basic, bearer, OAuth client credentials, OAuth authorization code, an app's signed client assertion in place of a secret, a signed service-account grant, client certificate | Built |
| Each person connecting their own account of an app, used by the tools they run and the agents acting for them | Built |
| Apps in the console: the catalog, Connect in a small window, each App's page with its Accounts, Tools, Auth configs, Resources, Logs and Settings, each person's own sign-ins, and Turn off ([Tools and apps](apps.md)) | Built |
| A run waiting for a person's own login becomes a human task that asks only for that person to sign in, and someone else may run it with the team login | Built |
| An admin sets each app once: Everyone uses the team's login, or Each person signs in; chat never asks whose login | Built |
| Approvals are off by default, and a team turns them on for every write, for the writes of chosen apps, or for one tool | Built |
| Approval tokens bound to the exact input, approver counts, step-up, rate and amount limits | Built |
| The outbound allow-list, the encrypted credential store, the call log | Built |
| Check before sending: a model judges a write against the team's sending policy | Built |
| Mock answers for tests: a test call with a saved mock answer for its input gets that answer | Built |
| Code tools: a Python function run in a sandbox with no network, files or secrets | Partial: a Python function is uploaded with `opsai tools publish file.py:fn` or `ops.tools.publish`, and runs on the runner service; writing one in the console and uploading from TypeScript are planned |

## AI gateway

| Capability | Status |
|---|---|
| Versioned aliases over any OpenAI-compatible endpoint, with prices and clearance | Built |
| Model keys per caller with budgets, tenant shares, rate limits, expiry and rotation | Built |
| A metadata-only call log | Built |
| Sending a call again when the provider reports it did not process it, with a 240 second deadline, and a refusal of a request that carries an `extra_body`, `extra_headers`, `extra_query` or `timeout` field | Built: sending again on OpenAI-compatible connections, calls to Claude's own API included; the refusal on every connection ([Models](models.md#retries)) |
| A data sensitivity gate per alias | Partial: the gate is built; callers do not yet mark each call's level |
| A console page for connections and aliases | Built: Settings › Workspace › Models |
| Anthropic's own API as a connection type | Built ([Models](models.md) says how each provider type was tested) |
| Failover between providers | Planned |

## Identity, governance and audit

| Capability | Status |
|---|---|
| Single sign-on over OIDC and SAML, chosen by verified email domain; password sign-in; step-up | Built |
| Six built-in roles over a grid of areas and actions, and a page that explains each decision | Built |
| Custom roles, made from scratch or as a copy of another role | Built |
| Teams as the data boundary, enforced in every service's store layer | Built |
| Teams enforced in the database as well | Partial: files and documents; the other services in progress |
| Tenants enforced in the database | Partial: agents and platform tables; the other five services planned |
| A publish review for every definition, with a team policy for which publishes need one | Built |
| The audit log and the security audits | Built |
| Exporting the audit log | Built: the Audit page downloads CSV of the view you are on, narrowed by one action and one target. Its search box and other filters do not narrow the file. `opsai audit export` and the API give CSV or JSON lines. An export of more than 50,000 entries is refused, and each export is itself recorded |
| A tamper-evident audit chain, retention settings and export to WORM storage | Planned |
| Settings pages for usage and cost, notifications, webhooks, gate policies and a person's own security, the Wiki, and the Model inventory under Evals | Partial: the pages show sample data, so they are hidden unless an install turns on the `sample_settings` feature flag |
| An AI Risk area: a portfolio of risk projects, each project's hub, a risk register, an assessment draft and reviews decided in Reviews | Partial: an install turns it on with the `risk_area` feature flag; with saved data it stores projects, registers and reviews, otherwise it shows fictional sample data marked as such. People who hold AI Risk's permission use it (admins by default). A saved project's register is kept on its Risks tab or from the CLI, SDK or API ([Keep a risk register](use-cases/keep-a-risk-register.md)) |

## Deployment and operations

| Capability | Status |
|---|---|
| PostgreSQL 15 or newer, Azure Database for PostgreSQL | Built |
| Azure SQL and SQL Server | Partial: scripts ready for review; services do not run on it yet ([Azure SQL](azure-sql.md)) |
| Docker Compose on one machine | Built |
| Kubernetes with Kustomize | Built: proven on a local cluster |
| A Helm chart; one VM with no container runtime | Planned |
| Database scripts for your DBA: install, upgrade, downgrade, drift check, one login per service | Built |
| The install script: `git clone` and `./install.sh`, with questions, flags or an answers file; then upgrade (rolled back on a failed check), back up, restore, status, logs and uninstall | Built: proven on one machine; a Linux server and an upgrade across two releases that change the schema are still to be run ([Install](install.md)) |
| Images pulled from `ghcr.io/chanl-ai/ops-ai` for x86-64 and ARM64, or loaded from a release's offline image file, or built from source | Built |
| DBA mode: the install writes the database scripts, waits for your DBA, and checks the schema before it goes on | Built |
| Logs: one JSON line per event on standard output, with request ids and secrets redacted | Built |
| Metrics | Planned |
