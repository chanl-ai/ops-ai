# Definition pages

Status: current, pilot 2026-12-22. One page per product area and per component, so anyone changing one knows what it
already has, what is broken, what must not break and what is planned. Every page follows the
[definition template](template.md). The `ops-area-steward` agent (`.claude/agents/ops-area-steward.md`) reads a page
before a design and updates it after a merge.

Status in the tables: **written** means the page follows the template and was checked against a commit; **pilot**
means written for the 2026-12-22 pilot and waiting for review; **to do** means not written yet (an older page on the
same topic is linked where one exists, and the new page replaces or updates it rather than sitting beside it).

## Areas

The fifteen areas of the product launch bar, which compares each area with its rivals row by row.

| Area | Definition page | Status | Existing pages to fold in |
|---|---|---|---|
| Knowledge | [knowledge](knowledge.md) | pilot | [knowledge base](../knowledge-base.md) (design, kept) |
| Workflows | | to do | [workflow runner](../workflow-runner.md), [definitions and versions](../definitions-and-versions.md) |
| Integrations | | to do | [integrations](../integrations.md), [tool lifecycle](../tool-lifecycle.md), [app accounts](../app-accounts.md) |
| Agents | | to do | [agent guardrails](../agent-guardrails.md), [runtime](../runtime.md) |
| Hosting and sign-up | | to do | [cloud boxes](../cloud-boxes.md), [operations](../operations.md) |
| Billing | | to do | |
| Chat and work | | to do | [human in the loop](../human-in-the-loop.md), [embedded chat](../embedded-chat.md) |
| Triggers and schedules | | to do | [channels and deployments](../channels-and-deployments.md) |
| Documents and files | | to do | [data](../data.md) |
| Evals | | to do | |
| Governance | | to do | [roles and permissions](../roles-and-permissions.md), [durability, failure and audit](../durability-failure-and-audit.md) |
| Teams and sign-in | | to do | [identity and tenancy](../identity-and-tenancy.md), [SAML sign-in](../saml-sign-in.md) |
| Developer experience | | to do (the launch bar has no rows for it yet) | [API conventions](../api.md), [MCP](../mcp.md) |
| Console | | to do | [console areas](../console-areas.md) |
| Docs | | to do | |

## Components

Services keep their existing page under [services/](../services/kb-service.md); a service page is rewritten into the
template in place. Other components get a page in this folder.

### Services

| Component | Path | Definition page | Status |
|---|---|---|---|
| kb-service | `services/kb-service` | [kb-service](../services/kb-service.md) | pilot |
| platform-service | `services/platform-service` | [platform-service](../services/platform-service.md) (older shape) | to do |
| agents-service | `services/agents-service` | [agents-service](../services/agents-service.md) (older shape) | to do |
| tools-service | `services/tools-service` | [tools-service](../services/tools-service.md) (older shape) | to do |
| models-service | `services/models-service` | [models-service](../services/models-service.md) (older shape) | to do |
| files-service | `services/files-service` | [files-service](../services/files-service.md) (older shape) | to do |
| documents-service | `services/documents-service` | [documents-service](../services/documents-service.md) (older shape) | to do |
| runner-service | `services/runner-service` | [runner-service](../services/runner-service.md) (older shape) | to do |
| hitl-service | `services/hitl-service` | | to do: the folder holds only a brief, a README and a Makefile; the [service map](../service-map.md) says there is no human-in-the-loop service |

### Packages

| Component | Path | Status |
|---|---|---|
| contracts | `packages/contracts` | to do |
| ops_access | `packages/ops_access` | to do |
| ops_agent_kernel | `packages/ops_agent_kernel` | to do |
| ops_checkpointer | `packages/ops_checkpointer` | to do |
| ops_documents_client | `packages/ops_documents_client` | to do |
| ops_email | `packages/ops_email` | to do |
| ops_engine | `packages/ops_engine` | to do |
| ops_extract | `packages/ops_extract` | to do |
| ops_files_client | `packages/ops_files_client` | to do |
| ops_identity | `packages/ops_identity` | to do |
| ops_ingest | `packages/ops_ingest` | to do |
| ops_metering | `packages/ops_metering` | to do |
| ops_pii | `packages/ops_pii` | to do |
| ops_plugin_sdk | `packages/ops_plugin_sdk` | to do |
| ops_policy | `packages/ops_policy` | to do |
| ops_service_kit | `packages/ops_service_kit` | to do |
| ops_signin | `packages/ops_signin` | to do |
| ops_sources | `packages/ops_sources` | to do |
| ops_storage | `packages/ops_storage` | to do |
| ops_store | `packages/ops_store` | to do |
| usecase-bdd | `packages/usecase-bdd` | to do |
| usecase-runner | `packages/usecase-runner` | to do |

### SDKs, CLI, apps and docs site

| Component | Path | Definition page | Status |
|---|---|---|---|
| Python SDK | `sdk/python` | [Python SDK](python-sdk.md) | pilot |
| TypeScript SDK | `sdk/typescript` | | to do |
| CLI (`opsai`) | `sdk/python/src/ops_ai/cli.py`, `_cli/` | covered by [Python SDK](python-sdk.md) for now | to do |
| Console | `apps/console` | | to do |
| Embed | `apps/embed` | | to do |
| Docs site | `apps/docs` | | to do |

### Plugins

The built-in plugins ship in this repository; the plugins repository (`ops-ai-plugins/plugins/`) holds the same set
without S3.

| Component | Path | Status |
|---|---|---|
| Core | `builtin-plugins/ops_plugin_core` | to do |
| Starters | `builtin-plugins/ops_plugin_starters` | to do |
| Website | `builtin-plugins/ops_plugin_web` | to do |
| SharePoint | `builtin-plugins/ops_plugin_sharepoint` | to do |
| Confluence | `builtin-plugins/ops_plugin_confluence` | to do |
| Salesforce | `builtin-plugins/ops_plugin_salesforce` | to do |
| GitHub | `builtin-plugins/ops_plugin_github` | to do |
| S3 | `builtin-plugins/ops_plugin_s3` | to do |
