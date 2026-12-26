# Tool security and review

Status: current. Checked against the tool, approval and console code on 2026-12-08; a rule that is decided but not built says so.

This page covers the tools your agents and workflows call: which changes wait for a Security review, when a call asks a person first, who answers each, and which settings change any of it. The first sections are for admins; the later ones are for people who write tools.

Three words are used one way throughout. A Security review is the check on a published tool version. An approval is the check on one call to a tool. An approver is the person who answers an approval. A major change is one that can let a call do more, reach further or run with less oversight than the version people already approved.

## What you do, in order

| Step | Where | What you set |
|---|---|---|
| 1. Set the team's default for writes | Settings › Govern › Policies › Approvals | Whether an agent asks before it changes anything in an app, and who answers |
| 2. Set one app or one tool | The same page, section By app; for one tool, the operation sheet in Data › Tools | An answer for that app or tool, which wins over the team's default |
| 3. Edit and publish a tool | Data › Tools › the tool | A version is staged, then published; a major change waits for a Security review |
| 4. Answer a Security review or an approval | Work › Human Tasks | Approve, reject or return, with a reason for a reject or return |
| 5. Tune who may decide, limits and deadlines | Settings › Govern › Policies | See the Settings table |

## Where a review gets answered

Open Work › Human Tasks. A tool version that needs a Security review waits there, with the other reviews and publishes. Govern › Reviews lists every review, past and present. The review names the tool, the version and what it adds, removes and changes since the published one.

| Question | Answer |
|---|---|
| Which team answers | The workspace's Security team for a security change; the tool's own team for any other change |
| Which permission lets someone answer | The Decide reviews permission in that team. The Admin, Builder and Reviewer roles hold it by default. The built-in Security admin role does not, so assigning it alone does not let someone decide |
| No Security team named | Nobody can answer a security change until a workspace admin names the team |
| May the person who asked answer | Yes, by default. The person who asked may decide unless the Two-person rule is on |
| After the Two-person rule is on | Whoever asked for the review, or saved the version, is refused: "You asked for <what>, so someone else has to decide it." For a security change the rule that applies is the Security team's own, and an Admin of the Security team may still decide their own request, as may a workspace-wide Admin |
| Under the Security team's minimum | When the minimum includes the Two-person rule, it applies to every team, whatever the team chose. A minimum that sets only the approval answer leaves the rule as each team set it. The same Admin exception holds |
| A reason | Rejecting or returning needs one |
| Who takes a request back | Only the person who asked, while it waits |

The Security team's minimum for approvals has no console screen. Today it is set through the policies API by someone who holds the Change settings permission in the Security team. A team that wants it asks that admin to set it.

An approval for one call follows the same rule about who asked, with the same Admin exception.

## Settings

Each setting was checked against the code on develop on 2026-12-08. Settings pages sit under Settings › Govern in the settings sidebar; the others are in the main menu.

| Setting (label on screen) | Where | Who may change it | Default | Effect |
|---|---|---|---|---|
| Ask before an agent changes anything in an app | Settings › Govern › Policies › Approvals | Manage approvals in the team, above the Security team's minimum | Off, so no team asks | A write waits for the person in the chat (Ask the person) or a reviewer (Ask a reviewer, with the role you choose). The same page holds Test accounts never ask (on), Test runs on live accounts ask first (on) and Writes an app or template marks "ask first" wait for approval (off on a new workspace, so a plugin's own "ask first" no longer decides; the team and app settings do) |
| By app, including one tool | Settings › Govern › Policies › Approvals, section By app; for one tool, the operation's When an agent calls this tool | Manage approvals in the team | No app listed, so every app follows the team | Per app or tool: Use the app's setting, Don't ask, Ask the person, Ask a reviewer. Applies at once and needs no version |
| Two-person rule | Settings › Govern › Policies › Approvals › Advanced | Manage approvals in the team, above the Security team's minimum | Off, so the person who asked may decide | On: the person who asked cannot decide their own request. An Admin of the deciding team is not bound |
| The Security team's minimum for app changes | No screen yet; set through the policies API | Change settings in the Security team | None | The least any team asks before an agent changes an app: the person or a reviewer. A team value that asks for less is refused |
| The Security team's minimum for the Two-person rule | No screen yet; set through the policies API | Change settings in the Security team | None | When set, every team has the Two-person rule on: the person who asked never decides, except an Admin of the deciding team. A team that turns it off is refused |
| Approve every tool write, Approve writes of these apps, Apps that change without asking | Not shown in the console; changing Approvals changes them | Manage approvals in the team | Follow the three rows above | Older forms of the same answers, kept for one release |
| Step-up on every approval (approvers sign in again before deciding) | Govern › Policies | Change settings in the Security team | Off | Every approver signs in again before deciding. Off: only operations that ask for it |
| Review before publishing, per team and area, tools included | Settings › Govern › Policies › Publish reviews | Manage reviews in the team | Major changes only | Always review, Major changes only, or Publish at once. A major change to a tool waits under every value |
| Review deadline | Govern › Policies | Manage reviews in the team | 8 hours | How long a Security review waits before it shows as overdue |
| New app addresses | Govern › Policies | Change settings in the Security team | Ask Security | What an address that is not on the list does: wait for Security, builders allow it, any public address, or refused. Internal addresses, including the cloud provider's own, are never reached unless listed; https only |
| Addresses tools may call (Egress) | Settings › Govern › Security › Egress, button Add host | Manage secrets and egress in the Security team | Empty | Every outbound call must be to a listed host |
| Only Security adds secrets | Govern › Policies | Change settings in the Security team | Off, so builders add their team's secrets | On: only the Security team adds them. Secrets are on Data › Secrets |
| Check before sending | Govern › Policies | Manage workflows | Off | Each write the team sends is checked against its sending policy first; a failure waits for a person |
| Assistant connection length | Govern › Policies | Change settings in the Security team | 8 hours | How long an assistant connected over MCP, such as Claude, stays connected before the person signs in again |
| Per tool: When an agent calls this tool, Approvals per call, Approving asks for a step-up, Amount limit, Access | Data › Tools › the tool › an operation › Limits and approval | Stage with Edit tools, publish with Publish tools | Not set, so the app and team decide | Changing any of them can be a major change; see the next section. The operation's reviewer role and its sign-in as a person only are in the same sheet; this page did not read their labels |

## What waits for a Security review

A tool is a set of operations in a module. Edits are staged and a publish makes them live; until a version is approved, calls keep using the published operations. A publish goes to Security when it contains a major change. Everything else publishes at once, unless the team's publish setting says every publish waits. If that setting cannot be read, every publish waits.

| Change | Review? | Why |
|---|---|---|
| New operations from an import or a discovery | Major | New reach, read or write |
| A read made a write, or a write made a read | Major | The contract an agent was approved against changed either way |
| Exposing an operation to workflows | Major | A workflow can now call it |
| Method, path or body of a call | Major; headers, transform and timeout are minor | The call reaches a different place or sends something different |
| A field added, removed, retyped, or its allowed values or default changed | Major; wording edits are minor | What calls send changed |
| The approval answer set to anything but Ask a reviewer | Major today, even when the change asks for more. See "Decided on asking first" | Fewer people may stand between the call and the system |
| Reviewer role cleared, so anyone who can approve may | Major | Wider set of approvers |
| Amount limit raised | Major; lowered is minor | Larger payments run |
| Fewer approvers (2 to 1) | Major; more is minor | Fewer people agree |
| A different approving team | Major | Another team decides |
| Step-up on approval switched on or off | Major | Part of the approval policy |
| Signs in as a person only, switched off | Major | A run with nobody behind it may sign in with the team's backup account |
| Record binding widened or removed (the limit that keeps a call to the records of the case it runs in) | Major; narrowed is minor | The call may touch more records |
| A code operation allowed a new tool or secret | Major; an edit to the source alone is minor | Widens what the function reaches |
| Scopes, description, rate limit, mock answers | Minor | No reach added; scopes only ask for more consent |
| Changes Security declined, sent again | Major | They are sent as they stand |

Other changes sit outside a tool's versions. The permission to make them decides: an address outside the list waits for the Security team (setting New app addresses), and secrets are changed by whoever holds the secrets permissions.

### Decided on asking first

Not built yet. Decided 2026-12-08: making a tool ask first (asking the person, or a reviewer) will apply at once, with no Security review. Only a change that loosens a tool will go to review: asking nobody, handing the answer back to the app and team, raising a limit, removing an approver. A tool that asks is safer than one that does not, so a review would add a wait and protect nothing.

Today every approval answer except Ask a reviewer is a major change, so asking the person sends a version to review, and an ask staged on a module waits for a publish. A team admin can already make a tool ask at once, without a version, through By app: an entry for the tool replaces the tool's own setting.

## How a write decides

One rule decides whether a write waits and who answers. The most specific level wins: the tool's own answer, then the app's entry in By app, then the team's Ask before an agent changes anything in an app. Each level says none, the person or a reviewer.

| Situation | What happens |
|---|---|
| Any read | Never waits |
| Write, nothing saved at any level | Runs at once |
| Write from an assistant connected over MCP | Waits for a reviewer, because nobody is in the chat; a call that only makes a draft does not wait |
| Tool that needs two approvers | Always asks a reviewer; the same person cannot approve twice |
| Ask the person, in a workflow | Goes to a reviewer, because nobody is in the chat |
| Test run of a write on a live account | Asks the person while Test runs on live accounts ask first is on |
| Write on a test account | Never asks while Test accounts never ask is on |
| The team's rules cannot be read | The write waits for a reviewer |
| The Security team's minimum | No level may ask for less than the minimum's answer |

An approval record is tied to the tool, the step and the exact input the approver saw; any change to the input voids it.

## Who does each step

| Step | Who | Permission |
|---|---|---|
| Stage edits to a tool | A person on the team | Edit tools: Admin and Builder |
| Publish a tool version | A person on the team | Publish tools: Admin and Builder |
| Answer a Security review | See "Where a review gets answered" | Decide reviews in the Security team, or the tool's team for a change that is not a security change |
| A write waits for the person | The person in the chat | Only the person who asked answers an ask in chat |
| A write waits for a reviewer | A holder of the permission, with the role the tool or team names | Decide reviews in the run's team |
| New outside addresses | The Security team | Decide secrets and egress in the Security team; New app addresses says who |
| Approval rules | The team's admin | Manage approvals in the team, inside the Security team's minimum |
| The minimum | The Security team's admin | Change settings in the Security team |
