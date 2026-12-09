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
| Knowledge bases with answers cited by page and section | Built: search by meaning and keywords together, each result saying which kind of search found it and where its passage sits (page and section), on PostgreSQL with pgvector only; not built on SQL Server. A citation in chat opens the document at the cited passage, and an uploaded file with no title of its own is cited by its file name |
| A base's own written answer in the Test sheet and on the query route | Built for bases started from Answers with sources or Fewer, safer answers. When no model can write the answer, the passages come back with the reason |
| Deleting one document from a knowledge source | Built. A builder or admin of the team can do it, and the document leaves search in every base the source feeds |
| Skills: versioned instructions an agent loads when they match, published through review | Built |
| Editing a skill's steps in a rich editor with a button bar, indented paths and pasted tables kept | Built ([Step-by-step skills](examples/step-by-step-skills.md)) |
| Guardrails: blocked topics with a written scope, checked before and after each answer, failing closed | Partial: blocked topics; other kinds, such as required citations or an output shape, planned |
| Personal data masked in what people see | Built: emails, national ID, card, phone and account numbers; names planned |
| Agent memories, with a retention setting | Built |
| Testing a draft agent on its own page before publishing | Built: the Test panel shows the mode, the plan with each step's status, the helper asked and any hand-over, and a Run trace of the reply's steps |
| How an agent works through a request: automatic, single step, plan then carry out, supervisor, hand-overs and checked answer | Built: Fixed workflow and Long running are listed on the Loop tab and cannot be chosen yet |
| Helper agents: called as tools, or given the conversation with shared notes | Built. An agent names up to 12 helpers, and hand-overs stop at the limit set for each message |
| An agent as one file: check, preview, save a draft, apply, export | Built |
| Eval cases saved on an agent, run before it publishes | Built |
| Stopping a reply while it runs | Built: SDKs and command line |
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
| AI assistants calling the team's tools over MCP | Partial: read tools, as test runs that use an app's sandbox account when it has one |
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
| A person checking a doubtful read beside the page, and corrections taught back as examples | Built |
| Fields in groups and repeating lists (such as the lines of an invoice), checks on rows, balances and formats, and a rejecting check that fails a read | Built through the API and SDKs; the console has no screen for them yet ([Read documents into fields](reading-settings.md)) |
| Fast and accurate reading tiers, a cost estimate per page, and the kept Markdown served with its tier | Built through the API and SDKs; the team's tier is set in Governance › Policies |
| Correcting a cell and adding or removing a row of a read | Built through the API and SDKs |
| Splitting one file into several documents, accuracy per field | Planned |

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
| Sending a call again when the provider reports it did not process it, with a 240 second deadline, and a refusal of an `extra_body` that is not a JSON object | Built for OpenAI-compatible connections ([Models](models.md#retries)) |
| A data sensitivity gate per alias | Partial: the gate is built; callers do not yet mark each call's level |
| A console page for connections and aliases | Built: Settings › Workspace › Models |
| Anthropic's own API, failover between providers | Planned |

## Identity, governance and audit

| Capability | Status |
|---|---|
| Single sign-on over OIDC and SAML, chosen by verified email domain; password sign-in; step-up | Built |
| Six built-in roles over a grid of areas and actions, and a page that explains each decision | Built |
| Custom roles | Planned |
| Teams as the data boundary, enforced in every service's store layer | Built |
| Teams enforced in the database as well | Partial: files and documents; the other services in progress |
| Tenants enforced in the database | Partial: agents and platform tables; the other five services planned |
| A publish review for every definition, with a team policy for which publishes need one | Built |
| The audit log and the security audits | Built |
| A tamper-evident audit chain, retention settings and export to WORM storage | Planned |
| Settings pages for usage and cost, notifications, webhooks, gate policies and a person's own security | Partial: the pages show sample data, so they are hidden unless an install turns on the `sample_settings` feature flag |
| An AI Risk area: a portfolio of risk projects, each project's hub and an assessment draft | Partial: an install turns it on with the `risk_area` feature flag, and it shows fictional sample data marked as such until a stored source replaces it; any member of the team can read it |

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
