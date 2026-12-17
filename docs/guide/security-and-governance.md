# Security and governance

Status: current. Checked against the release's sign-in, gateway, policy and storage code.

When your risk review looks at an agent, it will want to know who signed in, what they were allowed to do, what an
action that changes data needed before it ran, where a call was allowed to go and what was kept as evidence. This page
shows you where each of those answers lives in Ops AI.

## Set up the controls

<!-- site: steps -->
1. **Sign people in** with your identity provider, or with a password if you have no provider.
2. **Give each person a role in each team.** The role's grid says what that person may do.
3. **Choose which actions wait** for a person, and how many approvers each one needs.
4. **Allow only the hosts your agents need.** The outbound list starts empty, so nothing is reachable until you add a host.
5. **Hand the reviewer the evidence.** Together, the audit log, the tool call log and the run journal show who did what, and when.

## How the controls fit

Ops AI is designed so that software can draft any change, but only a person can let it through. The controls build on
one another:

- Sign-in establishes who you are.
- Roles set what you may do in a team.
- Approvals decide what a single action that changes data needs before it runs.
- The gateways and the allow-list control where a call may go.
- The audit records keep the evidence.

## Check your own access

Start by seeing who you are signed in as and what your role allows, then look at which open tasks are waiting for a
decision.

```bash
opsai people me
opsai people roles
opsai tasks list --view open
```

In the console you will find the same views in three places. **Governance › Access** shows roles and tool access,
**Governance › Policies** holds approvals and the allow-list, and the approval settings are under **Settings › Govern › Policies › Approvals**.

## Sign-in and SSO

| Method | How it works | Status |
|---|---|---|
| OIDC single sign-on | Authorization code flow with PKCE (S256); asymmetric signing algorithms only; the issuer is pinned. Works with any OIDC provider, such as Microsoft Entra ID or Okta, configured as a generic OIDC provider | Built |
| SAML 2.0 single sign-on | Service-provider-initiated; signed responses required, signed requests and encrypted assertions supported | Built |
| Which provider a person uses | Chosen by their email domain, once the domain is proven with a DNS TXT record | Built |
| Multi-factor authentication | Through your identity provider | Built (by the provider) |
| Password | For an installation with no identity provider: PBKDF2-SHA256 with 600,000 iterations, at least 12 characters, a lockout after 5 wrong passwords for one email, or 50 from one source address, in 15 minutes, reset links by mail | Built |
| Fresh sign-in for sensitive decisions (step-up) | A payment approval needs a sign-in less than five minutes old, by password or through the same identity provider; the decision keeps a fingerprint of it | Built |
| Invites | An admin invites by email; the invite holds a hashed single-use token; a person who already has an account signs in first | Built |

Once you are signed in, you hold a short-lived token that renews itself for up to 8 hours. Every service checks the
token for itself against the public keys that platform-service publishes, rather than trusting another service's word.

<!-- site: timeline caption="How long a sign-in lasts: a 15-minute token, renewed until the 8-hour session ends" -->
- **0 minutes**: You sign in and platform-service issues an access token, signed with Ed25519
- **15 minutes**: The access token expires
  - A rotating refresh token renews it. If a refresh token is used a second time, it is refused and the attempt is recorded in the audit log.
- **8 hours**: The session ends and you sign in again

## Roles

Each person holds a role in every team they belong to. A role is a grid that crosses 19 areas (agents, workflows,
tools, secrets and egress, files, documents, reviews, cases, settings, access, audit and others) with 8 actions (view,
create, edit, publish, delete, run, decide, manage). Every permission check in every service reads that grid. Because
no code looks at a role's name, what a role may do is always what its grid says.

| Role | What it may do in the team |
|---|---|
| Admin | Everything in the team. Actions reserved for the Security team still need a role there |
| Builder | Reads the team's work; creates, edits, tests and publishes its agents, workflows, tools and knowledge |
| Reviewer | Reads the team's work and decides its reviews and tasks; in the Security team, decides tool module security reviews |
| Viewer | Reads the team's work and chats with its agents |
| Security admin | Changes the outbound allow-list, credentials and storage for every team, and decides tool module security reviews |
| Chat user | Chats with the team's agents |

| Item | Status |
|---|---|
| The six built-in roles, seeded per tenant, and the grid behind them | Built |
| A page that shows each role's grid and why an action is refused | Built |
| Example: a workflow start refused for a person without permission, then made by a person who has it | Built ([12-roles-refuse-a-start](../../examples/workflows/12-roles-refuse-a-start/)) |
| Custom roles built from the grid | Planned |

## Approvals

| Rule | Status |
|---|---|
| A write runs at once by default. A team admin makes writes wait for the person in the chat or for a reviewer, for the whole team, for the Apps it picks or for one Tool, in Governance › Policies; the most specific level wins ([Apps](apps.md#approvals)). Every write over MCP waits for a person. Every setting is listed in [Approval settings](#approval-settings). A write that waits needs an approval token, minted only after a person decides | Built |
| The token is bound to the tool, the run's step and the hash of the exact input the approver saw; any change to the input voids every approval of it | Built |
| A token lives 15 minutes; a late resume renews it from the recorded approvals of that exact call for up to 24 hours, so a reviewer is never asked twice | Built |
| Each operation's policy sets how many distinct people must approve and whether each needs a fresh sign-in; the same person cannot approve twice | Built |
| Whether the person who asked may also decide is a setting: the two-person rule, which is off by default: a team turns it on by setting `requesterMayDecide` to off, and the person who asked then cannot decide their own request. It never binds a team's Admins, changed by a team admin in Settings › Govern › Policies › Approvals › Advanced | Built |
| Publishing an agent, workflow, skill, guardrail, task type or widget needs a second person's review, unless the team's publish policy says otherwise; a major change to a tool module needs the Security team's review | Built |
| Approval tokens are signed with a shared key that the agents and tools services both hold. Signing with an asymmetric key that only the reviews code holds | Planned |

### Approval settings

Every way approvals behave is controlled by a setting or a permission. For the full list, with each setting's default,
who can change it, where they change it and the code that owns it, see [Roles and permissions › Approvals](../architecture/roles-and-permissions.md#approvals).

## The tool gateway

Every call to one of your systems, whether it reads data or changes it, goes through the tools service. Agents and
workflows hold no credentials of their own and cannot open their own connections, so each call meets the same checks.

```mermaid
flowchart TB
  IN["A tool call from an agent or a workflow<br/>with the run's identity and lease generation"] --> R["Registry: is this a known operation,<br/>read or write? Does the input match its schema?"]
  R --> L["Limits: rate per operation,<br/>amount cap per call"]
  L --> S["Check before sending (optional team policy):<br/>a model judges an unapproved write<br/>against the team's sending policy"]
  S --> O["Policy engine: for a write, a valid approval token<br/>for this input, tool and step, with enough approvers"]
  O --> F["Once only: the write is claimed by its key;<br/>a stale lease generation is refused"]
  F --> E["Egress: HTTPS to a host on the allow-list,<br/>every resolved address checked"]
  E --> C["Credential added from the encrypted store"]
  C --> SYS["Your system"]:::outside
  SYS --> OUT["Answer: credentials scrubbed,<br/>call logged with its outcome"]
  R -.->|refused| X["Refusal with every failed reason,<br/>returned to the agent as a tool error"]:::partial
  O -.->|refused| X
  E -.->|refused| X
```

*When a call is refused, the refusal lists every condition that failed. The agent receives it as a tool error, so it
can explain to the person what stopped the call.*

| Control | What holds | Status |
|---|---|---|
| Registry | Operations come from tool modules: imported from OpenAPI 3.0 or 3.1, discovered from an MCP server, or written by a builder. A module's major change opens a Security review; calls keep the published shape until the new version is published | Built |
| Connections | How the platform signs in to a system, one account at a time: API key, basic or bearer, OAuth client credentials, OAuth authorization code with PKCE, either OAuth kind proving the app with a signed client assertion instead of a secret, a signed service-account JWT grant (DocuSign, Google), client certificate (mutual TLS). The signing key is sealed like a client secret and never read back; reads show the certificate's thumbprint and expiry. Tokens are stored encrypted and refreshed one at a time | Built |
| Each person signing in to a system with their own account | Tools a person runs, and agents acting for them, use that person's own account of the App; a run waiting for an account it does not have becomes a Human Task ([Apps](apps.md#sign-in-methods)) | Built |
| Test and live runs | Live runs and chats use an app's default account; test runs use its test account when it has one. A write on a test account does not wait while the team's **Test accounts never ask** box is on, which is the default, but a call over MCP and a tool set to two approvers still wait. A test run's write on a live account meets the rules a live write meets. Where the team's rules would not ask, or would ask the person, the person who runs it answers a card first while **Test runs on live accounts ask first** is on, and holding an approver role does not answer it for them. Where a rule asks a reviewer, a person whose role approves reviews is not asked. A test run with a saved mock answer for its input gets that answer instead | Built |
| Ask before changes | A newly added app has every tool on. When a team asks the person in the chat, each write of an app asks that person first with Allow, Deny and Allow for this chat; only the person who asked answers it. A write on a test account never asks. Writes any approval holds go to a reviewer as before; workflows and agent runs with nobody in them are not asked; a tool the team turned off is refused with Turn on <tool> for an admin and Ask an admin for anyone else | Built |
| Outbound allow-list | HTTPS only, to hosts on your tenant's list. Every address a host resolves to is checked inside the connection, so DNS cannot be used to redirect a call. Private ranges are allowed only when listed; loopback, link-local and cloud metadata addresses never. No redirects are followed and no cookies kept. The list starts empty: nothing is reachable until a Security admin adds a host | Built |
| Your internal certificate authority | Trusted for outbound calls when you provide its certificate | Built |
| MCP for AI assistants | Your team's read tools served over MCP through the same gateway, to a person or an API key of that team | Partial: reads only, as test runs |
| Code tools | A code tool's Python function runs in the runner service's sandbox (WebAssembly) with a memory cap, a time limit, no network, no files and no secrets; it reaches other systems only by calling a tool back through this gateway. Writing one in the console is planned | Partial |

## Secrets

| Item | What holds | Status |
|---|---|---|
| Credentials for your systems | A builder or admin enters their own team's secrets and a Security admin enters any team's. A builder cannot touch another team's secrets, and reviewers and viewers add none. With the **Only Security adds secrets** policy on, only the Security team adds them. Values are entered once in the console and encrypted with AES-256-GCM under `OPS_SECRETS_KEY`, bound to the tenant and the credential's name; never returned by any API; scrubbed from answers and logs; every create, rotate, delete and use audited; limited to the teams it is shared with | Built |
| The model provider's key | Saved by an account admin on Settings › Workspace › Models › Connections, encrypted by the AI gateway and read by it alone at call time; no team sees it. Outside development the AI gateway refuses provider keys from its environment | Built |
| Storage credentials | Sealed with the same key | Built |
| Where credential values are kept | Every value above, and each person's own sign-ins and the model provider keys, is written and read through one credential store; each row keeps only its reference. By default (`OPS_CREDENTIAL_STORE=sealed`) the reference is the value sealed into the row, so nothing is held outside the database. Keeping values in your own key vault is a new adapter behind the same store, with no change to tables or callers | Store built; vault adapter planned |
| Installation keys | One signing key per service, the sign-in token key, the approval key and the secrets key, generated at install. Each service receives only the keys it uses; each may be a file under `/run/secrets` | Built |
| A hardware or cloud key manager for these keys | | Planned |

Keep `OPS_SECRETS_KEY` with your backups. Without it, nobody can read the stored credentials.

## Data masking

| Item | What holds | Status |
|---|---|---|
| What people see | Email addresses, national ID numbers, card numbers, phone numbers and account numbers are masked in streamed answers, tool call records and citations. A per-agent setting, on by default | Built |
| What the model sees | Real values, so the agent can act on them; the data sensitivity gate on the AI gateway decides which model may receive them ([Models](models.md)) | Built |
| Names | Not masked | Planned |
| Document corrections | Values an extraction learned from are shown masked | Built |

## Audit and evidence

Ops AI records every security-relevant change and every call to an outside system. The records are:

- the audit log
- the tool call log
- the credential, allow-list, connection and storage audits
- the run journal
- each review decision
- the model call log

When someone saves or clears a workflow's schedule, the audit log shows the old and the new schedule written out in
words. For the details of each record and its status, see [Data and database](data-and-database.md#audit-trail).

## With and without these controls

When a reviewer asks who approved a change and which hosts the agent reached, the answer depends on whether these
controls are in place.

<!-- site: before-after caption="Answering a risk review without the controls and with them" -->
- **Without these controls**: Each agent is reviewed on its own, from its code.
  - One unreviewed change to a customer's account could be enough to end the pilot
  - Answering an auditor's question can take days of reading code
- **With Ops AI**: You answer by pointing to a row in a log.
  - Each action that changes data waits for a named person, who approves the exact input they saw
  - No host is reachable until a Security admin adds it to the list

## Platform hardening

| Item | What holds |
|---|---|
| Network | Only the entry point publishes a port. On Kubernetes, a network policy admits platform-service's private port only from the other services |
| Containers | Non-root (uid 10001). On Kubernetes: every capability dropped, no privilege escalation, read-only root filesystem except the console, the runtime's default seccomp profile |
| Database | One login per service with row rights on its own tables only; no running container can change the schema when your DBA applies it |
| Service calls | Each service signs its calls with its own Ed25519 key, and a callee accepts only the calls that caller is allowed to make. An id placed in a call's path (a file the model names to `read_file`, a tool name) is sent as one encoded path segment, and an id holding a slash or made of dots names no file, so it cannot reach another route |
| File content given to the model | An attached file's pages and knowledge passages go in labelled data blocks the model is told never to follow. Text in them that opens or closes a data block, in any letter case or spacing, is escaped, so a file cannot end its block early or forge a knowledge passage |
| Oversized files | The reader and the page images share the same limits: at most 2,000 pages, a page drawn at most 16 million pixels (a larger page at a lower resolution), an image frame over 50 million pixels never decoded, and 60 seconds per page in a background read |
| Plugins in an image | Each pin is a full commit plus the sha256 digest of the plugin's folder; the build refuses a pin with no digest or a download that differs from it |
| Policy engine | The gateway writes its policy into the policy engine at start and reports unhealthy if the engine serves a different one; token expiry is judged by the gateway's clock |
| Telemetry | None. Nothing in the platform calls home |
