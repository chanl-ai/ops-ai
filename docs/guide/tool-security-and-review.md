# Tool security and review

Status: draft for review, written 2026-12-08 from the code of develop (`packages/ops_access/src/ops_access/policies.py`, `services/tools-service/src/ops_tools/modules/`). Where a rule below is decided but not built, it says so.

This page answers four questions about the tools your agents and workflows call: which changes to a tool wait for the Security team and why, when a call to a tool asks a person first, who decides each, and which settings change any of it. It replaces the scattered notes in the pages listed at the end.

## The two checks

A tool has two separate checks, and they answer different questions.

| Check | Question | When it happens | Who answers |
|---|---|---|---|
| Security review | May this tool, as changed, be used at all? | When a version of a tool is published | The Security team, for a change that loosens the tool; the tool's own team for any other change that its team's publish setting sends to review |
| Ask first (approval) | May this one call run now? | Each time a write is called | The person in the chat, or a reviewer, as the tool, its app and its team say |

A read never waits for either check on a call. Reading is not a change.

## What Security reviews

A tool is a set of operations in a module. Edits are staged and a publish makes them live; until a version is approved, calls keep using the published operations. A publish is a major change, and goes to Security, when it can let a call do more, reach further or run with less oversight than the version people already approved. Everything else publishes at once, unless the team's publish setting says every publish waits.

| Change | Review? | Why | Code |
|---|---|---|---|
| New operations from an import or a discovery | Major | New reach, read or write | `service.py:1753`, `:1935` |
| A read made a write, or a write made a read | Major | The contract an agent was approved against changed either way | `service.py:2104-2108` |
| Exposing an operation to workflows | Major | A workflow can now call it | `service.py:2125` |
| Method, path or body of a call | Major; headers, transform and timeout are minor | The call reaches a different place or sends something different | `service.py:2376-2386` |
| A field added (required, or with a default), removed, retyped, allowed values or default changed | Major; wording edits are minor | What calls send changed | `service.py:2496-2513` |
| The approval answer loosened: from asking a reviewer to asking the person, to asking nobody, or handed back to the app and team | Major today. See "Decided 2026-12-08" below | Fewer people stand between the call and the system | `service.py:2143` |
| Reviewer role cleared (anyone who can approve) | Major | Wider set of approvers | `service.py:2154` |
| Amount limit raised | Major; lowered is minor | Larger payments run | `service.py:2163` |
| Fewer approvers (2 to 1) | Major; more is minor | Fewer people agree | `service.py:2169` |
| A different approving team | Major | Another team decides | `service.py:2186` |
| Step-up on approval switched on or off | Major | Part of the approval policy | `service.py:2192` |
| "Signs in as a person only" switched off | Major | A run with nobody behind it may sign in with the team's backup account | `service.py:2198` |
| Record binding widened or removed | Major; narrowed is minor | The call may touch more records | `service.py:2225` |
| A code operation allowed a new tool or secret | Major; an edit to the source alone is minor | Widens what the function reaches | `service.py:2269` |
| Scopes, description, rate limit, mock answers | Minor | No reach added; scopes only ask for more consent | `service.py:2158` (rate limit), `:2205` (scopes), `:2208` (description), `:2236` (mock answers) |
| Changes Security declined, sent again | Major | They are sent as they stand | `service.py:2542` |

If the team's publish setting is unreadable, every publish waits (`modules/policy.py:42-43`).

Other changes to a tool's surroundings are reviewed by who holds the cell, not by version: new addresses outside the allow-list wait for the Security team under the New app addresses setting; secrets are written under the secrets cells in the Settings table below.

### Decided on asking first

Making a tool ask first (asking the person, or a reviewer) applies at once with no Security review. Only a change that loosens a tool goes to review: asking nobody, handing the answer back to the app and team, raising a limit, removing an approver, and so on from the table. Why: a tool that asks is safer than one that does not, so a review adds a wait and protects nothing.

Not built. Today the code treats every approval change except "ask a reviewer" as major (`service.py:2141-2143`), so asking the person sends a version to Security and an ask staged on a module waits for a publish. A team admin can already make a tool ask at once, without a version, through the team's per-app answer for that tool (`modules/policy.py`, `answer`: an entry `tool:<name>` in Approval by app replaces the tool's own setting).

## How a write decides

For a write, one rule decides whether the call waits and who answers (`effective_answer`, `policies.py:550-602`). The most specific level wins: the tool's own answer, then the app's entry in Approval by app, then the team's Ask before an agent changes anything in an app. Each level says none, the person or a reviewer.

| Situation | What happens | Code |
|---|---|---|
| Any read | Never waits | `policies.py:569` |
| Write, nothing saved at any level | Runs at once | `policies.py:581-583` |
| Write over MCP | Waits for a reviewer, because nobody is in the chat; a call that only makes a draft does not wait | `policies.py:574-577` |
| Tool that needs two approvers | Always asks a reviewer; the same person cannot approve twice | `policies.py:578-580` |
| "Ask the person" in a workflow | Goes to a reviewer, since nobody is in the chat | `policies.py:592` |
| Test run of a write on a live account | Asks the person while Test runs ask is on | `policies.py:596` |
| Write on a test account | Never asks while Test accounts never ask is on | `policies.py:600` |
| The team's rules cannot be read | The write waits for a reviewer | `policies.py:572` |
| The Security team's floor | No level may ask for less than the floor's answer | `policies.py:589-591` |

An approval is a token tied to the tool, the step and the exact input the approver saw; any change to the input voids it.

## Who decides

| Decision | Who | Cell (checked by `can()`) | Notes |
|---|---|---|---|
| Security review of a tool version | Whoever holds Decide on reviews in the workspace's Security team; the asker never | `reviews.decide` in the Security team | Admin, Builder and Reviewer hold it by default (`catalogue.py` grid); a change that is not a security change goes to the module's team instead (`tool_module_reviews.py:115-118`) |
| Publishing a tool version | A person on the team | `tools.publish` | Admin and Builder |
| Staging edits to a tool | A person on the team | `tools.edit` | Admin and Builder |
| A write waits for a person | The person in the chat | the chat's own check | Only the person who asked answers an ask in chat |
| A write waits for a reviewer | A holder of the cell, of the role the tool or team names | `reviews.decide` in the run's team | Admin, Builder, Reviewer |
| Whether the asker may decide | The team's rule | `requesterMayDecide`; an Admin of the team always may | See Settings |
| New outside addresses | Security team | `secrets_egress.decide` in the Security team | Policy New app addresses says who |
| Approval rules and the floor | Team admin, and the Security team | `approvals.manage` in the team; `settings.manage` in the Security team for the floor | The floor wins |

## Settings

Every setting that changes the behaviour above. Built from `POLICIES` in `ops_access/policies.py` and from the tool-module code, not from the docs. "Console" is the page where it is changed.

| Setting | Console | Who may change it | Default | Effect |
|---|---|---|---|---|
| Ask before an agent changes anything in an app (`appChanges`): on or off, who answers (person or reviewer), reviewer role | Governance › Policies › Approvals | `approvals.manage` in the team (team Admin), above the Security team's floor | Off: no team asks | Writes of any app wait for the person in the chat or a reviewer. Sub-switches: Test accounts never ask (on), Test runs ask (on), Makers ask (a new workspace turns it off, so a wait a plugin declared is not the answer) |
| Approval by app (`appChangesByApp`), including an entry `tool:<name>` for one tool | Governance › Policies › Approvals, and the tool's page | `approvals.manage` in the team | No app listed: every app follows the team | Per app or tool: follow the team, none, the person, a reviewer. Applies at once and needs no version |
| Approve every tool write, Approve writes of these apps, Apps that change without asking (`toolWritesNeedApproval`, `appWritesNeedApproval`, `appsChangeWithoutAsking`) | Governance › Policies | `approvals.manage` in the team | Derived from the two rows above | Older forms of the same answers; a change writes into the two rows above and the forms are kept for one release |
| Requester may decide (`requesterMayDecide`) | Governance › Policies › Approvals › Advanced | `approvals.manage` in the team | On: the asker may also decide. Off is the two-person rule | Off: someone else decides, 403 `own_request`; an Admin of the team is never bound |
| Approval floor (`approvalsFloor`) | Governance › Policies | `settings.manage` in the Security team | No floor | Locks the least every team asks: whoever asked never decides; an agent's change to an app waits for the person or a reviewer. A looser team value is refused 409 `approval_floor` |
| Step-up on every approval (`stepUp`) | Governance › Policies | `settings.manage` in the Security team | Off | Every approver signs in again before deciding. Off: only operations that ask for it |
| Publish reviews (`publishReview`), per team and area, tools included | Settings › Policies › Publish reviews | `reviews.manage` in the team | Major changes only | `always`: every publish waits. `major`: a major one waits. `never`: a minor one goes live at once. A major change to a tool waits under every value |
| Review deadline (`reviewSlaHours`) | Governance › Policies | `reviews.manage` | 8 hours | How long a publish review waits before it shows as overdue |
| New app addresses (`egressNewHosts`) | Governance › Policies; the list is at Settings › Egress | `settings.manage` in the Security team | Ask Security | What an unlisted address does: wait for Security, builders allow it, any public address, or refused. Private, loopback, link-local and metadata addresses are never reached unless listed; https only |
| Egress allow-list | Settings › Egress | `secrets_egress.manage` in the Security team | Empty | Every outbound call must be to a listed host |
| Only Security adds secrets (`securityTeamAddsSecrets`) | Governance › Policies | `settings.manage` in the Security team | Off: builders add their team's secrets | On: only the Security team adds them. A secret in a header makes a tool change major |
| Check before sending (`checkBeforeSend`) | Governance › Policies | `workflows.manage` | Off | Each write the team sends is checked against its sending policy first; a failure waits for a person |
| Assistant connection length (`mcpConnectionHours`) | Governance › Policies | `settings.manage` in the Security team | 8 hours | How long an assistant stays connected over MCP before the person signs in again |
| Per tool: approval answer, reviewer role, approvers (1 or 2), step-up, amount limit, signs in as a person only, record binding | Tools › the tool › operation › Access and approval | Stage with `tools.edit`, publish with `tools.publish` | Not set: the app and team decide | See the review table: loosening any of them is a major change |

Where a console label above differs from a page, the page title is from `policy.title` and the route is under `apps/console/src/app/govern/policies` and `settings/policies`. The two policies the console shows for the same fact (`appChanges` and its derived forms) are read by one function, so they cannot disagree.

## Pages that disagree with code

Each row is a claim in an existing page that the code contradicts. The first four need an edit in their page; the last is the decided change, not yet built. Pages were read for these claims by search, not line by line, so more may exist; the replacement step re-reads each page.

| Page | Claim | What the code does |
|---|---|---|
| `docs/security/access-approvals-and-audit.md:66-68` | "Each team and area can instead review every publish or none", and approval-rule changes are reviewed whatever the team chose | A major change to a tool waits under every publish setting, `never` included (`service.py:2538`: `waits = major or mode == "always"`). Making a tool ask a reviewer is a minor change, so a tightening is not reviewed (`service.py:2143`) |
| `docs/guide/security-and-governance.md:91` | "Every write over MCP waits for a person" | It waits for a reviewer, not the person (`policies.py:576-577`), and a call that only makes a draft does not wait (`policies.py:574-575`) |
| `docs/services/tools-service/overview.md:87` | The operation's own `requires_approval` setting is edited and loosening it is major | The stored flag is kept for older readers only; the answer is the approval mode (`service.py:2133-2149`, `modules/policy.py` `answer`) |
| `docs/services/tools-service/overview.md:139` | Every change to the write approval policy is reviewed by Security before calls see it | Step-up and approving-team changes are (`service.py:2186-2192`); a lowered amount limit, more approvers and asking a reviewer are minor and publish without review (`:2163`, `:2169`, `:2143`) |
| Every page that says changing an approval to ask the person goes to Security | The 2026-12-08 decision says asking applies at once | Not built (`service.py:2143`) |

## Pages this one replaces

This page is the one place for tool security and review. The pages below keep their other content and link here instead of repeating these rules: `guide/security-and-governance.md` (Approvals section), `security/access-approvals-and-audit.md`, `design/tools/tool-system.md`, `architecture/tool-lifecycle.md`, `console/tools-design.md`, `services/tools-service/overview.md`. The planning pages `approvals-settings.html`, `security-review.md` and `next-up/tools.md` in the planning folder are superseded for these rules once this page is approved.
