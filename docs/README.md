# Documentation

Status: current. Every document below is a draft for review unless its own status line says otherwise.

These documents design an operational AI platform for banks and describe the console in
`apps/console/` that shows it. Backend code runs as eight services under `services/` (platform, agents, tools, models, kb, files, documents and runner). Reviews, Cases and work items move into the planned `ops_hitl` package, hosted by agents-service. `architecture/README.md` is the entry page for the system as built.

## Map

<!-- site: cards -->
| Area | Start at | What it holds |
|---|---|---|
| Welcome | `welcome.md` | The site's first page: what Ops AI is for and where a developer starts |
| Deploy and operate | `deploy-and-operate.md` | The operator's tab: choose a deployment, install, the database, upgrade, back up and monitor |
| Security | `security/README.md` | The security reviewer's tab: isolation, sign-in, approvals and audit, data handling, model calls |
| Reference | `reference/README.md` | The HTTP API, the SDKs, the CLI and MCP, and the changelog |
| Contributing | `contributing/README.md` | How Ops AI is built: architecture, standards, services, packages, the use-case catalogue, designs, agent skills, releases |
| Background | `contributing/figure-guide.md` | Which figure fits which content, the tokens, caption and size rules, and how a figure reads at 390 wide |
| Contributing | `contributing/building-a-change.md` | The rules for building a change: confirm the criteria first, limits per pull request, dos and nevers |
| `background/problem-statement.md` | Why bank AI workflows stall and what the platform needs |
| Architecture | `architecture/README.md` | The system as built: services, runtime, human in the loop, identity, data, operations, and the decision records in `architecture/decisions/` |
| Design, by area | The design table below | Proposed and approved designs with their wireframes and mocks: workflows and agents, tools, human tasks, cases, chat, data, and the prior-art research behind them |
| Console | `console/page-plan.md` | Console pages, the UI standard, user guides, and screens approved (`console/approved/`) or waiting for approval (`console/proposed/`) |
| Services and packages | `services/<name>/overview.md`, `packages/<name>/overview.md` | One page per service and library: what it does, its routes and tables, its tests |
| Deploy | `deploy/install-guide.md` | Installing and running Ops AI: Compose, Kubernetes, the database, the release package |
| Examples for builders | `guide/examples/README.md` | Runnable examples for agent, skill and workflow builders in Python, TypeScript and the command line, and a map from other agent frameworks |
| Client guide | `guide/README.md` | One architecture and installation guide for a client team, the source of `deploy/client-install-guide.html` |
| Use cases | `usecases/README.md` | The end-to-end checks that prove each feature, and how to run them |

## Design

Each page opens with the problem it solves and says what is built. Images sit beside each area in `images/`.

| Path | Topic |
|---|---|
| `design/README.md` | Index of design proposals and research |
| `design/workflows/workflows-and-agents.md` | Agents and workflows as two ways of running work on shared services: stories, entities, state machines, the run, review and trigger APIs, the Node SDK, capability packs, portability, scale, security and the slice plan |
| `design/workflows/workflow-nodes.md` | Node types and instances, typed ports, the catalogue, files owning reading, the court order notice as a worked example, and the runner options weighed |
| `design/workflows/canvas.md` | The workflow canvas mock the editor is built to: step list, step sheets, checks, shortcuts, themes and phone width |
| `design/tools/tool-system.md` | One tool model for HTTP, MCP, workflows, agents, platform services and code; connections and sign-in kinds; one value syntax; test and production; the editor slices with wireframes |
| `design/tools/mcp-server.md` | Serving governed tools over MCP per team and environment through the gateway: OAuth, held writes, masking, rate limits, console wireframes |
| `design/human-tasks/task-page.md` | The Human Task page: one question per task, the full page with a footer row, task types as versioned records, wireframes |
| `design/cases/case-page.md` | One generic case layout configured per workflow, shown for a tax order, a complaint and a KYC review, and the case read it needs |
| `design/cases/own-message-shown-as-typed.md` | A person's own chat message shown as typed with a note, and read hidden by everyone else: what develop stores and serves today, the conflict with the rule that the model sees real values, two options, and the failing-first tests |
| `design/cases/built-in-risk-role.md` | A fixed built-in Risk user role for a bank's second line: the four risk cells, the role that reads and assesses but changes nothing it assesses, how a grant in every team lets a person pick any team, the route-to-cell table, the migration that keeps today's access, and the failing-first tests |
| `design/chat/embedded-chat-screens.md` | The embedded chat on an intranet page, state by state: closed, open, phone, approval, answer widget, streaming, signed out, session ended |
| `design/data/sql-server.md` | Running on SQL Server and Azure SQL beside PostgreSQL: the coupling inventory, the mapping, tenant isolation, migrations, proof and phases |
| `design/data/database-packages.md` | Database code only in each service's store package: the layout, the import contracts, and what not to do |
| `design/research/agent-run-api.md` | Prior art: how agent platforms build chat over a run API and run agents without chat |
| `design/research/node-sdk-and-forms.md` | Prior art: how workflow tools define nodes, settings forms, credentials, triggers and versions; a recommended Node SDK contract |
| `design/research/forge-workflow-study.md` | A study of an open-source workflow engine on LangGraph, concern by concern |
| `design/research/workflow-node-improvements.md` | Ten workflow node improvements compared across workflow products, with what is built since |
| `design/agents-v2/runtime-contract-and-strands-loop.md` | Agents version 2: the contract between the runtime and the agent loop, Strands behind it, the event mapping, a pause saved and resumed on another server, and each kernel feature ported |
| `design/agents-v2/model-gateway.md` | Agents version 2: the budget check and the model-call record moved into the model gateway, with cached tokens counted |
| `design/agents-v2/agent-spec-file.md` | Agents version 2: the one versioned document that describes an agent, its fields, rules, schema and two worked examples |
| `design/agents-v2/automatic-mode-and-loop-kinds.md` | Agents version 2: how an agent picks direct, plan, helpers or sandbox per request, the seven fixed loop kinds, and hand-overs |
| `design/agents-v2/chat-builder.md` | Agents version 2: drafting a whole agent spec from a description, approved section by section |
| `design/agents-v2/tool-gateway.md` | Agents version 2: the tool gateway's tool-server client additions, web search and page fetch |
| `design/agents-v2/sandbox-service.md` | Agents version 2: one sandbox per conversation, files kept and restored, the exit gate, limits, approvals and the backend port |
| `design/agents-v2/sandbox-backend-sprites.md` | Agents version 2: running sandboxes on Fly Sprites for hosted tenants |
| `design/agents-v2/sandbox-backend-docker.md` | Agents version 2: running sandboxes as sealed Docker containers for a small install |
| `design/agents-v2/sandbox-backend-kubernetes.md` | Agents version 2: running sandboxes as pods with gVisor or small virtual machines in an enterprise's cluster |
| `design/agents-v2/workflow-teams-and-human-tasks.md` | Agents version 2: teams drawn on the workflow canvas as connected agents and roles, shared notes, human tasks and undo steps |
| `design/agents-v2/workflow-durability.md` | Agents version 2: rebuilding a run from its journal, run budgets, an agent step that pauses, and the SQL Server statements left to port |
| `design/agents-v2/chat-retry.md` | Agents version 2: retrying a chat reply from the call that failed under the same turn identity, so answered calls replay and sent writes return their record |
| `design/agents-v2/evals.md` | Agents version 2: eval checks for the new agent behaviour, the publish gate and team tests |
| `design/agents-v2/api.md` | Agents version 2: every route the three releases add, change or remove |
| `design/agents-v2/sdk.md` | Agents version 2: the Python and TypeScript SDK methods and typed errors |
| `design/agents-v2/cli.md` | Agents version 2: the command line's new commands and exit codes |
| `design/agents-v2/console-screens.md` | Agents version 2: the nine console screens, their states and the component each region uses |
| `design/agents-v2/coding-guide.md` | Agents version 2: where code goes, how each protection is enforced and tested, and what never to do |
| `design/agents-v2/experiments.md` | Agents version 2: fifteen experiments, each with a pass line, the build step it gates and a fallback |
| `design/agents-v2/README.md` | Agents version 2: the mission, the map of specs, the release split, build order and done-when per release |

## How the docs site shows a page

The docs site (`apps/docs`, served under `/docs`) renders these files as they are; there is no second copy. Write
plain markdown that reads well on GitHub; the site maps a few conventions onto its components. This table is the
shared list: the shareable guide built from `guide/*.md` is meant to present the same markdown the same way.

| Write | The site shows |
|---|---|
| `# Title` as the first line | The page title (and its sidebar name) |
| `Status: proposed design. ...` as the first paragraph | A status line with a badge for the opening words |
| A table cell starting with `built`, `partial`, `planned`, `upcoming` or `not built` | That word as a green, amber, blue or grey badge. `Upcoming` is the word the builder example pages use for anything that is not in the current release |
| `> [!NOTE]` whose first words are `**Upcoming.**` | The callout that marks a section about a feature that is not in the current release |
| `<!-- site: cards -->` directly above a table or a list | Summary cards: a table row or list item each; the first cell, or the item's opening **bold** or link, is the title |
| `<!-- site: steps -->` directly above a numbered list | Numbered steps |
| `<!-- site: <figure> caption="..." -->` (journey, annotated, widget, preview, layers, before-after, sequence, state, decision, compare, timeline, exchange), directly above a list or two code blocks | That figure from the figure library; every kind with its markdown is on [Figures](contributing/figures.md) |
| `> [!NOTE]`, `> [!WARNING]` (GitHub alerts) | A callout |
| A ```` ```mermaid ```` block (flowchart, sequence, state, ER); `caption="..."` after the fence adds a caption | The diagram in the site's theme |
| `![caption](https://opsai.chanl.ai/docs/diagrams/<name>.svg)` where `diagrams/<name>.yaml` exists | The live architecture diagram drawn from that data file; GitHub shows the exported SVG |
| Any other image alone in a paragraph | A framed figure with the alt text as its caption |
| An .mp4 or .webm named like an image, alone in a paragraph | A framed video player with the alt text as its caption; it never autoplays |
| An image named by its site URL, `https://opsai.chanl.ai/docs/<path under docs/>` | The image from this commit, read from the repository; GitHub loads the same URL from the site, which publishes every image under `docs/` at that path |
| A relative link, or a code span naming a file (`services/x/y.py:42`) | A link to the page here, or to the file on GitHub |

A markdown image anywhere in the repository names its site URL: `make checks` refuses a relative image or a raw.githubusercontent.com one, and `python3 scripts/check_md_images.py --fix` rewrites relative ones. A link to a page or file that does not exist fails the site build, and so does a diagram SVG that no longer matches
its data file. The sidebar is the list `SITE` in `apps/docs/src/lib/nav.mjs`: five tabs (Docs, Deploy and operate,
Security, Reference, Contributing), each with groups in the order a reader needs them. Internals (architecture,
standards, services, packages, use cases, designs, plans) go only in Contributing. On a Docs, Security or Reference
page, `apps/docs/scripts/check-public-pages.mjs` refuses repository paths, `file:line` references, local ports and
make targets in code; its allowlist of older pages may only shrink. A page appears there once `SITE`
names it or a folder it takes whole, and a page it does not place fails the site build. Edit a diagram in `diagrams/<name>.yaml`, then run `pnpm --filter docs diagrams` to export its SVG.

## Reading order

| Reader | Read in this order |
|---|---|
| Engineer | `background/problem-statement.md` → `architecture/README.md` → `architecture/service-map.md` → the topic spec for the area you work on → `contributing/README.md` |
| Architect | `background/problem-statement.md` → `architecture/enterprise-architecture.md` → `architecture/platform-choices.md` (the current choice per area; `architecture/decisions/` keeps the options behind each) → [tool system design](design/tools/tool-system.md) → `architecture/service-map.md` |
| Risk reviewer | `background/problem-statement.md` → `architecture/enterprise-architecture.md` → `architecture/delivery.md` (what is proven, open questions) → [ADR-0012 Assurance: governance and testing as one system](architecture/decisions/assurance.md) → ADR-0005 |

## Requirements

| # | Requirement | Where it is met |
|---|---|---|
| 1 | Implement the problem statement: seven reasons, three decisions and the model-traffic mandate, four components, edit classes, ten knowledge requirements | Every spec, through the problem statement's item ids |
| 2 | Deliver the email-to-workflow reference flow: mailbox, understand, route to case, queue and SLA, drafted actions with per-action approval | [agents and workflows](console/agents-and-workflows.md), [tool system design](design/tools/tool-system.md) |
| 3 | Fix the architecture first, with each decision stating options, criteria, evidence and what would change it | `architecture/decisions/` |
| 4 | Build on open source (Temporal and peers) so existing implementations can plug in | ADR-0001, ADR-0007 |
| 5 | Choose the implementation language on the merits | ADR-0002 |
| 6 | Keep workflows and agents portable to other platforms; assess the Agent Workflow Protocol (AWP) and adjacent standards | ADR-0003 |
| 7 | One spec per topic | One page per topic under `architecture/` and `design/` |
| 8 | Apply lessons from earlier agent platforms; the agents are internal and not voice or customer facing | The decision records, each with the lessons it applies |
| 9 | Treat the console as the UI reference; each spec states what each screen needs from the backend | "UI mapping" section of each spec |
| 10 | The bank runs no workflow or agent runtime today, so the runtime choice is greenfield; existing agents stay behind adapters | ADR-0001 |
| 11 | Judge every decision on the marginal effort of the next workflow, not only the first | `architecture/decisions/README.md` (the scoring weights), each spec's "Marginal effort" section |
| 12 | Staff chat with agents inside the platform, with MCP Apps for in-chat data views | [chat in the console](console/chat.md), ADR-0009 |
| 13 | First workflow: the lending servicing inbox (hardship, payoff statements, address changes), with no money movement, so it fits the `low` and `medium` tiers | `architecture/service-map.md` | Services, packages, layering, cross-service contracts and deployment targets (VM, Compose, Kubernetes) |

## Architecture

Start at `architecture/README.md`; it gives the map, one request end to end and where to read next.

| Path | Topic |
|---|---|
| `architecture/README.md` | Entry page: the services and their ports, one request end to end, where to read next by topic, and the pages a security review starts from |
| `architecture/words-and-entities.md` | Glossary (graph, thread, run, interrupt, lease, fence, timer), how things are named in each layer, and the entity relationships |
| `architecture/api.md` | API families and calls, which exist in code, request conventions, the event schema |
| `architecture/runtime.md` | Inside agents-service: kernel, graphs, compiled definitions, the LangGraph adapter, process types, engine seam, libraries |
| `architecture/agent-harness.md` | The agent harness: how a reply is made, the one home of each job, the decisions that bind it, what is planned and in which order |
| `architecture/agent-guardrails.md` | Guardrails and skills an agent pins by version: the classification check before and after the answer, fail-closed exits, skill loading and caps, what is enforced and what is not |
| `architecture/workflows-as-tools.md` | Workflows as agent tools: an agent starts a published workflow as a child thread and gets its result or a review handle |
| `architecture/human-in-the-loop.md` | Interrupt kinds, review rules, approval tokens, step-up, two approvers, SLA timers, pauses per channel |
| `architecture/tool-lifecycle.md` | A tool from connect to import, review, access, grant, call, write approval and display; built versus target; the per-operation approval policy |
| `architecture/mcp.md` | MCP both ways: the server per team and person, the client for outside servers, built-in tools, sign-in, audit, rate limits and masking; one owner per job; built versus not built |
| `architecture/workflow-runner.md` | Workflow runner: LangGraph with a step journal, Postgres queue and workers; the ops_engine split from agents through ports; resilience, scale, console, versioning, proof |
| `architecture/channels-and-deployments.md` | Deployments on the widget, API and MCP channels, the Email received trigger, the adapter contract, identity and keys per channel, busy-thread input |
| `architecture/chat-widgets.md` | Widgets an agent shows in chat: templates it fills, layouts it composes from a catalogue, overrides, buttons that need a tool |
| `architecture/identity-and-tenancy.md` | Sign-in seam, delegation, process principals, tools gateway, row-level security, prototype shortcuts |
| `architecture/roles-and-permissions.md` | Who may do what: the roles grid, team policies, approvals, the access rules and the exceptions register |
| `architecture/platform-choices.md` | The product or library each part is built on today, with code paths; the current outcome of every record in `architecture/decisions/` |
| `architecture/templates.md` | Templates a team installs, keeps, edits and updates: packs, copies, copy links, review and take; what is built and what is not |
| `architecture/knowledge-base.md` | Knowledge bases: sources, ingest, chunking, embedding, search and citation; what is built and what is not |
| `architecture/app-accounts.md` | Several named accounts of one app per team or person, the default, and how a call picks its account; sharing and role limits not built |
| `architecture/saml-sign-in.md` | Company sign-in over SAML: the checks, domain proof, first sign-in and group rules (built); certificates, test sign-in and break-glass (not built) |
| `architecture/integrations.md` | Integrations in layers: plugins, auth configs, accounts, the gateway, triggers, events and MCP, with what is built per layer |
| `architecture/console-areas.md` | The console's four areas (Work, Build, Data, Govern), the cells that offer each page, the area switcher and chat's links back (switcher designed, not built) |
| `architecture/logging-and-data-writes.md` | One JSON log line per event with ids and redaction (built), and the store helper for a person's edit with revision check, audit and outbox (designed) |
| `architecture/engineering-standards.md` | Index of the engineering standards: what to read by the size of a change, how to read a rule, the pages, one owner per job, every rule id with whether a check exists |
| `architecture/standards/layers.md` | Standards: layers and ownership (`LY1` to `LY10`): the onion, one owner per job, names, ports, when a new service or package is allowed, each rule with a real example and its check |
| `architecture/standards/configuration.md` | Standards: configuration (`CF1` to `CF6`): one settings object, no literal hosts or timeouts, fail at start, secrets, safe defaults |
| `architecture/standards/tenancy-and-access.md` | Standards: tenant isolation and access (`TN1` to `TN5`, `AC1` to `AC5`): row-level security, `isolated_tx`, `can()`, the exceptions register |
| `architecture/standards/data-access.md` | Standards: data access (`DA1` to `DA13`): one transaction per request, Core statements, paging in SQL, indexes, migrations, retention |
| `architecture/standards/api-and-models.md` | Standards: API contracts and models (`AP1` to `AP7`, `MD1` to `MD4`): typed, authenticated, idempotent routes; `extra="forbid"`; one model per contract |
| `architecture/standards/events-and-workers.md` | Standards: events, the relay and workers (`EV1` to `EV6`): outbox in the same transaction, one relay, idempotent receivers, loop health |
| `architecture/standards/console-and-sdk.md` | Standards: console, SDKs and CLI (`UI1` to `UI8`): no browser-side joins, hooks only, server paging, generated SDKs |
| `architecture/standards/observability.md` | Standards: errors, logging and observability (`OB1` to `OB6`): kit logging, one request line with ids, typed errors, up and ready, timeouts |
| `architecture/standards/security.md` | Standards: security (`SC1` to `SC6`): two gateways, audit in the same transaction, write-only secrets, dependencies, nothing committed that identifies a customer |
| `architecture/standards/testing.md` | Standards: tests (`TS1` to `TS8`): failure modes first, a budget per change, seen failing once, public seams, use cases per layer |
| `architecture/standards/delivery.md` | Standards: delivery, deploy and upgrade (`DL1` to `DL9`): branch and pull request, one gate, a separate reviewer, staging on every merge, proven upgrades |
| `architecture/services/agents-service.md` | Service page: agents and workflows, chat, runs, Reviews: owner, contracts, invariants that must hold and known traps, each cited to file:line; read by the architect and builders mid-build |
| `architecture/services/tools-service.md` | Service page: the data gateway: owner, contracts, invariants that must hold and known traps, each cited to file:line; read by the architect and builders mid-build |
| `architecture/services/platform-service.md` | Service page: identity and the audit log: owner, contracts, invariants that must hold and known traps, each cited to file:line; read by the architect and builders mid-build |
| `architecture/services/models-service.md` | Service page: the AI gateway: owner, contracts, invariants that must hold and known traps, each cited to file:line; read by the architect and builders mid-build |
| `architecture/services/kb-service.md` | Service page: knowledge bases and retrieval: owner, contracts, invariants that must hold and known traps, each cited to file:line; read by the architect and builders mid-build |
| `architecture/services/files-service.md` | Service page: file bytes: owner, contracts, invariants that must hold and known traps, each cited to file:line; read by the architect and builders mid-build |
| `architecture/services/documents-service.md` | Service page: readings and extractions: owner, contracts, invariants that must hold and known traps, each cited to file:line; read by the architect and builders mid-build |
| `architecture/services/runner-service.md` | Service page: the code-tool sandbox: owner, contracts, invariants that must hold and known traps, each cited to file:line; read by the architect and builders mid-build |
| `architecture/migration/api-changes.md` | Every API change the migration makes, per service, with what a caller must change; read by the console and SDK steps |
| `architecture/definitions-and-versions.md` | Draft to publish, pointers, the pin per thread, what happens without it, migrate |
| `architecture/durability-failure-and-audit.md` | Leases, sweeper, fencing, re-execution, idempotency, side-effect classes, journal, checkpoint growth and pruning |
| `architecture/data.md` | How data is stored: the store rules, the generated inventory of every repository and its tables, the databases and their isolation, the checkpointer, retention and growth |
| `architecture/operations.md` | Running it, environments, health, the acceptance gate, what to watch, runbooks |
| `architecture/enterprise-architecture.md` | One-page picture for an enterprise: identity, observability and secrets bands, the platform, both gateways, and how to build, develop and deploy it, with status per part |
| `architecture/data-model.md` | Every table, grouped by owning service, with keys, links and status per table; the database rules are on the data page |
| `architecture/delivery.md` | What is proven and by which evidence, what is still open, known gaps, open decisions with defaults, and the open questions for the bank |

## Index

| Path | Topic |
|---|---|
| `background/problem-statement.md` | Why bank AI workflows stall, what the platform needs, the reference flow. Item IDs every spec traces to |
| `background/risk-team-lab.md` | The risk team lab on staging at `/risk-lab`: what it serves, its password gate, what keeps its Generate form safe |
| `background/risk-team-lab/proposal-spec.md` | Prototype: one YAML spec to an HTML preview, PDF, deck, letter and workbook |
| `background/risk-team-lab/deck-blocks.md` | Prototype: a deck JSON of blocks to a branded PowerPoint |
| `background/risk-team-lab/deck-html.md` | Prototype: HTML slides to an editable PowerPoint |
| `background/risk-team-lab/doc-generation.md` | Prototype: loan data to a Word loan agreement |
| `architecture/decisions/README.md` | Index of the decision records with each one's status and where its current answer lives, and the weights the records score options against |
| `architecture/decisions/durable-execution-runtime.md` | Temporal and the graph interpreter |
| `architecture/decisions/implementation-language.md` | Python for execution and the control plane, TypeScript for the UI |
| `architecture/decisions/workflow-definition-format.md` | Declarative definition format, templates, portability |
| `architecture/decisions/deployment-tenancy-and-promotion.md` | Environments, worker pools, egress, promotion by pointer, gate tiers |
| `architecture/decisions/identity-and-entitlement.md` | Workflow identities, delegation, approvals and approval tokens |
| `architecture/decisions/data-stores-and-evidence.md` | PostgreSQL, WORM object store, pgvector |
| `architecture/decisions/build-vs-adopt.md` | What is adopted and what is built |
| `architecture/decisions/ai-gateway.md` | Portkey behind a key-and-budget service |
| `architecture/decisions/chat-experience.md` | In-console chat and MCP Apps |
| `architecture/decisions/object-storage.md` | Storage adapter with Amazon S3 and Azure Blob Storage as first-class backends |
| `architecture/decisions/prompt-management.md` | Superseded 2026-10-08: shared text is an always-on skill (spec 11). Instructions stay on agent versions; no external prompt registry in phase 1 |
| `architecture/decisions/assurance.md` | Governance and testing as one system: one asset lifecycle, one Reviews queue with tier-set approval properties, one eval primitive with calibrated judges, one evidence bundle the model inventory reads |
| `architecture/decisions/auth-provider-seam.md` | Human sign-in: one AuthProvider seam with mock, oidc and firebase adapters; policy from the API |
| `architecture/decisions/agent-loop-library.md` | Agent loop library scored (superseded for Python: the kernel runs on Strands) |
| `architecture/decisions/execution-engine-seam.md` | Engine seam: Temporal preferred where allowed, LangGraph on PostgreSQL built first, one conformance suite |
| `architecture/decisions/fencing-and-timers.md` | Fencing the thread by lease generation; timers as a port with a fire endpoint; Temporal tests before a Temporal adapter |
| `architecture/decisions/database-support.md` | ADR-0017, decided: PostgreSQL and SQL Server 2025 (Azure SQL first in intent), MySQL dropped, and the rule every change follows |
| `architecture/decisions/template-copy-updates.md` | ADR-0018, proposed: a team's copy of a template takes updates field by field against a stored base, never rewriting a published version |
| `architecture/decisions/messages-during-a-reply.md` | ADR-0019, accepted: words a person sends while a reply runs are read before its next step, or sent after it |
| `console/chat.md` | Chat: the AI Elements blocks behind chat-blocks.tsx, untrusted replies, widget shapes and the registry, x-ops-shape, adding data not components |
| `console/agents-and-workflows.md` | User guide: what an agent is made of, chatting, agents as workflow steps, workflows as tools, when to use which |
| `deploy/fly.md` | Ops AI on Fly: one app per image in your Fly org, the shared Postgres, creating, deploying, connecting the model, logs, rolling back and the monthly cost |
| `deploy/database.md` | The database for a DBA: roles and who runs what, the baseline for a fresh install, guarded upgrades between releases, drift, the start check, roll back and the proof |
| `deploy/kubernetes.md` | Ops AI on Kubernetes: the Kustomize base per service and overlays, probes, per-service Secrets, the migrate Job, an outside PostgreSQL, install, upgrade and the kind proof |
| `deploy/compose.md` | Ops AI on Docker Compose against the bank's PostgreSQL: the images, what runs, the facts that shape it, running from a clean clone, connecting a model, secrets as files, upgrade, back up and logs |
| `deploy/devhost.md` | One container per developer on a shared machine: the repo's devcontainer, side databases and mail, Coder on Ubuntu, what is kept apart and what is not |
| `deploy/fly-staging.md` | Staging on one Fly machine: what runs, the facts that shape the image, the commands that create the app, first-run steps, deploy and roll back, and a local run |
| `deploy/demo-mailbox.md` | The mail server the court order demo uses on Fly: its two mailboxes, DNS records, the settings the demo needs, secrets, changing a password and the cost |
| `deploy/docs-site.md` | The docs site (`apps/docs`) on Vercel: project settings, the static build under `/docs`, and serving it at a path of another host |
| `deploy/release.md` | Releasing: a version pull request into develop, a candidate tag `vX.Y.Z-rc.N` on a develop commit deployed to staging, the pull request from `rc/X.Y.Z` into main, tagged, no merge-back; hotfixes; what each push or tag starts; the checks after; the branch protection to set |
| `deploy/converter.md` | The converter worker that draws Word files and decks as PDF pages: what it is, why it has no network access, turning it on in Compose and in the dev stack, the limits and the licence |
| `deploy/release-package.md` | The release package a client team installs from: `make release-package`, what it holds, the proof from the tarball alone, the facts that shape it and what pushing the images would need |
| `deploy/security-scanning.md` | Every security scan (CodeQL, Scorecard, the dependency check, the release image scan), the SBOM, signatures and build provenance on each release, the settings the owner switches on, and how to verify a release |
| `deploy/upgrade.md` | Upgrade an install to a new release with the script or by hand, how the schema check behaves, and roll back |
| `deploy/backup-and-restore.md` | Back up and restore the database, the stored files and the keys, with the script or by hand |
| `deploy/monitoring.md` | Check an install's health, read its logs, what to watch and how it scales |
| `deploy/install-guide.md` | Generated from `guide/install.md` and `guide/operate.md`, for a source clone (the package ships `deploy/package-install.md` as INSTALL.md instead): install with install.sh, then status, logs, upgrade, back up, restore and scaling |
| `deploy/install.md` | `./install.sh` from a clone: what it asks, what it does, the other commands (upgrade, backup, restore, status, logs, uninstall), what is proven, and the by-hand appendix |
| `deploy/client-install-guide.html` | The client architecture and install guide as one shareable page, generated from `guide/` by `scripts/docs/build_guide.mjs` |
| `guide/README.md` | The client guide's index: its sections in order and what each holds |
| `guide/quickstart.md` | Quickstart: install on one machine with the install script and the test model, sign in with `opsai`, run a first workflow and call it from Python |
| `guide/overview.md` | What Ops AI does, for whom, the platform map and the ideas it rests on |
| `guide/system-components.md` | Every container: purpose, port, what it stores and what it calls |
| `guide/how-work-flows.md` | A chat turn with a tool approval, a workflow with a human task, and a court order notice emailed to a team mailbox |
| `guide/build-with-ops-ai.md` | Developer landing: the example folders in order, how agents and workflows call each other, and the same operations on every surface |
| `guide/workflows.md` | Author, validate, publish and test-run workflows from the Python SDK, TypeScript SDK and `opsai workflows` |
| `guide/edit-a-workflow-step.md` | Open a workflow step in the console, read it in plain words, fix its problems and pick a field from an earlier step by name |
| `guide/schedule-a-workflow.md` | Set a schedule on a workflow's Schedule trigger in the console, read what its panel says, and put an agent on a schedule from its Channels tab |
| `guide/agents.md` | Author, publish and chat with agents from the SDK and `opsai agents` |
| `guide/examples/README.md` | Examples for builders: who each page is for, how to connect, and how to read the examples |
| `guide/examples/agents.md` | Agent examples per surface: create and publish, chat, knowledge, tools, test a draft, run modes, scoring with cases |
| `guide/examples/skills.md` | Skill examples per surface: write and publish, attach to an agent, pick for one reply, and the skill verbs |
| `guide/examples/workflows.md` | Workflow examples per surface: check, publish and run, a person's decision, an agent step, reading a run, refused starts |
| `guide/examples/step-by-step-skills.md` | Skills with numbered steps, rule checks, exits, approvals and sub-skills, and the skill written as text |
| `guide/examples/coming-from-other-frameworks.md` | 22 agent patterns from LangChain and LangGraph, the OpenAI Agents SDK and Strands, each with the Ops AI way and the features that are still upcoming |
| `guide/workflow-example-coverage.md` | Generated: every built node type and the Example that teaches it |
| `guide/agent-example-coverage.md` | Generated: every Agent Example and the capabilities it teaches |
| `guide/developer-surface-coverage.md` | Generated: API, Python, TypeScript, CLI and UI proof per lifecycle operation |
| `guide/data-and-database.md` | The entities, each service's tables, tenant and team isolation, files and knowledge, retention and the audit trail |
| `guide/security-and-governance.md` | Sign-in and SSO, roles, approvals, the tool gateway and allow-list, secrets, masking, hardening |
| `guide/tool-security-and-review.md` | Which tool changes go to Security review, when a call asks first, who decides, and every setting that changes it |
| `guide/models.md` | The AI gateway: aliases, keys, budgets, data sensitivity and the test model |
| `guide/reading-settings.md` | Read documents into fields: groups, lists and JSON Schema import, checks, the fast and accurate tiers, page images, cost per page, corrections and the fallback reasons |
| `guide/deployment-options.md` | Compose, Kubernetes, single- and multi-tenant, the network and sizing |
| `guide/install.md` | What to arrange before an install, then the install script's steps, included from `deploy/install.md` |
| `guide/install-cli.md` | The `opsai` command on its own: install from a clone, behind a company package mirror, or offline from a wheelhouse |
| `guide/operate.md` | Health, logs, upgrade and roll back, back up and restore, scaling, what to watch, key rotation |
| `guide/azure-sql.md` | Azure SQL: the scripts ready for review and what is still to come |
| `guide/apps.md` | Tools and apps: what an app, a tool and an account are, sandbox and live, reads and writes, where tools come from, who may do what |
| `guide/apps-setup.md` | Set up an app: its states, turning it on, the first time for a plugin's app, auth configs and secrets, a run waiting for a person, turning it off |
| `guide/whats-built-today.md` | Built, partial or planned, capability by capability |
| `guide/knowledge.md` | Knowledge: bases, sources, presets and sync settings, and what is not enforced yet |
| `guide/how-search-works.md` | How a knowledge base searches: keywords, meaning, how the lists are joined, rerank, weak matches, what search cannot do, and checking for a real embedding model |
| `guide/watch-a-folder.md` | Watch a folder: pick an app's folders, what arrives in Files, versions, failed files and what to do, Check now, stopping, and who may do it |
| `guide/human-tasks.md` | Human tasks and approvals: pausing for a person, task types, approval settings and their defaults |
| `guide/cases.md` | Cases: the record of one piece of work, opened by a workflow or the API, and what a case page shows |
| `guide/teams-and-access.md` | Teams and access: teams as the data boundary, the built-in roles, the roles grid and its limits |
| `guide/support.md` | The support contact (placeholder) |
| `guide/skills/ops-run.md` | Developer skill for Claude Code and GitHub Copilot (ops-run): run the stack on a laptop, in the devcontainer or on a shared VM, on the fake or OpenAI; generated into `.claude/skills/ops-run/SKILL.md` and `.github/prompts/ops-run.prompt.md` by `scripts/agent_skills.py` |
| `guide/skills/ops-docs-write.md` | Developer skill for Claude Code and GitHub Copilot (ops-docs-write): write a user page for the public docs site to the page pattern; generated into `.claude/skills/ops-docs-write/SKILL.md` and `.github/prompts/ops-docs-write.prompt.md` by `scripts/agent_skills.py` |
| `guide/skills/ops-docs-review.md` | Developer skill for Claude Code and GitHub Copilot (ops-docs-review): review a docs page as a new developer, operator, bank reviewer, writer and designer; generated into `.claude/skills/ops-docs-review/SKILL.md` and `.github/prompts/ops-docs-review.prompt.md` by `scripts/agent_skills.py` |
| `guide/skills/ops-docs-edit.md` | Developer skill for Claude Code and GitHub Copilot (ops-docs-edit): apply review findings and tighten a docs page; generated into `.claude/skills/ops-docs-edit/SKILL.md` and `.github/prompts/ops-docs-edit.prompt.md` by `scripts/agent_skills.py` |
| `guide/skills/ops-sample-team.md` | Developer skill for Claude Code and GitHub Copilot (ops-sample-team): install the sample team and walk the demo; generated into `.claude/skills/ops-sample-team/SKILL.md` and `.github/prompts/ops-sample-team.prompt.md` by `scripts/agent_skills.py` |
| `guide/skills/ops-tool-module.md` | Developer skill for Claude Code and GitHub Copilot (ops-tool-module): add a tool module, its secret and its host; generated into `.claude/skills/ops-tool-module/SKILL.md` and `.github/prompts/ops-tool-module.prompt.md` by `scripts/agent_skills.py` |
| `guide/skills/ops-workflow-step.md` | Developer skill for Claude Code and GitHub Copilot (ops-workflow-step): add a workflow step type; generated into `.claude/skills/ops-workflow-step/SKILL.md` and `.github/prompts/ops-workflow-step.prompt.md` by `scripts/agent_skills.py` |
| `guide/skills/usecase.md` | Developer skill for Claude Code and GitHub Copilot (`/usecase`): list, show, write, run and report use cases as plain user stories; generated into `.claude/skills/usecase/SKILL.md` and `.github/prompts/usecase.prompt.md` by `scripts/agent_skills.py` |
| `guide/skills/wf-builder.md` | Developer skill for Claude Code and GitHub Copilot (`/wf-builder`): describe a workflow, get one that runs on a named profile; generated into each tool's skill file by `scripts/agent_skills.py` |
| `guide/skills/wf-builder/rules.md` | The rules every workflow `/wf-builder` draws follows, beside the engine's own checks |
| `guide/skills/wf-builder/examples.md` | The seeded workflows `/wf-builder` adapts, generated from the seeds by `scripts/wf_builder_examples.py` |
| `guide/skills/ops-debug.md` | Developer skill for Claude Code and GitHub Copilot (ops-debug): find why a service fails; generated into `.claude/skills/ops-debug/SKILL.md` and `.github/prompts/ops-debug.prompt.md` by `scripts/agent_skills.py` |
| `guide/skills/ops-mirror.md` | Developer skill for Claude Code and GitHub Copilot (ops-mirror): work behind a company mirror; generated into `.claude/skills/ops-mirror/SKILL.md` and `.github/prompts/ops-mirror.prompt.md` by `scripts/agent_skills.py` |
| `guide/skills/ops-fix-the-class.md` | Developer skill for Claude Code and GitHub Copilot (ops-fix-the-class): fix every place with the same fault before committing a fix, and state the sweep in a `Siblings:` trailer; generated into `.claude/skills/ops-fix-the-class/SKILL.md` and `.github/prompts/ops-fix-the-class.prompt.md` by `scripts/agent_skills.py` |
| `guide/skills/ops-handback.md` | Developer skill for Claude Code and GitHub Copilot (ops-handback): a builder's last step, stop its preview, push, leave the lane's tree in place and pass `make agent-handback-check`; generated into `.claude/skills/ops-handback/SKILL.md` and `.github/prompts/ops-handback.prompt.md` by `scripts/agent_skills.py` |
| `guide/skills/ops-commit.md` | Developer skill for Claude Code and GitHub Copilot (ops-commit): pass the commit checks with a What's new entry; generated into `.claude/skills/ops-commit/SKILL.md` and `.github/prompts/ops-commit.prompt.md` by `scripts/agent_skills.py` |
| `guide/skills/ops-database.md` | Developer skill for Claude Code and GitHub Copilot (ops-database): switch the database; generated into `.claude/skills/ops-database/SKILL.md` and `.github/prompts/ops-database.prompt.md` by `scripts/agent_skills.py` |
| `guide/plugins.md` | Building a plugin: the manifest and request templates, paging, sign-in steps, settings, Python tools, knowledge sources, `opsai plugin validate` and `test`, and trying it on a local stack against a fake |
| `guide/plugins-install.md` | Installing a plugin (plugins folder, a built image's pins, a laptop and a box), turning it on for a team, the platform and team OAuth apps, several accounts, package apps and plugin updates |
| `guide/build-your-first-tool.md` | Build your first tool: a REST Tool on an App, a request with a form body, Mock then Real, to an agent that uses it; Mock and Real compared; what is not built yet |
| `console/page-plan.md` | Console pages and the rules every page follows |
| `console/standards.md` | Console UI standard: tokens, layout primitives, compose-from-shadcn, designed states, responsive, one-screen create, and the review checks |
| `console/ui-qa.md` | UI QA pass: one section at a time in a browser, checking what works, how easy it is and how it looks, with a findings table |
| `console/approved/channels/README.md` | The approved Channels screens, at 1280 and 400 px, which the real pages are built to |
| `console/approved/human-tasks/README.md` | The approved Human Tasks queue and task screens (layout A), at 1280 and 400 px, which /reviews is built to |
| `console/proposed/files/README.md` | The file page and Extract screens, at 1280 and 400 px, waiting for approval |
| `console/proposed/tasks/README.md` | The Human Task page beside wireframes A and B of the v2 design, at 1280 and 400 px, waiting for approval |
| `console/proposed/table-columns/README.md` | The shared data table's columns sized by kind, before beside after for Workflows, Runs, Files and Members at 1280 and 400 px |
| `console/proposed/run-status/README.md` | Run status from where a run ended and from the runs it started: failed and waiting runs before beside after, and the End step's Counts as, at 1280 and 400 px |
| `console/strategy.md` | Console strategy: thin UI over a generated SDK, per-page audit with verdicts, the agentic core slice, chat on the thread calls, what to stop |
| `console/tools-design.md` | Design of the tool module screens |
| `console/embedding-the-chat.md` | How a bank embeds the chat: widget deployment, the bank's session endpoint, the script tag, events, errors, security properties and a local test (built and planned parts marked) |
| `console/mailbox-demo.md` | The court order demo: showing it step by step, `make court-order-demo` that sets it up and checks it, by upload and by email, locally and on staging |
| `console/demo-script.md` | The demo, scenario by scenario: where to go, what to type and what the viewer sees, each proven by `make demo-walk` |
| `usecases/use-case-areas.md` | Use cases tab landing (draft): how to read a use case page, how to run one, the areas |
| `usecases/knowledge/written-and-pushed-knowledge.md` | uc-676 as a page (draft): written pages and pushed items become cited knowledge |
| `usecases/agents/agents-use-cases.md` | Every agent use case with what it proves, layers, state, merges and the SDK, CLI and MCP gaps |
| `usecases/knowledge/knowledge-use-cases.md` | Every knowledge use case with what it proves, layers, state, merges and the SDK, CLI and MCP gaps |
| `usecases/tools-and-apps/tools-use-cases.md` | Every tools and apps use case with what it proves, layers, state, merges and the SDK, CLI and MCP gaps |
| `usecases/tools-and-apps/an-app-key-never-comes-back.md` | uc-013 as a page (draft): an app's key reaches the system it calls and never comes back |
| `usecases/agents/draft-publish-and-chat-with-an-agent.md` | uc-018 as a page (draft): draft, test, publish and chat with an agent |
| `usecases/workflows/validate-apply-and-test-run-a-workflow.md` | uc-623 as a page (draft): check, save and test-run a workflow from a file |
| `usecases/workflows/sort-a-support-email-and-draft-the-reply.md` | uc-988 as a page (draft): sort a support email and check the draft's text |
| `usecases/workflows/read-an-invoice-file-into-fields.md` | uc-989 as a page (draft): read an invoice file and check the values read |
| `usecases/files-and-documents/read-a-filled-form-without-the-model.md` | uc-1002 as a page (draft): read a filled-in PDF form from its own fields and check each value names its form field |
| `usecases/files-and-documents/a-masking-team-never-reads-a-real-number.md` | uc-1320 (current): what a team that masks personal data, a service and another team read from a file's text, layout and fields |
| `usecases/people-and-access/invite-change-roles-and-remove.md` | uc-023 as a page (draft): invite people, change their roles, remove them |
| `usecases/README.md` | Use case registry: how to run, rules (scripted model only, PASS needs evidence), layout, exit codes |
| `usecases/index.md` | Generated index of every use case: id, area, short title, layers, doc (`make usecase-index`) |
| `usecases/agents-service/chat-turn-with-citation.md` | uc-001: chat turn with citation |
| `usecases/agents-service/test-an-agent-on-a-real-thread.md` | uc-247: A builder tests an agent on a real chat thread the server marks test |
| `usecases/agents-service/test-an-agent-in-its-page-panel.md` | uc-253: A builder tests an agent in the right panel of its page, with the chat page's components |
| `usecases/agents-service/typed-human-tasks.md` | uc-254: A builder copies a task type and an API caller opens typed Human Tasks |
| `usecases/agents-service/workflow-ai-steps.md` | uc-258 to uc-262: A workflow uses AI steps without a saved agent |
| `usecases/agents-service/task-assist.md` | uc-263: A typed task opens with task assist when the team turns it on |
| `usecases/agents-service/personal-data-masked.md` | uc-265: Personal data is masked in an agent's replies, stored messages and workflow step output |
| `usecases/tools-service/check-before-sending.md` | uc-266: A workflow's write is checked against the team's sending policy before it goes out |
| `usecases/agents-service/calculate-a-levy-amount-and-deadline.md` | uc-231: A Calculate step works out a court order's amount and deadline |
| `usecases/agents-service/write-tool-approval-step-up.md` | uc-002: write tool pauses and an approval resumes it |
| `usecases/agents-service/simple-workflow.md` | uc-003: simple workflow through the four thread calls |
| `usecases/agents-service/complex-workflow.md` | uc-004: complex workflow with fan-out, grade loop, review pause and send |
| `usecases/agents-service/pause-survives-restart.md` | uc-005: a pause survives a restart |
| `usecases/agents-service/sla-breach-escalates.md` | uc-006: SLA timer breach escalates |
| `usecases/tools-service/write-without-token-refused.md` | uc-007: a tool write without a token is refused |
| `usecases/tools-service/notify-a-webhook.md` | uc-230: A workflow step notifies an outside system's webhook with a case's data |
| `usecases/tools-service/connections-api-key.md` | uc-390: A tool signs in with an API key from its connection, by environment |
| `usecases/tools-service/connections-basic.md` | uc-391: A tool signs in with a username and password from its connection, by environment |
| `usecases/tools-service/connections-bearer.md` | uc-392: A tool signs in with a bearer token from its connection, by environment |
| `usecases/tools-service/connections-client-credentials.md` | uc-393: A tool signs in with an OAuth client ID and secret |
| `usecases/tools-service/connections-sign-in.md` | uc-394: A person signs a connection in once with the team's account |
| `usecases/tools-service/connections-certificate.md` | uc-395: A tool presents a client certificate from its connection |
| `usecases/tools-service/mcp-sign-in.md` | uc-396: A builder adds an MCP server behind OAuth and its tools run through the same executor |
| `usecases/tools-service/mock-answers.md` | uc-397: A workflow's tool step reaches its error and timeout ports on mock answers |
| `usecases/tools-service/mcp-server.md` | uc-410: An assistant lists and runs a team's read tools over MCP with an API key |
| `usecases/tools-service/manage-tool-modules.md` | uc-010: a builder creates, versions and approves a tool module, and it survives a restart |
| `usecases/tools-service/calls-through-the-registry.md` | uc-011: a tool call runs through the registry and is logged with its caller |
| `usecases/tools-service/import-tools.md` | uc-012: tools imported from OpenAPI and MCP, called only on hosts and ranges the tenant allows |
| `usecases/tools-service/secrets.md` | uc-013: a tool's credential is a secret, sent at call time and never returned |
| `usecases/tools-service/a-builder-adds-a-python-function-tool.md` | uc-531: a Python function tool runs sandboxed, reads bound tools through ops.call, hands a secret by name, and is stopped at an unbound tool, a socket, its time limit and its memory cap |
| `usecases/console/tool-lifecycle-end-to-end.md` | uc-055: James imports the bank, Nadia reviews, James grants, the agent reads and holds, Maya approves in Reviews, on the shared stack |
| `usecases/knowledge/knowledge-base-end-to-end.md` | uc-096: James creates a knowledge base, adds files and a page, watches them index (a scan fails with its reason), tests a question in the playground and retires the base |
| `usecases/console/new-row-shows-after-add.md` | uc-710: a Security admin adds a host to a full, sorted, searched Egress list and sees it first, marked New; a member reads the list |
| `usecases/console/edit-an-operation.md` | uc-090: James edits an operation's input in a form (a wrong-typed default refused on its field, an optional field minor, a required one major), sets step-up and access, and sees the secrets it reads as set or not |
| `usecases/agents/an-agent-with-three-tools.md` | uc-086: James stores the bank's keys as secrets, imports its OpenAPI document, Nadia approves it on the module page, a second version publishes, the agent reads and holds, Maya approves and the bank holds once; the call log names actor, approver and outcome |
| `usecases/console/chat-find-start-continue.md` | uc-087: James starts a chat from a suggested prompt, regenerates, stops a slow reply, retries a refused send, pages his chats by cursor and finds an old one by its question through server search |
| `usecases/console/chat-overrides-within-limits.md` | uc-091: the thread settings panel offers only what the agent allows; a switched-off tool is not offered; each turn records its settings; an attached PDF is cited by page |
| `usecases/console/stale-grants-removed.md` | uc-056: a grant whose operation is no longer offered shows in the grant dialog and saving drops it |
| `usecases/console/chat-act-in-thread.md` | uc-072: Maya gets a cited answer, approves a drafted wire hold in the thread after a step-up and rejects another with a reason |
| `usecases/console/knowledge-from-uploaded-pdfs.md` | uc-075: James creates a knowledge base with its owner, uploads a PDF into a file source, watches it index, asks an agent granted only that base and opens the citation and document; a second version shows on Changes |
| `usecases/console/advisor-helper-answers.md` | uc-078: the Advisor's Helper draws a customer's record and accounts, cites the product sheet by page and shows the comparison as a table |
| `usecases/console/branch-policy-answers.md` | uc-079: the Branch Policy agent cites the manual and fee schedule by page, says when the answer is not in the knowledge base, and cites version 2 after a replacement |
| `usecases/console/chat-thread-blocks.md` | uc-074: the chat thread draws a cited answer (citation button, no raw marker) and a tool card with AI Elements blocks |
| `usecases/console/widgets-through-chat.md` | uc-061: a granted agent's tool results stream in as widgets by shape (declared shape wins, unshaped stays a tool card) and survive a reload |
| `usecases/console/agent-presents-widgets.md` | uc-089: an agent with no tools shows a table and a stat through the built-in present tool; a shape present does not allow draws nothing |
| `usecases/console/agent-fills-widgets.md` | uc-095: an agent pins a widget on its page, fills it in chat, a button sends its reply, and it lays out its own from the catalogue |
| `usecases/console/forms-save-on-enter.md` | uc-097: James saves a new widget and a new guardrail with Enter; Cancel and Enter in a tag field save nothing; Enter on the sample-data account name saves nothing |
| `usecases/console/lists-page-on-the-server.md` | uc-098: James pages Guardrails and searches it, and each page and search is answered by agents-service |
| `usecases/console/dialogs-save-on-enter.md` | uc-110: Sam adds a host and a secret with Enter; Cancel in Add host sends no request |
| `usecases/console/files-page-on-files-service.md` | uc-112: James searches Files, sees what uses a file, downloads it and deletes an unused one; Priya places a legal hold |
| `usecases/console/pickers-search-the-server.md` | uc-113: James searches the agent page's knowledge picker for the 118th base and grants a tool; the version stores their ids |
| `usecases/console/viewer-sees-read-only-pages.md` | uc-099: Ravi, a viewer, sees no create button and opens an agent read-only; James, a builder, sees and edits them |
| `usecases/console/console-matches-page-plan.md` | uc-100: the Overview shows only what waits on a person, Agents has no Templates, Chat reaches All chats, and roles say reviewer |
| `usecases/console/lists-preview-and-versioned-saves.md` | uc-106: a 25-row list is one Tab stop per row; Settings shows Preview beside real services and Egress does not; Enter in Storage saves no version and the Save button does |
| `usecases/console/widget-edited-with-forms.md` | uc-103: James adds a widget field, its sample and a caption bound to it with forms; the saved template keeps the JSON limits |
| `usecases/console/guardrail-record-page.md` | uc-104: James saves and publishes v2 on a guardrail's page, sees both versions, and pins v1 on an agent |
| `usecases/console/storage-settings-per-purpose.md` | uc-105: Sam adds a storage credential that is never shown again, points chat attachments at their own target, and a target that fails its test is refused |
| `usecases/console/chat-budget-continue.md` | uc-108: James's chat pauses on a one-call budget, he continues it; Priya, an admin, raises hers; the wrong person is refused |
| `usecases/console/widget-embed-second-origin.md` | uc-109: James embeds an agent from its Channels tab; Maya chats through the snippet on the intranet origin; another origin is refused |
| `usecases/console/role-hidden-run-and-review-controls.md` | uc-123: a viewer sees no run button on a workflow; a builder does |
| `usecases/agents-service/extract-from-file.md` | uc-124: an Extract from file step reads an invoice into cited, scored fields; invented quotes, high thresholds and the tenant floor go to review; a scan without OCR is unreadable |
| `usecases/agents-service/email-starts-a-workflow.md` | uc-150 and uc-151: an email with a PDF in a watched mailbox starts one workflow run with the PDF in Files, a redelivery starts none; Email received is set up on the canvas |
| `usecases/agents-service/imap-mailbox-starts-a-workflow.md` | uc-192: an email with a PDF in an IMAP mailbox starts one workflow run through tools-service; the password is a Secrets-page secret |
| `usecases/agents-service/connect-a-mailbox.md` | uc-199: a builder connects a team mailbox on Channels > Email, tests it, binds a workflow, pauses and resumes it |
| `usecases/agents-service/reply-from-a-team-mailbox.md` | uc-200: a send_reply naming a team mailbox leaves from its own sender, for the calling team only |
| `usecases/agents-service/start-a-workflow-per-item.md` | uc-209: a Start workflow step starts a child workflow for each item of a list |
| `usecases/agents-service/levy-on-the-runner.md` | uc-210: a court order notice runs on the workflow runner from its mailbox |
| `usecases/agents-service/mailed-documents-become-cases.md` | uc-223: documents emailed to a team mailbox become cases, and the sender gets a reply |
| `usecases/agents-service/team-default-agent.md` | uc-128: chat starts on the team's default agent, which asks specialists |
| `usecases/agents-service/agent-test-shows-steps.md` | uc-133: a test reply shows the knowledge searched and cited, the tools called and where it would pause |
| `usecases/agents-service/agent-remembers-each-person.md` | uc-134: an agent remembers each person, who lists, corrects, exports and forgets what it keeps |
| `usecases/agents-service/people-manage-agent-memory.md` | uc-135: people see, correct, forget and export what an agent remembers, from the chat |
| `usecases/console/embed-agent-chat-from-console.md` | uc-136: embedding an agent's chat works end to end from the console |
| `usecases/console/publish-review-applies-at-once.md` | uc-137: a changed publish review setting applies to the next tool module publish |
| `usecases/console/record-pages-follow-record-flags.md` | uc-138: knowledge, source and file pages follow each record's own flags |
| `usecases/console/cases-console.md` | uc-139: the console works cases |
| `usecases/console/demo-walk.md` | uc-140: the demo walk on the shared stack |
| `usecases/console/activity-page.md` | uc-141: the one Activity page on /v1/activity |
| `usecases/console/channels-real.md` | uc-142: Channels on real data, checked against /v1/channels |
| `usecases/console/tool-access.md` | uc-143: Access › Tool access on tools-service's grants list |
| `usecases/console/file-extraction.md` | uc-227: a file opens on its own page, Extract reads it with a document type, and Files says how each file was read |
| `usecases/console/start-run-and-records.md` | uc-228: the start-run dialogs, a run page and a case page, with screenshots for a before-and-after comparison |
| `usecases/console/access-roles-and-checks.md` | uc-267: an admin reads Access › Roles and a built-in role's grid read-only, a member's access beyond their team role on Members, and a person's effective access with the role behind each action |
| `usecases/console/demo-team-shows-each-once.md` | uc-450: on staging the demo team's Open cases and run picker show each record once, and Dispute Desk finds Marcus Bell's Coastal Air charge at the bank |
| `usecases/console/pages-wait-for-the-team.md` | uc-505: a sign-in straight to a case loads for the person's own team, and a record in another team says not found, or in another team, with a switch |
| `usecases/console/whats-new.md` | uc-510: What's new in the sidebar lists what changed in plain words, with Coming next, and its dot clears once opened |
| `usecases/console/chat-home.md` | uc-469: an approver lands on Chat's home, asks what needs them, approves a task from its card, and sees the run move on |
| `usecases/console/chat-first.md` | uc-552: a person lands on Chat with hints from their work, finds Overview, their chats and every page in one folding sidebar, and keeps their draft when the session ends |
| `usecases/console/phone-and-desktop.md` | uc-562: one page per class of the console UI sweep at phone and desktop widths, and the sweep's counts before and after |
| `usecases/console/human-tasks-queue.md` | uc-460: Human Tasks as queue and task, grouped by case, a decision panel that keeps Decide in view, All tasks for the table |
| `usecases/console/every-page-has-the-header.md` | uc-264: every sidebar route and one record of each kind render the shared page header; the runtime half of check-standards rule 12 |
| `usecases/console/services-unreachable.md` | uc-404: a link to a missing task says so; a session ended elsewhere goes back to sign-in keeping the page; with the run's platform-service stopped, one shell screen says the services are out of reach, with Try again |
| `usecases/console/case-page-assembled.md` | uc-256: a case opened by a configured workflow shows its header, what is left, fields in the case type's order, the drafted action, linked records and activity from one case request; All runs and All emails open Activity with that case's rows alone; approved, the action reads approved |
| `usecases/console/pdf-scripts-never-run.md` | uc-398: a crafted PDF carrying open-action, link and form-field scripts is drawn by the file viewer and none of its scripts run; the worker loaded is PDF.js 6.2.108 or later |
| `usecases/console/table-column-kinds.md` | uc-257: tables size each column by what it holds, with names trimmed to one line, numbers right-aligned, a dash for an empty cell and the name pinned on a phone |
| `usecases/console/shell-real-data.md` | uc-232: the sidebar's workspace name and Tools › Workflows come from the services, and the header does not repeat it, not the mock |
| `usecases/console/run-with-files.md` | uc-233: Start run is a form from the trigger's input schema, with files uploaded or picked |
| `usecases/console/agent-channels.md` | uc-130: an agent's Channels tab shows its chat default, embeds with sites, keys and usage, and calling workflows; an embed retires for good |
| `usecases/console/agent-shows-every-widget-kind.md` | uc-132: the agent shows every generic widget kind in a chat, each drawn once from its schema-checked data |
| `usecases/console/widget-mint-keys.md` | uc-116: James creates an embed's mint key, the secret shown once; the server mints with it; revoked, it mints nothing; a viewer sees no key controls |
| `usecases/console/embedded-chat-on-a-bank-page.md` | uc-119: a bank page opens the full chat through the loader and the embed app; a hold waits for Human Tasks; forged messages and unlisted pages refused |
| `usecases/agents-service/widget-mint-and-approve.md` | uc-117: the bank's server mints with the deployment's key, the chat's hold is decided through Reviews, team and revoked keys refused |
| `usecases/console/widgets-by-shape.md` | uc-073: every chat widget shape draws with its default renderer on /dev/widgets, switches between chart and table, and records approve and submit |
| `usecases/console/write-approval-policy.md` | uc-059: a builder sets a write's approvers, approving team and self-approval in the operation sheet, and the operation shows them |
| `usecases/console/chat-read-only-for-others.md` | uc-058: another person's chat stays private; a teammate gets 404 and the owner keeps the message box |
| `usecases/console/chat-holds-in-reviews.md` | uc-057: a write held in a chat appears in Reviews marked From chat and is approved there |
| `usecases/console/levy-cases-decided.md` | uc-077, retired: the v1 court order run's cases decided from the console |
| `usecases/console/import-presets-access.md` | uc-054: import presets Read for GET and Write otherwise, warns when a spec has no auth, and asks for no connection |
| `usecases/console/workflow-access-approved-by-another-person.md` | uc-053: Approve compares the signed-in person with the requester; James requests, Priya approves |
| `usecases/console/access-is-read-or-write.md` | uc-052: no console control or badge offers a "Moves money" class; access is Read or Write |
| `usecases/console/sub-pages-in-the-sidebar.md` | uc-047, retired: sidebar sub-pages as rows, removed from the console on 2026-11-12 |
| `usecases/console/console-areas.md` | uc-723: the sidebar lists every area as an open section; area tabs only with the area_tabs flag |
| `usecases/console/console-areas-server-facts.md` | uc-722: the seeded people hold the cells the areas are built from, and the tool-call list shows one call by its id |
| `usecases/console/tool-workbench.md` | uc-101: an operation on its full-width workbench; draft mock and transform, a secret typed for one run, the request sent masked, the mock staged for review |
| `usecases/console/secrets-in-one-place.md` | uc-107: Settings > Secrets lists the operations each secret serves, a rotation reaches them all, a delete in use is refused, and a team scope is enforced by the gateway |
| `usecases/console/sample-data-pages-say-so.md` | uc-125: a page the mock stores shows "Sample data, changes aren't saved" and cannot be saved, while a live setting keeps its value after a reload |
| `usecases/console/layout-rules-sweep.md` | uc-127: fields lighter than the page, the widget definition splits with a handle, tab labels fit, and record lists start with select-all and an id column |
| `usecases/console/settings-tree-live.md` | uc-152: settings has its own sidebar with Find, and each moved page answers at its new route while the old route redirects |
| `usecases/console/policies-page.md` | uc-170: Govern > Policies lists the workspace policies from platform-service; a Security admin saves one, a builder may change the ones his role covers |
| `usecases/console/run-on-the-canvas.md` | uc-115: a run opens on its workflow's canvas with each step marked passed, failed or skipped, and a step's input and output one click away |
| `usecases/console/workflow-canvas.md` | uc-121: the workflow editor's canvas fills the page with the sidebar collapsed, at a readable zoom, with floating controls, checks and minimap |
| `usecases/console/workflow-drafts-and-versions.md` | uc-761: the workflow editor saves a working copy with no version, publishes past listed problems, and compares and restores versions |
| `usecases/console/workflow-editor-saves-only-changes.md` | uc-1404: the workflow editor saves only what a person changed and stores each undo |
| `usecases/console/paused-agent-stops-a-publish.md` | uc-1405: Publish names a paused agent a workflow runs, and clears once it is resumed |
| `usecases/console/skill-editor-saves-by-itself.md` | uc-1406: the skill editor saves a field when it is left and a change after 3 seconds |
| `usecases/console/edit-steps-in-a-sheet.md` | uc-122: a workflow step and the trigger open in a sheet beside the canvas, and steps are added from a panel with a tab per group and a search |
| `usecases/console/start-run-form.md` | uc-445: Start a run opens the chosen workflow's form at once, names fields by their titles, offers choices as selects, and uploads or picks a file |
| `usecases/console/start-from-the-trigger.md` | uc-466: Start run draws the trigger's start form; a test email runs as a mailbox email does; Files starts a workflow with a file |
| `usecases/console/follow-an-email-run.md` | uc-477: an email-started run's page tells the email, the read beside the document and a row per run it started with its case and Human Task |
| `usecases/console/case-story.md` | uc-500: a case says what is left, how its work began and what happened, for a card dispute, a notice by email and a case opened by hand |
| `usecases/console/steps-in-sentences.md` | uc-508: Activity, a Human Task, the case list and the run page read a hold's steps in sentences, by name, with the outcome in words |
| `usecases/console/real-pages-not-mocks.md` | uc-517: the console has no preview mock pages; the pieces they drew that the real pages lacked are built |
| `usecases/console/wait-for-long-work.md` | uc-525: a workflow waits for long-running work and carries on when it finishes |
| `usecases/console/workflow-canvas-layout.md` | uc-486: workflow steps laid out with gaps and port order, lines routed around steps and again on drop |
| `usecases/console/screen-speed.md` | uc-560: each request's http.request line, and with OPS_REQUEST_TIMING on its Server-Timing, one request id across services and in the error envelope; screens open from saved data, wiped on sign-out and team switch |
| `usecases/console/connect-every-system.md` | uc-580, superseded by uc-607: kept for the record; its steps moved to uc-607 |
| `usecases/console/connect-apps.md` | uc-607: a team connects apps from one catalog; a catalog of apps, Connect in a small window, and an app's page where a person connects their own account |
| `usecases/tools-service/module-traffic-from-real-calls.md` | uc-042: a module's call counts, error rate, p95 and activity come from the gateway's call log |
| `usecases/tools-service/security-decides-a-module-review.md` | uc-040: only Security's approver decides a module's security review, from Reviews or the module page |
| `usecases/tools-service/tool-module-details-page.md` | uc-015: the tool module details page, test panel beside the tabs and executions with their caller |
| `usecases/agents-service/decide-paused-workflow.md` | uc-008: a paused workflow is decided from the console (api, ui) |
| `usecases/agents-service/self-approval-refused.md` | uc-009: self-approval is refused |
| `usecases/agents-service/agent-create-publish-chat.md` | uc-018: create, edit, publish an agent and chat with it |
| `usecases/agents-service/workflow-draft-publish-start.md` | uc-019: create a workflow from draft JSON, validate, test, publish and start it |
| `usecases/agents-service/chat-starts-a-workflow.md` | uc-020: chat starts a workflow |
| `usecases/agents-service/approval-outlives-its-token.md` | uc-027: an approval outlives its token |
| `usecases/agents-service/agent-runs-on-its-model.md` | uc-028: an agent runs on the model its publisher chose |
| `usecases/agents-service/agent-calls-registry-operations.md` | uc-048: an agent is granted a published tools-service operation and calls it through the gateway |
| `usecases/agents-service/write-approval-policy.md` | uc-049: a write runs only after as many distinct people as its operation's policy names approve it |
| `usecases/agents-service/levy-from-mailbox.md` | uc-076, retired: the v1 court order flow from the mailbox deployment; uc-210 replaces it |
| `usecases/agents-service/workflow-runner-basic-nodes.md` | uc-081: basic workflow nodes run through the queue and survive a worker crash |
| `usecases/agents-service/agent-runs-a-workflow-by-search.md` | uc-084: an agent finds a workflow with search_tools and runs it; its agent step answers by schema |
| `usecases/agents-service/an-agent-finds-its-tool-by-search.md` | uc-610: An agent with many tools finds the one it needs by searching, and runs it through the same checks |
| `usecases/tools-service/an-agent-reads-a-team-file.md` | uc-613: An agent reads a team's file and a document's fields by its type, and never another team's |
| `usecases/agents-service/agent-guardrails-blocked-topics.md` | uc-085: an agent refuses a blocked topic before answering, through a guardrail it pins by version |
| `usecases/kb-service/knowledge-cited-answers.md` | uc-080: uploaded PDFs indexed by page and section; a granted agent cites them in chat; a replaced document leaves a change row |
| `usecases/knowledge/add-documents-from-files.md` | uc-129: Add documents on a base uploads to Files or picks from it; both index and Files keeps them referenced |
| `usecases/knowledge/add-data-in-four-ways.md` | uc-1306: Add data source offers four ways, each dialog says what became of what was added, and a new base opens when a file fails |
| `usecases/knowledge/sync-progress-and-failures.md` | uc-1400: a source's page says what is running, which files failed and why, and Try again reads only those; a viewer sees it without the button |
| `usecases/kb-service/people-and-services-read-knowledge-usage.md` | uc-399: People and services read knowledge usage, refs, search and workflow refs on one route each |
| `usecases/files-service/file-lifecycle.md` | uc-093: James stores a PDF through files-service's proxy route; download waits for the scan hook; Priya holds it and delete is refused; released, it deletes |
| `usecases/files-service/file-team-boundary.md` | uc-094: another team's admin gets 404 on every files-service route for a file it does not own; another tenant's service gets 404 |
| `usecases/files-service/a-file-is-read-with-detect.md` | uc-331: A file is read with Detect from the Files page |
| `usecases/files-service/file-page-preview.md` | uc-629: A file's page shows its preview or says why not |
| `usecases/tools-service/failure-side-and-real-reads.md` | uc-038: a failed tool call says which side failed, and a test call reaches the real system |
| `usecases/platform-service/sign-in-and-sessions.md` | uc-021: sign in, session, refresh with rotation, sign out |
| `usecases/platform-service/password-sign-in-and-reset.md` | uc-160: a mailed reset link sets a hashed password once and ends the old sessions |
| `usecases/platform-service/oidc-sign-in-creates-a-chat-user.md` | uc-161: a first OIDC sign-in makes one chat-only member; the console offers SSO for the email |
| `usecases/platform-service/saml-sign-in-and-step-up.md` | uc-162: SAML sign-in, and a step-up at the same provider that must ask again |
| `usecases/platform-service/saml-group-grants-and-removal.md` | uc-711: leaving a provider group ends only the membership that group gave |
| `usecases/platform-service/a-new-workspace-chats-and-writes.md` | uc-949: a new workspace chats and writes with no extra setup; the first admin is asked for a model key |
| `usecases/platform-service/company-sign-in-required-and-break-glass.md` | uc-712: company sign-in required, with a break-glass Security admin |
| `usecases/platform-service/saml-test-sign-in.md` | uc-713: an admin tests a company provider before anyone signs in through it |
| `usecases/platform-service/mcp-company-sign-in.md` | uc-733: a person connects an assistant to a team's MCP address with their company sign-in; a console token, another address and a person who left the team are refused |
| `usecases/platform-service/wrong-sign-in-provider-refused.md` | uc-163: a password in an SSO-only workspace, another provider's answer and a reused code are refused |
| `usecases/platform-service/workspace-admins-manage-teams.md` | uc-164: workspace admins create, rename, archive and restore teams; an archived team leaves tokens |
| `usecases/platform-service/workspace-security-default-teams-and-groups.md` | uc-212: a workspace sets its security and default teams; SSO groups map new people to teams |
| `usecases/platform-service/sign-in-providers-and-domain-proof.md` | uc-213: a Security admin sets an OIDC provider on Settings > Sign-in; its domain routes sign-in only once its DNS TXT record is verified |
| `usecases/platform-service/wrong-passwords-lock-sign-in.md` | uc-214: five wrong passwords lock sign-in and step-up; reset mail is capped and a reset ends the lock |
| `usecases/platform-service/saml-signed-requests-and-encrypted-assertions.md` | uc-215: SAML with signed requests and encrypted assertions; another key, old key transport and a plain assertion refused |
| `usecases/platform-service/role-viewer.md` | uc-216: a person invited as a viewer reads the team's work and changes none of it |
| `usecases/platform-service/role-builder.md` | uc-217: a person invited as a builder builds agents and asks to publish, and decides nothing |
| `usecases/platform-service/role-reviewer.md` | uc-218: a person invited as a reviewer decides a builder's publish request and edits no agent |
| `usecases/platform-service/role-admin.md` | uc-219: a person invited as an admin invites, changes roles and removes members in their team only |
| `usecases/platform-service/role-security-admin.md` | uc-220: a person invited as a Security team admin sets sign-in and policies; the right moves with the team |
| `usecases/platform-service/members-and-roles.md` | uc-023: invites, role changes, the last admin, and a removal that ends sessions and keys |
| `usecases/platform-service/audit-log.md` | uc-025: every member write leaves one entry, and a viewer cannot read them |
| `usecases/platform-service/anonymous-and-dev-boundary.md` | uc-026: no route but the public ones answers without credentials |
| `usecases/platform-service/signed-in-across-make-up.md` | uc-111: a person stays signed in when make up brings the stack up again on newer code; the database migrates in place |
| `usecases/platform-service/roles-and-permissions.md` | uc-118: an admin reads the built-in roles and their grids, what a person may do in shared teams, and a role change reaching the next token |
| `usecases/tools-service/workflow-approvals-use-agents-service-workflows.md` | uc-041: Workflow approvals use agents-service workflows |
| `usecases/models-service/an-alias-reaches-the-fake-openai.md` | uc-060: An alias reaches the fake OpenAI or the real one by its connection's base URL |
| `usecases/agents-service/agent-limits-published.md` | uc-088: A builder sets the limits callers override within and publishes them with the agent |
| `usecases/agents-service/workflow-lifecycle-and-forms.md` | uc-092: a builder edits every built step type in its form, publishes through review, runs live to the End output, pauses, resumes and cancels a run |
| `usecases/agents-service/publish-review-policy.md` | uc-114: An admin decides which publishes need a review: never publishes at once, always opens a review, a builder cannot change it |
| `usecases/agents-service/a-person-corrects-a-document-read.md` | uc-224: A person corrects a document read in Human Tasks and sees the reply and cases |
| `usecases/agents-service/a-file-is-extracted-and-purged.md` | uc-244: Extract on a file saves what was read, and deleting the file purges it |
| `usecases/documents-service/builders-manage-document-types.md` | uc-243: Builders manage document types, versions, samples and test runs in the console |
| `usecases/documents-service/every-fixture-is-read-end-to-end.md` | uc-250: Every fixture of four document types is read end to end |
| `usecases/agents-service/a-reviewer-takes-a-workflow-human.md` | uc-225: A reviewer takes a workflow Human Task and sees its deadline |
| `usecases/agents-service/a-guarded-answer-streams-and-is-replaced.md` | uc-229: A guarded answer streams as it is written and is replaced when its check fails |
| `usecases/agents-service/every-shape-of-email.md` | uc-226: A mailbox workflow takes every shape of email |
| `usecases/agents-service/a-team-s-mailbox-runs-end.md` | uc-245: A team's mailbox runs end to end: connected and tested in the console, bound through a review, a PDF read, checked and decided by a person, a case opened, the reply sent from the mailbox, a redelivery ignored |
| `usecases/agents-service/a-mixed-levy-email-is-read.md` | uc-246: A mixed court order email is read by kind in parallel: a case and a webhook per document, a person checks the doubtful read, and the sender gets a reply |
| `usecases/agents-service/a-hold-on-a-customer-s.md` | uc-248: A hold on a customer's account: matched, worked out, approved in time or by a supervisor after the deadline, placed, noted on a case, and the outside system told |
| `usecases/agents-service/a-complaint-email-is-triaged-attachments.md` | uc-249: A complaint email: each attachment recognised and its read kept, the complaint read and triaged by an agent, a case by urgency, a hold started, and an approved reply |
| `usecases/agents-service/a-case-reads-assembled.md` | uc-251: A case reads assembled: typed fields in its case type's order, what it waits on and the drafted action, its run, workflow and file; approved on the task page, the action reads approved |
| `usecases/agents-service/archive-a-workflow.md` | uc-252: A builder archives a workflow: it starts no run and leaves both lists, its run kept; restored, it serves its live version again |
| `usecases/agents-service/branches-join.md` | uc-400: A workflow's branches join before the next step, the step after the Join running once |
| `usecases/agents-service/step-output-shapes.md` | uc-401: A workflow's step outputs are known before it runs, and a misspelt mapping is warned |
| `usecases/agents-service/step-sheet-plain-words.md` | uc-512: A workflow step reads in plain words, with what it receives and a field picker |
| `usecases/agents-service/wait-for-children.md` | uc-402: A workflow waits for its children and uses their results |
| `usecases/agents-service/wait-and-reminders.md` | uc-403: A workflow waits for a time or date and reminds a person |
| `usecases/agents-service/an-account-admin-sees-every-background-process.md` | uc-516: An account admin sees every background process and what it did |
| `usecases/agents-service/another-team-s-records-answer-not.md` | uc-526: Another team's records answer not found |
| `usecases/models-service/an-account-admin-saves-a-model.md` | uc-532: An account admin saves a model provider key on Settings and a model call signs in to the provider with it; no other person sees or sets one |
| `usecases/models-service/a-refused-model-call-says-what-to-do.md` | uc-720: A refused model call in chat says what went wrong with the provider and what to do, worded for an admin or a member |
| `usecases/tools-service/a-connected-app-writes-at-once.md` | uc-721: A connected app writes at once; a team admin turns asking on per team or per app |
| `usecases/console/an-admin-decides-approvals-with-one-switch.md` | uc-730: A team admin decides whether agents ask before changing an app with one switch on Approvals, and a test-account checkbox under Advanced |
| `usecases/models-service/a-team-connects-azure-openai.md` | uc-605: A team runs its agents on its own Azure OpenAI resource, set on Settings or at install, and calls stay in its region |
| `usecases/tools-service/per-person-sign-in.md` | uc-558: people connect their own Salesforce account; a call acts as the person who asked |
| `usecases/tools-service/agents-query-salesforce-many-ways.md` | uc-581: an agent queries Salesforce seven ways, a page at a time, and nothing it types changes a query |
| `usecases/tools-service/meeting-log-saves-both-or-neither.md` | uc-668: a meeting log saves the client's opportunity and its note together, or neither |
| `usecases/tools-service/connectors-for-people.md` | uc-671: connectors for people: one row per app, an app off for the team, a per-chat connector set |
| `usecases/tools-service/a-team-turns-on-the-salesforce.md` | uc-564: a team turns on the Salesforce plugin; its agents work cases and cite its articles |
| `usecases/tools-service/plugin-sign-in-methods.md` | uc-588: a developer's plugin signs in every way a system asks (none, API key, password, token, OAuth client, each person, client certificate) |
| `usecases/tools-service/plugin-sign-in-with-a-certificate.md` | uc-583: a team connects a system that allows only certificate sign-in (an Entra app's signed assertion, a Google or DocuSign signed JWT grant) |
| `usecases/tools-service/plugin-manifest-fields.md` | uc-584: a plugin sends the headers, forms, sign-in steps and limits a system needs (headers, form bodies, basic client auth, sign-in parameters, a lookup after sign-in, amount limits) |
| `usecases/tools-service/plugin-updates.md` | uc-609: a team reviews a plugin update before its tools change (each team keeps its version, the review, who uses each tool, the take) |
| `usecases/agents-service/memory-follows-a-person-across-a.md` | uc-561: Memory follows a person across a team's agents and they take it back |
| `usecases/agents-service/run-outcomes.md` | uc-567: every workflow run ends with a clear outcome: Stuck with Retry, uncertain writes, outages, set-aside emails |
| `usecases/agents-service/plugin-templates.md` | uc-590: a team installs a plugin's agent, skill, workflow and document type as its own copies |
| `usecases/platform-service/a-developer-installs-the-sample-team.md` | uc-563: A developer installs the sample team with one command, and a second run makes nothing |
| `usecases/agents-service/a-sql-server-install-migrates-agents.md` | uc-565: A SQL Server install migrates agents to the head |
| `usecases/agents-service/agents-starts-and-a-chat-turn-saves-its.md` | uc-566: Agents starts and a chat turn saves its checkpoint |
| `usecases/agents-service/document-workflows.md` | uc-568: document workflows: full-text and proposed reads, hosted forms, CSV batches, describe-to-build |
| `usecases/tools-service/a-developer-builds-a-rest-tool.md` | uc-611: A developer builds a REST tool and runs it for real |
| `usecases/tools-service/an-install-turns-a-feature-on.md` | uc-612: An install turns a feature on or off from its config |
| `usecases/platform-service/a-developer-calls-any-api-as.md` | uc-614: A developer calls any API as a standard dev user |
| `usecases/tools-service/a-team-admin-sets-its-own.md` | uc-615: A team admin sets its own app credential and tests it with their account |
| `usecases/tools-service/usage-shows-only-this-team-s.md` | uc-616: Usage shows only this team's tool calls and whom each ran as |
| `usecases/tools-service/an-app-that-fails-says-why.md` | uc-617: An app that fails says why: an expired account, a run waiting for a person's account, an unknown host |
| `usecases/tools-service/chat-never-asks-whose-login.md` | uc-790: A chat user never chooses between their own login and the team's |
| `usecases/tools-service/turning-an-app-off-names-its.md` | uc-618: Turning an app off names its users, a leaver loses their accounts, and Replace rotates a key |
| `usecases/agents-service/a-new-team-s-assistant-answers.md` | uc-619: A new team's assistant answers from its knowledge and files |
| `packages/README.md` | Index of the shared libraries that have a page |
| `packages/usecase-bdd/overview.md` | Use cases as Gherkin stories: targets, per-story report, exit codes, tags, differences from the design |
| `packages/usecase-runner/overview.md` | Use case runner: modules, verdict, exit codes, tests |
| `architecture/dependencies.md` | Every third-party Python package in the lock, and each service's, with version, licence, native code and network behaviour (generated by `make sbom`, checked by `make verify`) |
| `diagrams/README.md` | The architecture diagrams: one YAML data file each, the SVG exported from it for GitHub, and the data format the docs site draws them from |
| `architecture/make.md` | How make is organised: root orchestration, fragments by concern, the service verb set, env names, ports, one stack per machine and `make review`, the daily commands |
| `architecture/cloud-boxes.md` | Warm cloud boxes: a pool of two Fly Sprites (ops-ai-box-1, ops-ai-try), each with its own checkout and stack behind one address; the box-up, box-check, box-sleep, box-stop and box-reset commands, and box-base, box-branch and box-usecases, which bring any branch up from a saved base checkpoint and run use cases in a box |
| `architecture/embedded-chat.md` | Embedded chat for customers: the design, the identity options and the recommendation |
| `services/README.md` | The eight services as cards, the sections every service page holds, and the commands that work in every service folder |
| `services/agents-service/overview.md` | Agents service: what it owns, ports, isolation, secrets, calls and events; how to run it alone; graphs, cases, activity, channels, memory and attachments; where it differs from the specs |
| `services/agents-service/design.md` | Agents service design for Human Tasks: the flow from pause to decision, the reviews routes with `group=case`, the data they read, the decide sequence |
| `services/agents-service/chat-streaming.md` | Chat streaming: the SSE events, `replace`, and the audit record of a withdrawn answer |
| `services/agents-service/experiments/own-checkpointer.md` | E0: own LangGraph checkpointer on asyncpg with tenant row-level security |
| `services/agents-service/experiments/pause-survives-graph-change.md` | E1: a paused thread survives a graph change by version pinning |
| `services/agents-service/experiments/leases-and-sweeper.md` | E2: thread leases and a sweeper continue a crashed run |
| `services/agents-service/experiments/memory-decisions.md` | Memory decisions: does the extraction prompt choose new, same, replaces or conflicts well (real run not done) |
| `services/agents-service/experiments/fencing.md` | E2b: fencing every write a stale lease owner can make |
| `services/agents-service/experiments/fence-on-takeover.md` | E2c: raising the tools-service fence when agents-service takes a thread over |
| `services/agents-service/experiments/conformance-suite.md` | E9: the execution-engine conformance suite on the LangGraph adapter, with its two open gaps |
| `services/agents-service/experiments/gateway-approval-token.md` | E3: tool gateway with OPA and approval tokens bound to the input |
| `services/agents-service/experiments/checkpoint-growth.md` | E4: checkpoint growth |
| `services/agents-service/experiments/checkpoint-per-version.md` | Checkpoints per channel version against whole-state checkpoints: measured, not adopted |
| `services/agents-service/experiments/timers-and-sla.md` | E5: durable SLA timers and a poller for human steps |
| `services/agents-service/experiments/chat-turn-latency.md` | E8: chat turn latency and the platform's overhead |
| `services/agents-service/experiments/models-service-hop.md` | E13: what routing a turn through models-service adds |
| `services/agents-service/experiments/cost-and-budgets.md` | E12: usage per model call, thread budgets that pause for a person, metering overhead |
| `services/agents-service/experiments/mailbox-adapter.md` | E6: mailbox adapter turning Graph delta mail into threads and runs without duplicate cases |
| `services/agents-service/experiments/approval-trust.md` | Approval trust: RFC 8785 hashes, verified step-up, distinct approvers and the self-approval setting |
| `services/agents-service/experiments/events-and-resume.md` | Events and resume: the thread event log, re-attach, team stream, and reviews resumed only through decide |
| `services/agents-service/experiments/chat-on-graph.md` | Console chat as a facade over agent_wrapper threads: a message is a run, approvals go through decide, the old chat tables are dropped |
| `services/agents-service/workflow-node-coverage.md` | Which seeded workflow runs each node type and which use-case check proves it (customer_hold uc-248, complaint_triage uc-249) |
| `services/kb-service/overview.md` | kb-service: knowledge bases with owners, file sources, sync into page and section passages, full-text retrieval, changes, and what is not built |
| `services/kb-service/experiments/meaning-threshold.md` | Meaning threshold: where the meaning lane's floor sits, from real embeddings |
| `services/kb-service/experiments/sample-base.md` | Sample project base: 48 documents, 40 questions (10 unanswerable) and today's score on a real model |
| `services/models-service/overview.md` | models-service: aliases, keys with budgets, admission and OpenAI-compatible egress with a metadata-only call log |
| `services/platform-service/overview.md` | platform-service: sign-in, sessions, members, invites, API keys and audit; the only token issuer, verified elsewhere through ops_identity |
| `services/tools-service/design.md` | tools-service design: the flow, the API, the data and the sequences; the console's screens are the Connected apps menu (guide/apps.md) |
| `services/documents-service/design.md` | documents-service design: the flow, six screens as wireframes, the API, the data, the sequences, the workflows that use it and the sample documents |
| `services/tools-service/overview.md` | Tools service: what it owns, isolation, secrets, calls and events, its coupling to agents-service code; the registry, egress, accounts, the gateway, executors, catalogue events and the call log |
| `services/files-service/overview.md` | files-service on :8750: uploads, proxy routes, dedupe, downloads, scan hook, retention and legal holds over local, S3 and Azure Blob stores; its client |
| `services/files-service/tests.md` | files-service failure modes and the test guarding each |
| `services/runner-service/overview.md` | runner-service on :8770: code tools' Python on WASM, its walls, `ops.call` back through tools-service |
| `services/documents-service/overview.md` | documents-service on :8760: extractions, document types, samples and test runs, reading bytes through files-service; the sample documents as requirements |
| `packages/ops_document_model/overview.md` | Document rules library: the rules of written documents, decks and sheets, with no storage |
| `packages/ops_office/overview.md` | Office files library: a PowerPoint file made from slides |
| `packages/ops_sources/overview.md` | Source reading library: changes since a saved place with every page read, paced fetches, the state port |
| `packages/ops_ingest/overview.md` | Knowledge ingestion library: parsing, splitting, metadata, dedupe, source rules |
| `packages/ops_ingest/tests.md` | Knowledge ingestion failure modes and the test guarding each |
| `packages/ops_email/overview.md` | Email library: mail in and out behind two protocols, providers picked by settings |
| `packages/ops_email/test-with-gmail.md` | Steps to run the Email received trigger from a real Gmail mailbox with an app password |
| `packages/ops_signin/overview.md` | Sign-in library: password hashing, OIDC with PKCE, SAML, and a fake identity provider |
| `packages/ops_service_kit/logging.md` | Logging: one JSON line per event on stdout, its fields and ids, what is redacted, the rules and checks |
| `sdk/python.md` | Python SDK: connect with an API key, run workflows and decide their tasks, the client's resources and errors |
| `sdk/typescript.md` | TypeScript SDK: the same client for Node, typed from the API reference |
| `sdk/changelog-next-major.md` | For contributors: the SDK 1.0.0 route-by-route record, each changed route and the code that follows it; its breaking block is generated |
| `sdk/changelog.md` | SDK 1.0.0 changelog for callers: what changes for every caller, the SDK nouns and CLI commands, and each route's change |
| `sdk/upgrading.md` | Upgrading to SDK 1.0.0: list paging and the 50-row cap, unknown body fields refused, the error format, each with before and after code |
| `reference/http-api.md` | HTTP API: the address, sign-in headers, list paging, the error body, and links into each area's generated routes |
| `reference/cli.md` | The opsai command line: sign-in, the options every command takes, every area and its verbs, exit codes |
| `reference/mcp.md` | MCP: a team's tools and MCP links for outside assistants, sign-in, test runs, held writes, the install switch |
| `security/tenancy-and-isolation.md` | Security: how organisations and teams are kept apart in the services and the database, and the limits |
| `security/identity-and-sign-in.md` | Security: OIDC and SAML sign-in, group rules, company sign-in required, passwords, sessions and step-up |
| `security/access-approvals-and-audit.md` | Security: roles, which writes wait for a person, approval tokens, publish reviews, and what is recorded |
| `security/data-handling-and-masking.md` | Security: personal data masked for people by default, where data is stored, retention and its limits |
| `security/model-calls.md` | Security: every model call through the AI gateway, keys, budgets, clearance, and what the call log keeps |
| `security/egress-and-connections.md` | Security: the tool gateway, the HTTPS allow-list and new-address policy, connections and credentials |
| `security/recovery-and-redrive.md` | Security: what a crash repeats and never repeats, Retry, Redrive, bulk actions and dead letters |
| `guide/ops-assistant.md` | The Ops Assistant: checklist, Connect card, Think harder, Save read-back, reused reads, suggestion chips, memories, the knowledge a chat searches and who may choose it |
| `guide/whats-new.md` | What's new: every change a person would notice, newest first, built from the changelog |
| `guide/use-cases/build-an-agent.md` | Use case: write an agent, try the draft, give it knowledge and a tool, publish it and chat, with SDK, CLI and HTTP samples in tabs |
| `guide/wealth-advisor-agent.md` | Use case: a staff-only wealth advisor agent built in the console, with a short video of each step |
| `guide/demo-videos.md` | Record demo videos: seed a team, rehearse the agent on a real model, record the console, check the files for leaks and clean up |
| `guide/use-cases/card-disputes.md` | Use case: card disputes, from the request to the approved credit, with SDK code |
| `guide/use-cases/chat-and-human-tasks.md` | Use case: start the day from the chat home and decide Human Tasks, with SDK code |
| `guide/use-cases/answer-from-documents.md` | Use case: put a manual into a knowledge base and get cited answers, in the console, CLI and SDK |
| `guide/use-cases/split-a-document-packet.md` | Use case: split one file into its documents, move pages between them, who may, and the `split.finished` event, with CLI, Python and TypeScript |
| `guide/use-cases/approve-a-write.md` | Use case: make an app's writes wait for the person in the chat or a reviewer; the settings and the rules that always hold |
| `guide/use-cases/connect-an-app.md` | Use case: turn Salesforce on, give its tools to an agent, and work a case in chat |
| `guide/use-cases/workflow-with-agent-and-review.md` | Use case: build a workflow in the console with an agent step, an If and a human review, publish it and decide the review |
| `guide/use-cases/invite-people-and-run-a-team.md` | Use case: create a team, invite people, change their roles and remove them |
| `guide/use-cases/tune-and-retire-a-knowledge-base.md` | Use case: turn on rerank and question rewrite, read the trace, and retire a knowledge base |
| `guide/use-cases/read-the-tool-call-log.md` | Use case: read the tool call log and a tool's activity, refusals included |
| `guide/use-cases/keep-a-risk-register.md` | Use case: keep a project's risk register from the CLI or SDK, and decide its privacy, vendor and sign-off reviews |
| `guide/integrations/overview.md` | Integrations: the apps Ops AI ships with and the sign-in kinds |
| `guide/integrations/salesforce.md` | Salesforce: turn it on, what it brings, settings, permissions asked, sign-in errors, limits |
| `guide/integrations/github.md` | GitHub: turn it on, what it brings, settings, permissions asked, sign-in errors, limits |
| `guide/integrations/sharepoint.md` | SharePoint and OneDrive: turn it on, what it brings, settings, permissions asked, sign-in errors, limits |
| `guide/integrations/s3.md` | Amazon S3: turn it on, what it brings, settings, permissions the key needs, limits |
| `guide/integrations/confluence.md` | Confluence: turn it on, what it brings, settings, permissions asked, sign-in errors, limits |
| `guide/integrations/zendesk.md` | Zendesk: turn it on, what it brings, source options, the permission asked, sign-in errors, limits |
| `guide/integrations/website.md` | Website: turn it on, what it brings, settings, permissions asked, sign-in errors, limits |
| `guide/integrations/sign-in-oauth.md` | Sign in with OAuth: team or personal sign-in, your own OAuth app |
| `guide/integrations/sign-in-keys.md` | Sign in with an API key, username and password, or bearer token; each person's own key |
| `guide/integrations/sign-in-certificates.md` | Sign in with a certificate: signed assertion, signed service account, mutual TLS |
| `guide/integrations/build-a-plugin.md` | Build a plugin: a four-file example, validate, test, install |

File names are topics. Specs keep their number (01–17; 05 and 06 unused) and decision records their ADR id in the
title, so cross-references such as "spec 03 5.2" or "ADR-0005" still resolve.
| `usecases/tools-service/plugin-sign-in-methods.md` | uc-588: a developer's plugin signs in every way a system asks (none, API key, password, token, OAuth client, each person, client certificate) |
| `usecases/tools-service/plugin-sign-in-with-a-certificate.md` | uc-583: a team connects a system that allows only certificate sign-in (an Entra app's signed assertion, a Google or DocuSign signed JWT grant) |
| `usecases/agents-service/any-file-a-workflow-or-chat.md` | uc-620: Any file a workflow or chat reads ends read or with a reason |
| `usecases/agents-service/a-builder-runs-the-three.md` | uc-621: A builder runs the three foundation Examples |
| `usecases/agents-service/a-builder-asks-the-first-three.md` | uc-622: A builder asks the first three published agents |
| `usecases/agents-service/a-builder-validates-applies-and-test.md` | uc-623: A builder validates, applies and test-runs the three-node workflow |
| `usecases/agents-service/a-builder-reads-why-a-test-run-failed.md` | uc-workflows-2: A builder reads why a test run failed, at the API, the SDK and the CLI |
| `usecases/agents-service/a-chat-shows-a-workflow-still-running.md` | uc-workflows-3: A workflow started from chat outlasts the wait, and the card follows its run |
| `usecases/agents-service/an-agents-tools-are-chosen-by-app.md` | uc-agents-1: An agent's tools are chosen by app, at the API and in the console |
| `usecases/agents-service/set-up-and-test-an-agent.md` | uc-agents-5: A new agent set up tab by tab and tested in chat, failing on stopped replies, Gone tools and phone overflow |
| `usecases/agents-service/an-agent-is-applied-from-a-spec-file.md` | uc-agents-2: An agent is applied from a spec file and read back the same, at the API |
| `usecases/agents-service/an-agent-answers-only-from-its-own-knowledge.md` | uc-agents-3: An agent answers only from the knowledge bases it was given, at the API |
| `usecases/agents-service/a-case-record-keeps-its-ids-readable.md` | uc-agents-6: A case record keeps its case number and account id readable and masks a person's own numbers |
| `usecases/agents-service/a-crm-write-is-masked-for-a-viewer.md` | uc-agents-7: A Salesforce write waiting for approval is masked for a viewer and real for its approver |
| `usecases/agents-service/a-builder-runs-the-two-composition.md` | uc-624: A builder runs the two composition Examples |
| `usecases/tools-service/sign-in-return-any-window.md` | uc-625: Connect comes back Connected in any window, for every sign-in app |
| `usecases/tools-service/apps-screens-for-each-role.md` | uc-626: Apps screens offer only what you may do, in plain words |
| `usecases/tools-service/salesforce-org-address.md` | uc-627: A team connects Salesforce at its company address and its agents query that org |
| `usecases/tools-service/turn-on-in-one-window.md` | uc-628: An admin turns an app on in one window and everyone can use it |
| `usecases/documents-service/files-read-once.md` | uc-672: A scan, a half scan and a filled form are each read once by documents-service and cited from a knowledge base by the OCR'd page |
| `usecases/agents-service/scanned-chat-attachment.md` | uc-673: A scanned file attached in chat is read with OCR and reaches the agent whole |
| `usecases/tools-service/app-page-one-state.md` | uc-674: An app's page shows one state and its next action |
| `usecases/kb-service/a-website-source-keeps-a-knowledge.md` | uc-675: A website source keeps a knowledge base current, and answers cite it |
| `usecases/tools-service/a-second-org-signs-in-at-its-own-address.md` | uc-691: A second live org signs in at its own address and a call naming it reaches it |
| `usecases/tools-service/a-package-app-runs-on-the-chosen-org.md` | uc-706: A package app runs on the chosen org and never on one without the package |
| `usecases/agents-service/an-account-in-use-is-not-deleted.md` | uc-707: An account a workflow or agent names is not deleted until nothing names it |
| `usecases/agents-service/an-expired-named-account-waits-for-sign-in.md` | uc-708: An expired sign-in on an account a step, agent or chat names waits for a new sign-in and never uses another account |
| `usecases/tools-service/a-second-server-signs-in-at-its-own-address.md` | uc-692: A second account of an app that is not Salesforce signs in at its own server |
| `usecases/tools-service/every-account-says-what-it-points-at.md` | uc-693: Every account row says what it points at, also for an app that declares nothing and a custom app |
| `usecases/tools-service/a-call-never-uses-someone-elses-account.md` | uc-694: A call naming another person's own account or another team's account is refused |
| `usecases/tools-service/a-deleted-account-name-is-refused.md` | uc-698: A call naming an account that no longer exists is refused, never sent to the default |
| `usecases/tools-service/changing-who-signs-in-to-each-person.md` | uc-709: Changing who signs in to each person makes calls act as the person, and schedules keep the shared login |
| `usecases/tools-service/two-accounts-never-share-a-name.md` | uc-699: Two accounts of one app in one team never share a name |
| `usecases/tools-service/a-test-run-never-uses-a-named-live-account.md` | uc-700: A test run that names a live account uses the test account or is refused |
| `usecases/agents-service/a-step-runs-in-the-account-it-names.md` | uc-695: A workflow step that names an account runs in that account |
| `usecases/agents-service/a-rename-changes-no-published-version.md` | uc-701: Renaming an account changes no published version, and the next publish names the dead name |
| `usecases/agents-service/an-agent-runs-in-the-account-it-names.md` | uc-696: An agent runs in the account it names, and a step it starts runs in the step's |
| `usecases/agents-service/a-chat-uses-the-account-picked-for-it.md` | uc-697: A chat uses the account picked for it, and a new chat starts on the default |
| `usecases/agents-service/the-model-is-told-the-account-in-use.md` | uc-704: The model is told the account each app uses and cannot switch it in words |
| `usecases/tools-service/a-person-adds-a-second-account-of-their-own.md` | uc-702: A person adds a second account of their own at their own address and makes it their default |
| `usecases/tools-service/callers-from-before-several-accounts-keep-working.md` | uc-705: Callers from before several accounts keep working |
| `usecases/tools-service/add-account-lives-on-the-accounts-tab.md` | uc-703: Add account is on the Accounts tab for whoever manages apps, and never for a member |
| `usecases/kb-service/typed-text-and-pushed-items.md` | uc-676: Typed text and pushed items become cited knowledge |
| `usecases/knowledge/rerank-and-rewrite.md` | uc-677: A knowledge owner turns on rerank and query rewrite |
| `usecases/knowledge/an-app-on-the-stack-syncs-changes-and-loses-a-page.md` | uc-1304: An app that starts with the stack syncs, changes and loses a page |
| `usecases/knowledge/bring-in-confluence-and-keep-it-current.md` | uc-1312: Bring in Confluence and keep it current |
| `usecases/knowledge/bring-in-zendesk-and-keep-it-current.md` | uc-1313: Bring in Zendesk and keep it current |
| `usecases/knowledge/sharepoint-and-confluence.md` | uc-678: A team takes in SharePoint libraries and Confluence spaces |
| `usecases/knowledge/try-a-search-with-other-options.md` | uc-1307: A knowledge owner tries a search with other options for one run and saves a changed floor |
| `usecases/knowledge/see-a-failed-job-and-try-it-again.md` | uc-1310: A member sees background jobs, tries a failed one again and stops a running one |
| `usecases/agents-service/guardrail-names-per-team.md` | uc-731: Two teams keep a guardrail of the same name and one team cannot hold two |
| `usecases/agents-service/start-from-a-template-sdk.md` | uc-740: A team lists templates of each kind and installs a starter skill through the SDK |
| `usecases/agents-service/templates-over-mcp.md` | uc-741: An assistant on the team MCP address lists templates and installs one as the signed-in person |
| `usecases/agents-service/skills-as-mcp-prompts.md` | uc-742: A team skill is offered as an MCP prompt with its inputs as arguments |
| `usecases/agents-service/prepare-a-meeting-from-the-slash-menu.md` | uc-743: A part of a published skill is picked in chat and offered as an MCP prompt |
| `usecases/agents-service/update-an-opportunity-from-the-same-skill.md` | uc-744: A second part of the same skill is used in the same chat; the first is carried |
| `usecases/agents-service/no-skills-view-no-menu.md` | uc-745: A person without the Skills right is offered no skill and cannot name one |
| `usecases/agents-service/only-published-skills-in-the-menu.md` | uc-746: Drafts and retired skills are neither listed nor served |
| `usecases/agents-service/a-missing-input-stops-the-send.md` | uc-747: A required input left empty refuses the send or the prompt |
| `usecases/agents-service/a-reply-over-the-skill-budget-is-refused.md` | uc-748: A pick past the reply's skill cap is refused before the model is called |
| `usecases/agents-service/a-skill-needing-a-tool-the-agent-lacks.md` | uc-749: A part naming a tool the agent lacks is locked and refused |
| `usecases/agents-service/an-admin-limits-the-menu.md` | uc-750: An agent's menu setting limits which skills a member can pick |
| `usecases/agents-service/a-schedule-starts-a-run-once.md` | uc-workflows-1: A Schedule trigger starts one run per tick key |
| `usecases/platform-service/team-usage-guards-team-deletion.md` | uc-platform-1: A team's running work is counted for that team only and stops its deletion |
| `usecases/agents-service/evals-keep-saved-cases-and-runs.md` | uc-751: Evals keep saved cases and runs for the team |
| `usecases/agents-service/an-agent-answers-from-a-knowledge.md` | uc-752: An agent answers from a knowledge source with a citation, in mock and real mode |
| `usecases/tools-service/an-agent-reads-with-a-tool.md` | uc-753: An agent reads with a tool, asks for approval, and the write runs only after approval, in mock and real mode |
| `usecases/tools-service/approval-fails-closed-when-the-approval.md` | uc-754: Approval fails closed: when the approval rules cannot be read, a write that needs approval is refused and never runs |
| `usecases/tools-service/a-team-holding-only-a-workflow.md` | uc-755: A team holding only a workflow grant on another team's tool module uses it through the workflow and cannot edit, publish, run, revoke or delete it |
| `usecases/agents-service/a-shared-form-filled-in-signed.md` | uc-756: A shared form filled in signed out starts a workflow with knowledge and a tool, a person approves a step, and the run finishes with a record |
| `usecases/agents-service/a-builder-writes-a-skill-with.md` | uc-757: A builder writes a skill with steps and an agent brief, and a chat follows the steps |
| `usecases/agents-service/agent-page-in-one-editor.md` | uc-948: an agent's brief, tools, knowledge, skills, channels and versions on one page that a builder edits and a viewer and a member read, on api, sdk, cli and ui |
| `usecases/agents-service/a-builder-tries-one-skill-path.md` | uc-762: A builder tries one path of a skill, and no write runs until they confirm |
| `usecases/agents-service/a-run-outlives-a-killed-worker.md` | uc-763: A run outlives a killed worker and redrives from its failed step |
| `usecases/console/agent-page-settings-and-channels.md` | uc-764: An agent page shows its save state, its model, knowledge, tools and skills on the main page, and a channels tab |
| `usecases/console/agent-versions-side-by-side.md` | uc-765: A builder asks two versions of an agent one question and reads the replies side by side |
| `usecases/console/role-for-a-group-and-approvals.md` | uc-766: A role given to a group, and the approvals cell on the role's page |
| `usecases/console/chat-only-person-my-apps.md` | uc-767: A person who only chats sees My connections in the sidebar and can chat |
| `usecases/console/name-limits-on-a-form.md` | uc-768: One create form holds a name to the same rule the server keeps |
| `usecases/console/my-apps-page.md` | uc-769: My connections is a page of its own, the same for an admin and a member |
| `usecases/console/editor-page-layout.md` | uc-781: Record editors and list pages share one header, one tab strip and one section style |
| `usecases/console/long-values-in-tables.md` | uc-780: A long list or text in a table cell stays inside its column |
| `usecases/tools-service/admins-see-people-s-app-sign.md` | uc-770: Admins see people's app sign-ins and end one |
| `usecases/agents-service/a-builder-takes-a-new-skill.md` | uc-771: A builder takes a new skill to its first publish in under ten minutes |
| `usecases/kb-service/search-a-long-document-s-pieces.md` | uc-772: Search a long document's pieces on the server |
| `usecases/agents-service/only-a-person-who-may-decide.md` | uc-782: Only a person who may decide a review decides, resumes or replays it |
| `usecases/files-service/a-watched-folder-brings-files-in.md` | uc-779: A watched folder brings files in |
| `usecases/models-service/a-provider-type-added-as-a.md` | uc-791: A provider type added as a file shows in the add list |
| `usecases/models-service/an-admin-connects-anthropic-and-an.md` | uc-792: An admin connects Anthropic and an agent's model settings reach its chat |
| `usecases/agents-service/a-workflow-stops-on-a-value.md` | uc-950: A workflow stops on a value that never arrives and a review names its deciding role |
| `usecases/agents-service/a-builder-adds-steps-that-join.md` | uc-951: A builder adds steps that join the selected one and keys act only on the canvas |
| `usecases/models-service/every-account-chats-on-the-install.md` | uc-952: Every account chats on the install's shared default model |
| `usecases/models-service/only-the-install-s-holder-changes.md` | uc-953: Only the install's holder changes the shared default model |
| `usecases/models-service/a-key-at-its-spending-cap.md` | uc-955: A key at its spending cap refuses the call that could pass it |
| `usecases/tools-service/turning-an-app-on-again-with.md` | uc-954: Turning an app on again with each person signing in applies it |
| `usecases/tools-service/tools-outcomes-on-staging.md` | uc-980 to uc-983: Tools do what a person expects, checked on staging |
| `usecases/kb-service/open-a-document-beside-the-text.md` | uc-956: Open a document beside the text read from it |
| `usecases/kb-service/open-a-deck-or-word-file-as-pages.md` | uc-957: Open a deck or Word file as pages |
| `usecases/kb-service/staff-ask-a-knowledge-base-about.md` | uc-984: Staff ask a knowledge base about real documents and get the fact, the page and a plain reason |
| `usecases/platform-service/a-signed-in-role-reads-its.md` | uc-958: A signed-in role reads its own profile |
| `usecases/agents-service/a-test-chat-streams-typed-events.md` | uc-959: A test chat streams typed events and a turn can be stopped |
| `usecases/agents-service/a-chat-reply-survives-rare-connection-faults.md` | uc-1330: A chat reply survives rare connection faults |
| `usecases/tools-service/a-developer-uploads-a-python-function.md` | uc-960: A developer uploads a Python function as a code tool from the SDK |
| `usecases/agents-service/a-chat-answer-from-a-code.md` | uc-961: A chat answer from a code tool draws and reloads |
| `usecases/agents-service/a-builder-describes-an-agent-and.md` | uc-962: A builder describes an agent and gets a draft |
| `usecases/agents-service/a-builder-brings-an-agent-in.md` | uc-963: A builder brings an agent in from a file or a blank start |
| `usecases/agents-service/a-workflow-step-waits-for-its.md` | uc-964: A workflow step waits for its plan to be approved |
| `usecases/agents/edit-an-agents-brief-and-skills.md` | uc-965: A builder rewrites an agent's brief and the saved agent keeps its skill, tool and model |
| `usecases/workflows/an-agent-step-holds-a-write-for-approval.md` | uc-966: An agent step holds a write for approval |
| `usecases/agents-service/a-failed-run-continues-on-the-fixed-version.md` | uc-968: A failed run continues on the fixed workflow version |
| `usecases/platform-service/one-caller-cannot-spend-everyone-s.md` | uc-967: One caller cannot spend everyone's limits |
| `usecases/kb-service/a-knowledge-base-writes-a-cited.md` | uc-985: A knowledge base writes a cited answer in its test |
| `usecases/kb-service/delete-one-document-from-a-knowledge.md` | uc-986: Delete one document from a knowledge base |
| `usecases/kb-service/a-sync-survives-a-stopped-worker.md` | uc-kb-1: A knowledge sync survives a stopped server |
| `usecases/kb-service/keep-a-document-trusted.md` | uc-kb-2: Keep a document's trust current |
| `usecases/kb-service/clean-up-a-bases-documents.md` | uc-kb-3: Clean up a knowledge base's documents |
| `usecases/kb-service/search-several-bases-at-once.md` | uc-kb-4: Search several knowledge bases in one call |
| `usecases/kb-service/work-a-bases-unanswered-questions.md` | uc-kb-5: Work a knowledge base's unanswered questions |
| `usecases/platform-service/a-person-of-another-team-cannot.md` | uc-987: A person of another team cannot read this team's knowledge or tools |
| `usecases/kb-service/delete-a-knowledge-base-and-free.md` | uc-990: Delete a knowledge base and free its documents |
| `usecases/platform-service/the-second-line-reads-the-risk.md` | uc-991: The second line reads the risk portfolio, a project hub and a draft |
| `usecases/models-service/a-rate-limited-model-call-is.md` | uc-992: A rate-limited model call is retried and answered once |
| `usecases/agents-service/a-person-retries-a-chat-reply.md` | uc-agents-4: A person retries a chat reply that failed on a busy model |
| `usecases/kb-service/open-one-document-in-the-sheet.md` | uc-993: Open one document in the sheet and on its page and read it the same |
| `usecases/kb-service/a-document-says-what-it-is.md` | uc-994: A document says what it is and what it claims |
| `usecases/tools-service/a-team-is-never-offered-another.md` | uc-995: A team is never offered another team's tool |
| `usecases/tools-service/a-tool-asks-first-at-once.md` | uc-996: A tool asks first at once |
| `usecases/documents-service/split-a-loan-packet-and-move.md` | uc-997: Split a loan packet and move a page |
| `usecases/documents-service/one-notice-of-a-packet-is.md` | uc-998: One notice of a packet is read apart from its neighbours |
| `usecases/documents-service/a-read-the-model-could-not.md` | uc-999: A read the model could not finish goes to a person who must fill the required fields |
| `usecases/platform-service/a-risk-admin-creates-a-project.md` | uc-1000: A risk admin creates a project, makes the Policy library and asks both |
| `usecases/platform-service/a-risk-admin-assesses-a-project.md` | uc-1001: A risk admin assesses a project and sets its level by hand |
| `usecases/kb-service/the-demo-knowledge-seed-wires-the.md` | uc-1003: The demo knowledge seed wires the advisor to the bank tools on a fresh stack |
| `usecases/files-and-documents/correct-a-split-loan-packet-through.md` | uc-1004: Correct a split loan packet through the SDK |
| `usecases/platform-service/a-risk-admin-downloads-evidence.md` | uc-1005: A risk admin downloads a project's evidence file |
| `usecases/agents-service/a-document-read-lists-every-field.md` | uc-1006: A document read lists every field in its order with a mark for how it was read, and shows lists and groups in place |
| `usecases/platform-service/record-what-each-kind-of-api.md` | uc-1007: Record what each kind of API key reaches |
| `usecases/kb-service/a-source-whose-document-failed-to.md` | uc-1008: A source whose document failed to read says Degraded with the count |
| `usecases/platform-service/a-risk-admin-keeps-a-risk.md` | uc-1010: A risk admin keeps a risk register |
| `usecases/kb-service/add-word-forms-and-macro-enabled.md` | uc-1011: Add Word forms and macro-enabled Office files |
| `usecases/agents-service/fair-run-turns.md` | uc-1012: Fair run turns |
| `usecases/agents-service/a-reply-that-changes-nothing-says.md` | uc-1340: a reply that changes nothing says so |
| `usecases/knowledge/search-says-when-nothing-answers.md` | uc-1240: Search says when nothing answers |
| `usecases/knowledge/an-agent-on-all-team-knowledge.md` | uc-1241: An agent on all team knowledge bases declines an uncited answer |
| `usecases/knowledge/an-agent-narrows-its-knowledge-search.md` | uc-1242: An agent narrows its knowledge search to one collection |
| `usecases/knowledge/twelve-awkward-documents-keep-their-text.md` | uc-1200: Twelve awkward documents keep their text |
| `usecases/knowledge/a-website-page-inside-one-form.md` | uc-1201: A website page inside one form is indexed with its text |
| `usecases/knowledge/a-page-with-a-small-article.md` | uc-1202: A page with a small article keeps its body text |
| `usecases/knowledge/an-html-table-with-merged-cells.md` | uc-1203: An HTML table with merged cells answers with the right column |
| `usecases/knowledge/a-cleaned-page-keeps-a-sentence.md` | uc-1204: A cleaned page keeps a sentence that starts like boilerplate |
| `usecases/knowledge/a-document-emptied-by-cleaning-says.md` | uc-1205: A document emptied by cleaning says why |
| `usecases/knowledge/a-numbered-procedure-answers-with-its.md` | uc-1206: A numbered procedure answers with its step numbers |
| `usecases/knowledge/a-base-with-table-rows-on.md` | uc-1221: A base with Table rows on answers a fee question from one row |
| `usecases/knowledge/a-fixed-size-source-answers-a.md` | uc-1222: A fixed-size source answers a question worded like a heading |
| `usecases/knowledge/a-bad-source-rule-is-refused.md` | uc-1220: A bad source rule is refused and the source still syncs |
| `usecases/knowledge/a-source-moved-to-another-collection.md` | uc-1223: A source moved to another collection is found by a condition on it |
| `usecases/knowledge/a-condition-on-a-mapped-detail.md` | uc-1224: A condition on a mapped detail field narrows a search |
| `usecases/knowledge/pdf-table-continued-on-page-two.md` | uc-1260: A row on page two of a long PDF table answers under its column heading |
| `usecases/knowledge/workbook-percent-and-hidden-sheet.md` | uc-1261: A percent in a workbook answers as a percent |
| `usecases/knowledge/form-field-as-a-search-condition.md` | uc-1262: A filled PDF form is found by a condition on one of its fields |
| `usecases/knowledge/email-with-an-attached-price-list.md` | uc-1263: An email with an attached price list answers from the attachment and cites the email |
| `usecases/agents-service/chat-gives-the-conversation-the-screen.md` | uc-1014: Chat gives the conversation the screen, on a laptop and on a phone |
| `usecases/agents-service/an-agent-names-its-owner.md` | uc-agents-8: An agent names its owner, sponsor and data class, and a team can require an owner to publish |
| `usecases/kb-service/set-how-a-search-chooses-chunks.md` | uc-1401: Set how a search chooses chunks and says nothing answers |
| `usecases/kb-service/try-source-settings-on-one-document.md` | uc-1402: Try a source's settings on one document before saving |
| `usecases/agents-service/a-builder-works-on-an-agent.md` | uc-1015: A builder works on an agent's page with its limits and accounts |
| `usecases/agents-service/a-builder-opens-every-step-type.md` | uc-1016: A builder opens every step type and reads only plain words |
| `usecases/agents-service/a-workflow-asks-a-person-a-question.md` | uc-1017: A workflow asks a person a question and goes on with the answer |
| `usecases/agents-service/every-publish-decision-is-in-the.md` | uc-1321: Every publish decision is in the audit log |
| `usecases/files-service/start-a-document-from-a-template.md` | uc-1342: Start a document from a template |
| `usecases/files-service/make-a-client-s-investment-proposal.md` | uc-1407: Make a client's investment proposal as slides |
| `usecases/files-and-documents/try-a-document-type-before-saving.md` | uc-1403: try a changed document type on two letters, with the cost first and nothing saved |
