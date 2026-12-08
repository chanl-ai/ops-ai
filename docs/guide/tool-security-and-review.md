# Tool security and review

Status: draft for review, written 2026-12-08 from the code of develop (`packages/ops_access/src/ops_access/policies.py`, `services/tools-service/src/ops_tools/modules/`, `services/agents-service/src/ops_agents/api/`) and the console screens in `apps/console/src`. Where a rule below is decided but not built, it says so.

This page answers four questions about the tools your agents and workflows call: which changes to a tool wait for Security and why, when a call to a tool asks a person first, who decides each, and which settings change any of it. It replaces the scattered notes in the pages listed at the end. The first two sections are for admins; the rest is for people who write tools.

## Where a review gets answered

A tool version that needs review shows up in the Human Tasks queue, with other reviews and publishes. Open Govern › Reviews (the page is titled "All tasks"). The review names the tool, the version and what it adds, removes and changes since the published one.

| Question | Answer | Code |
|---|---|---|
| Which team answers | The workspace's Security team for a security change; the tool's own team for any other change | `tool_module_reviews.py:115-118` |
| Which cell lets someone answer | Decide on reviews (`reviews.decide`) in that team. The Admin, Builder and Reviewer roles hold it by default | `publish_reviews.py:245-249` |
| No Security team named | Nobody can answer a security change until a workspace admin names the team | `check.py:219-226` |
| May the person who asked answer | Yes, by default. The team's Requester may decide setting is on, and the asker may then decide as far as their role allows | `policies.py:73-86`, `check.py:201-209` |
| After a team turns on the Two-person rule | The asker, and whoever saved the version, are refused with 403 `own_request`. An Admin of the deciding team still may. For a security change that is an Admin of the Security team, not an Admin of the tool's team | `publish_reviews.py:252-263`, `check.py:201-209` |
| Under the Security team's approval floor | The floor takes the Requester may decide setting away from every team, so the two-person rule applies. The Admin exception in the row above still holds, because `can` checks it before the floor is read | `policies.py:493-494`, `check.py:201-209` |
| A reason | Rejecting or returning needs one | `publish_reviews.py:288-289` |
| Who withdraws | Only the person who asked, while it waits | `publish_reviews.py:370` |

The approval floor has no console screen. Today it is set with `PUT /v1/policies/approvalsFloor` by someone who holds Change settings (`settings.manage`) in the Security team, and the console hides it from Govern › Policies on purpose (`apps/console/src/lib/approval-rules.ts:26`). Until its screen ships, a team that wants it set asks the Security team's admin to send that call.

The same asker rule decides every ask-first approval on a call, with the same Admin exception (`tools-service/.../service.py:2770`).

## Settings

Every setting that changes the behaviour on this page, built from `POLICIES` in `ops_access/policies.py` and from the tool-module code. "Where" is the console path with the labels the screens draw: Settings pages sit under Settings › Govern in the settings sidebar; the others are in the main menu.

| Setting (label on screen) | Where | Who may change it | Default | Effect |
|---|---|---|---|---|
| Ask before an agent changes anything in an app (`appChanges`) | Settings › Govern › Policies › Approvals | Manage approvals (`approvals.manage`) in the team, above the Security team's floor | Off, no team asks | Writes of any app wait for the person in the chat ("Ask the person") or a reviewer ("Ask a reviewer", with the role you choose). The same page holds Test accounts never ask (on), Test runs on live accounts ask first (on) and Writes an app or template marks "ask first" wait for approval (off on a new workspace) |
| By app, including one tool (`appChangesByApp`) | Settings › Govern › Policies › Approvals, section By app; for one tool, the operation's "When an agent calls this tool" | Manage approvals in the team | No app listed, every app follows the team | Per app or tool: Use the app's setting, Don't ask, Ask the person, Ask a reviewer. Applies at once and needs no version |
| Two-person rule (`requesterMayDecide`, stored the other way round) | Settings › Govern › Policies › Approvals › Advanced | Manage approvals in the team, above the floor | Off, so the asker may decide | On: someone else decides, 403 `own_request`; an Admin of the deciding team is not bound |
| Approval floor (`approvalsFloor`) | No screen. `PUT /v1/policies/approvalsFloor` | Change settings (`settings.manage`) in the Security team | No floor | The least every team asks: whoever asked never decides (an Admin of the deciding team excepted), and an agent's change to an app waits for the person or a reviewer. A looser team value is refused 409 `approval_floor` |
| Step-up on every approval (`stepUp`) | Govern › Policies | Change settings in the Security team | Off | Every approver signs in again before deciding. Off: only operations that ask for it |
| Review before publishing (`publishReview`), per team and area, tools included | Settings › Govern › Policies › Publish reviews | Manage reviews (`reviews.manage`) in the team | Major changes only | Always review, Major changes only, or Publish at once. A major change to a tool waits under every value |
| Review deadline (`reviewSlaHours`) | Govern › Policies | Manage reviews (`reviews.manage`) | 8 hours | How long a publish review waits before it shows as overdue |
| New app addresses (`egressNewHosts`) | Govern › Policies | Change settings in the Security team | Ask Security | What an unlisted address does: wait for Security, builders allow it, any public address, or refused. Private, loopback, link-local and metadata addresses are never reached unless listed; https only |
| Egress hosts and ranges | Settings › Govern › Security › Egress, button Add host | Manage secrets and egress (`secrets_egress.manage`) in the Security team | Empty | Every outbound call must be to a listed host |
| Only Security adds secrets (`securityTeamAddsSecrets`) | Govern › Policies | Change settings in the Security team | Off, builders add their team's secrets | On: only the Security team adds them. The secrets themselves are on Data › Secrets. A secret in a header makes a tool change major |
| Check before sending (`checkBeforeSend`) | Govern › Policies | Manage workflows (`workflows.manage`) | Off | Each write the team sends is checked against its sending policy first; a failure waits for a person |
| Assistant connection length (`mcpConnectionHours`) | Govern › Policies | Change settings in the Security team | 8 hours | How long an assistant stays connected over MCP before the person signs in again |
| Per tool: When an agent calls this tool, Approvals per call, Approving asks for a step-up, Amount limit, Access | Data › Tools › the tool › an operation › Limits and approval | Stage with `tools.edit`, publish with `tools.publish` | Not set, the app and team decide | See the review table below: loosening any of them is a major change. The operation's reviewer role and its sign-in as a person only are in the same sheet; this page did not read their labels |

Three older policies (Approve every tool write, Approve writes of these apps, Apps that change without asking) are derived from the Approvals page and are not listed on Govern › Policies. Changing one writes into the two approval rows above, so the two cannot disagree.

Where a Govern › Policies row has a label in the console, it is the policy's `title` in `policies.py`.

## The two checks

A tool has two separate checks, and they answer different questions.

| Check | Question | When it happens | Who answers |
|---|---|---|---|
| Security review | May this tool, as changed, be used at all? | When a version of a tool is published | The Security team, for a security change; the tool's own team for any other change that its team's publish setting sends to review |
| Ask first (approval) | May this one call run now? | Each time a write is called | The person in the chat, or a reviewer, as the tool, its app and its team say |

A read never waits for either check on a call. Reading is not a change.

## What Security reviews

A tool is a set of operations in a module. Edits are staged and a publish makes them live; until a version is approved, calls keep using the published operations. A publish is a major change, and goes to review, when it can let a call do more, reach further or run with less oversight than the version people already approved. Everything else publishes at once, unless the team's publish setting says every publish waits.

| Change | Review? | Why | Code |
|---|---|---|---|
| New operations from an import or a discovery | Major | New reach, read or write | `service.py:1753`, `:1935` |
| A read made a write, or a write made a read | Major | The contract an agent was approved against changed either way | `service.py:2104-2108` |
| Exposing an operation to workflows | Major | A workflow can now call it | `service.py:2125` |
| Method, path or body of a call | Major; headers, transform and timeout are minor | The call reaches a different place or sends something different | `service.py:2376-2386` |
| A field added (required, or with a default), removed, retyped, allowed values or default changed | Major; wording edits are minor | What calls send changed | `service.py:2496-2513` |
| The approval answer loosened: from asking a reviewer to asking the person, to asking nobody, or handed back to the app and team | Major today. See "Decided on asking first" below | Fewer people stand between the call and the system | `service.py:2143` |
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

Other changes to a tool's surroundings are reviewed by who holds the cell, not by version: new addresses outside the allow-list wait for the Security team under New app addresses; secrets are written under the secrets cells in the Settings table above.

### Decided on asking first

Making a tool ask first (asking the person, or a reviewer) applies at once with no Security review. Only a change that loosens a tool goes to review: asking nobody, handing the answer back to the app and team, raising a limit, removing an approver, and so on from the table. Why: a tool that asks is safer than one that does not, so a review adds a wait and protects nothing.

Not built. Today the code treats every approval change except "ask a reviewer" as major (`service.py:2141-2143`), so asking the person sends a version to review and an ask staged on a module waits for a publish. A team admin can already make a tool ask at once, without a version, through By app: an entry `tool:<name>` replaces the tool's own setting (`modules/policy.py`, `answer`).

## How a write decides

For a write, one rule decides whether the call waits and who answers (`effective_answer`, `policies.py:550-602`). The most specific level wins: the tool's own answer, then the app's entry in By app, then the team's Ask before an agent changes anything in an app. Each level says none, the person or a reviewer.

| Situation | What happens | Code |
|---|---|---|
| Any read | Never waits | `policies.py:569` |
| Write, nothing saved at any level | Runs at once | `policies.py:581-583` |
| Write over MCP | Waits for a reviewer, because nobody is in the chat; a call that only makes a draft does not wait | `policies.py:574-577` |
| Tool that needs two approvers | Always asks a reviewer; the same person cannot approve twice | `policies.py:578-580` |
| "Ask the person" in a workflow | Goes to a reviewer, since nobody is in the chat | `policies.py:592` |
| Test run of a write on a live account | Asks the person while Test runs on live accounts ask first is on | `policies.py:596` |
| Write on a test account | Never asks while Test accounts never ask is on | `policies.py:600` |
| The team's rules cannot be read | The write waits for a reviewer | `policies.py:572` |
| The Security team's floor | No level may ask for less than the floor's answer | `policies.py:589-591` |

An approval is a token tied to the tool, the step and the exact input the approver saw; any change to the input voids it.

## Who does each step

| Step | Who | Cell (checked by `can()`) |
|---|---|---|
| Stage edits to a tool | A person on the team | `tools.edit`: Admin and Builder |
| Publish a tool version | A person on the team | `tools.publish`: Admin and Builder |
| Answer a Security review | See "Where a review gets answered" | `reviews.decide` in the Security team, or the tool's team for a non-security change |
| A write waits for a person | The person in the chat | The chat's own check; only the person who asked answers an ask in chat |
| A write waits for a reviewer | A holder of the cell, of the role the tool or team names | `reviews.decide` in the run's team |
| New outside addresses | The Security team | `secrets_egress.decide` in the Security team; New app addresses says who |
| Approval rules | Team admin | `approvals.manage` in the team, inside the floor |
| The floor | The Security team's admin | `settings.manage` in the Security team |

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
