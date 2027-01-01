# Roles and permissions

Status: current, 2026-11-20. This is the one page for who may do what in Ops AI, approvals included ([Approvals](#approvals)). Before asking an access
question, look it up in [Access rules](#access-rules); before writing a refusal, a role check, a lock or a
closed default, look it up in the [Exceptions register](#exceptions-register). Code is cited at commit `c96319da`.
The grid below is generated from `packages/ops_access` and checked by `make python-verify`; the register is checked by
`scripts/check_access_exceptions.py` on every commit: every 403 (typed errors included) and every 409 code against a
line of `access-exceptions-allowlist.txt`, every line's row against this register (a resolved row holds no lines; a
line added on a row with no decision fails, and the lines already on one are printed for review), and every
exception line a pull request adds, which needs an approving review on it from a maintainer listed (by hash) in
`.github/standards-maintainers.txt`, or a pull request authored by one (GitHub refuses self-approval); CI's `maintainer-review` job reads the review from GitHub, so no commit message
approves anything.

## How access is decided

Every access decision is one call, `ops_access.can(principal, area, action, team=, owner=, not_by=, requested_by=)`
(`packages/ops_access/src/ops_access/check.py:127`). It answers from two sources and nothing else:

| Source | What it holds | Who changes it |
|---|---|---|
| The roles grid | Role × (area, action) cells, scope `all` or `own`; a person holds roles per team through assignments | Admins (`access` cells) |
| Govern › Policies | Stricter rules a workspace or team switches on, each with an open default | Whoever holds the policy's `changed_by` cell |

The rules for both (CLAUDE.md "No hard coding"):

| Rule | Consequence |
|---|---|
| Every permission and approval is a grid cell or a setting | Each one is a cell an admin ticks in the roles grid or a policy an admin changes. A rule that is neither is a defect, or a register row that says why |
| Defaults are open, except the safe approval defaults | A new workspace meets no control until an admin sets one, except the rows listed below. Each is still a setting a team can loosen |
| Admins can do everything | The built-in Admin role holds every cell in its team (migration `0016_admin_every_cell`). The exceptions are rows E02, E26 and E27 |
| A refusal behind neither the grid nor a policy is a defect | Unless the [Exceptions register](#exceptions-register) records a decision for it |
| Definitions are database records | Built-in workflows, roles and task types are seeded and editable through `can()`, never locked in code |
| Security sits in the step that acts | Separation of duties is a step setting (`notDecidedBy`) and the Approvals · decide cell (who may approve their own requests), never a lock on a definition. A review step that names its deciding role (`reviewerRole`) is decided only by who holds that role in the run's team, checked by `can(role=)` as a chat review naming its reviewer is |

Approvals follow the team's roles: the person who asked for, saved or started a decision takes it only where a role
they hold in the deciding team has Approvals · decide (Admin only by default; a workspace admin may tick it on a custom
role). Everyone else is refused their own request (403 `own_request`); an API key never holds the cell, and the dev
header caller holds it as it holds every cell (row E09). Owner decision, 2026-11-23 (three roles, O2 and O4).

The defaults that start closed are AI features off (E03, E36), publish review on major changes (E01), chat
threads read only by whoever started them (E02), personal data masked in AI steps (E34) and new addresses asking
Security (E48). Every policy whose `Open?` column says no in [Policies](#policies) cites its row.

### The always-on baseline

These hold whatever the grid and policies say. A 403 with one of these codes needs no register row
(`BASELINE` in `scripts/check_access_exceptions.py`).

| Control | Codes | Where |
|---|---|---|
| Token identity: every caller is a verified token, key or service token; dev headers only in dev | 401, `permissions_changed`, `api_key_refused`, `not_the_invitee`, `key_not_registered` | `packages/ops_identity/src/ops_identity/resolve.py`, `fastapi.py:13` |
| Tenant isolation: another tenant's record is not found | 404, `tenant_required` | store tenant filter and PostgreSQL row-level security (data model) |
| Team isolation: another team's record is refused naming the owning team | `team_forbidden` (`details.teamId`), `team_required`, `team_mismatch` | `resolve.py:49`, `check.py:203` |
| Scoped service tokens and API keys: a token does only what its scopes or key target say | `scope_required`, `event_not_owned`, `key_target`, `widget_key_other_deployment` | `check.py:212-247`, `require_key_reaches` in `services/agents-service/src/ops_agents/api/auth.py` |
| Embed origin from config: a widget serves only its deployment's allowed origins | `origin_required`, `origin_mismatch`, `origin_not_allowed` | `services/agents-service/src/ops_agents/api/widget_sessions.py:133-153` |
| Secrets hidden: no route returns a secret value; a team's secret never reaches another team or service | `secret_refused`; another team's secret is not found | `services/tools-service/src/ops_tools/store/secrets.py`, secrets |

## Roles

A role is a stored set of cells. A person holds roles per team through assignments: a membership role (`members.role`,
kept equal to a built-in assignment in the same transaction), a grant to them, or a grant to a group they are in
(`groups`, `group_members`, migration `0046_roles_given_to_groups`), each in one team or in every team (`*`), with an
optional expiry (`services/platform-service/src/ops_platform/store/tables.py`, migration `0006_roles`). What they may
do in a team is the union of their unexpired assignments there, `all` over `own`; an assignment in one team grants
nothing in another, and one in `*` applies in every team, a team made later included. `holdings_with`
(`services/platform-service/src/ops_platform/store/roles.py`) is the one read of what applies to a person, for the
token and for `/v1/me/permissions`. The token carries team → role ids as the `access`
claim, each of those roles' stored cells as the `grids` claim (`ops_access.encode_grid`), and the tenant's
`perm_version`; every service reads them locally. A service also asks platform-service for the tenant's current
version (internal `GET /v1/permission-version`, for the tenant its service token names, cached for one second) and refuses an older token with
401 `permissions_changed`; the console renews the token and retries, so a role, grid, assignment or policy change
decides on the person's next request (`packages/ops_identity/src/ops_identity/resolve.py`, D62). When platform-service
does not answer, the last version seen, else the token, decides.

A new workspace starts with five seeded roles, each editable with **Reset to default** and each a starting point for
**New role** (`SEEDED_ROLES`, `packages/ops_access/src/ops_access/catalogue.py`). Two more grids are seeded but
attached by rule, never picked: Security admin and Owner.

| Role | Stored membership value | Meaning | Who holds it |
|---|---|---|---|
| Admin | `admin` | Every cell in the team. Security-team actions still need a role in the Security team | Team admins; Admin in `*` is a workspace admin (an organisation admin) who acts in any team |
| Builder | `builder` | Every cell in the team except people and access (members, roles, assignments), the team's approval rules, the workspace's settings, the team's own settings (`team`: its default agent), and changes to the team's apps and auth configs (`connections.manage`), which stay with Admin; builders read the apps (`connections.view`) and a team may tick `connections.manage` on a custom role (`_NOT_BUILDERS` in `catalogue.py`); builders add, change and remove their own team's secrets (`secrets_egress` create, edit, delete) unless the workspace turns on `securityTeamAddsSecrets` (`_TEAM_SECRETS`) | Team builders |
| Reviewer | `approver` (people read Reviewer) | Reads; decides the team's reviews; in the Security team, decides module security reviews | Team reviewers |
| Viewer | `viewer` | Reads the team's work, chats with its agents | Team viewers; every invite starts here |
| Chat user | `chat_user` | Chats with the team's published agents and reads only their own threads | A first SSO sign-in; a grant; an invite or a role change (E31) |
| Security admin (attached) | (none; given with Admin in the Security team) | Egress, any team's secrets (naming the team), storage settings, module security reviews | Admins of the Security team (`builtin_roles_for`, `catalogue.py`); a Security admin is an Admin of the Security team |
| Owner (attached) | (none) | Transfers, closes and restores the workspace (`workspace.manage`). Granted `install.manage` only in the install's own account: it changes the shared default model every account may call. Owners of accounts made by sign-up or the provisioner do not hold it (E59) | The workspace's one owner, moved only by a transfer (E42). One install serves one account, so the owner is the install admin: the install's first admin becomes it. In the dev seed it is the person the seed file names as `owner` (`services/platform-service/seed/people.json`), who signs in with the demo password, rather than the bootstrap's admin |

Privileged cells (`PRIVILEGED`, `privileged_cells` in `catalogue.py`) are never given through a group: every `access`
cell but `access.view` (which every member holds), `workspace.manage`, `install.manage` and the four Security-team actions; a secret's create, edit and delete are not among them, and a role given through a group holds them in every team but the Security team (the token names it `<role>@group`, `access_role` in `catalogue.py`), so an identity provider cannot move secret writes there when `securityTeamAddsSecrets` is on. A module's
security review (`secrets_egress.decide`) counts only where it grants something, in the Security team or in every
team, so a group may give Reviewer in an ordinary team. Giving a group a role that holds one is refused
(`PrivilegedForGroupError`, `RoleStore.assign`; 409 `privileged_for_group` on `POST /v1/roles/{id}/holders`); a group's assignment whose role gains one later counts for nothing
(`holdings_with`). Taking a group's role away, or a person out of a group, takes back only what that assignment gave.

The grid, generated from `ops_access` (`scripts/roles_matrix.py`; `make python-verify` fails when it is stale). Rows no
role holds are left out.

<!-- roles-matrix:begin (generated by scripts/roles_matrix.py from ops_access; do not edit) -->

`all`: every record in the team; `own`: records the person created or owns; `no`: refused.

| Area | Action | Admin | Builder | Reviewer | Viewer | Security admin | Chat user | Owner |
|---|---|---|---|---|---|---|---|---|
| agents | view | all | all | all | all | no | no | no |
| agents | create | all | all | no | no | no | no | no |
| agents | edit | all | all | no | no | no | no | no |
| agents | publish | all | all | no | no | no | no | no |
| agents | delete | all | all | no | no | no | no | no |
| agents | run | all | all | no | no | no | no | no |
| agents | decide | all | all | all | no | no | no | no |
| agents | manage | all | all | no | no | no | no | no |
| workflows | view | all | all | all | all | no | no | no |
| workflows | create | all | all | no | no | no | no | no |
| workflows | edit | all | all | no | no | no | no | no |
| workflows | publish | all | all | no | no | no | no | no |
| workflows | delete | all | all | no | no | no | no | no |
| workflows | run | all | all | no | no | no | no | no |
| workflows | decide | all | all | all | no | no | no | no |
| workflows | manage | all | all | no | no | no | no | no |
| skills | view | all | all | all | all | no | no | no |
| skills | create | all | all | no | no | no | no | no |
| skills | edit | all | all | no | no | no | no | no |
| skills | publish | all | all | no | no | no | no | no |
| skills | delete | all | all | own | own | no | no | no |
| skills | run | all | all | no | no | no | no | no |
| skills | decide | all | all | all | no | no | no | no |
| skills | manage | all | all | no | no | no | no | no |
| guardrails | view | all | all | all | all | no | no | no |
| guardrails | create | all | all | no | no | no | no | no |
| guardrails | edit | all | all | no | no | no | no | no |
| guardrails | publish | all | all | no | no | no | no | no |
| guardrails | delete | all | all | own | own | no | no | no |
| guardrails | run | all | all | no | no | no | no | no |
| guardrails | decide | all | all | all | no | no | no | no |
| guardrails | manage | all | all | no | no | no | no | no |
| widgets | view | all | all | all | all | no | no | no |
| widgets | create | all | all | no | no | no | no | no |
| widgets | edit | all | all | no | no | no | no | no |
| widgets | publish | all | all | no | no | no | no | no |
| widgets | delete | all | all | no | no | no | no | no |
| widgets | run | all | all | no | no | no | no | no |
| widgets | decide | all | all | all | no | no | no | no |
| widgets | manage | all | all | no | no | no | no | no |
| evals | view | all | all | all | all | no | no | no |
| evals | create | all | all | no | no | no | no | no |
| evals | edit | all | all | no | no | no | no | no |
| evals | publish | all | all | no | no | no | no | no |
| evals | delete | all | all | no | no | no | no | no |
| evals | run | all | all | no | no | no | no | no |
| evals | decide | all | all | no | no | no | no | no |
| evals | manage | all | all | no | no | no | no | no |
| knowledge | view | all | all | all | all | no | no | no |
| knowledge | create | all | all | no | no | no | no | no |
| knowledge | edit | all | all | no | no | no | no | no |
| knowledge | publish | all | all | no | no | no | no | no |
| knowledge | delete | all | all | no | no | no | no | no |
| knowledge | run | all | all | no | no | no | no | no |
| knowledge | decide | all | all | no | no | no | no | no |
| knowledge | manage | all | all | no | no | no | no | no |
| tools | view | all | all | all | all | no | no | no |
| tools | create | all | all | no | no | no | no | no |
| tools | edit | all | all | no | no | no | no | no |
| tools | publish | all | all | no | no | no | no | no |
| tools | delete | all | all | no | no | no | no | no |
| tools | run | all | all | no | no | no | no | no |
| tools | decide | all | all | all | no | no | no | no |
| tools | manage | all | all | no | no | no | no | no |
| secrets_egress | view | all | all | all | all | all | no | no |
| secrets_egress | create | all | all | no | no | all | no | no |
| secrets_egress | edit | all | all | no | no | all | no | no |
| secrets_egress | publish | all | no | no | no | no | no | no |
| secrets_egress | delete | all | all | no | no | all | no | no |
| secrets_egress | run | all | no | no | no | no | no | no |
| secrets_egress | decide (Security team) | all | no | all | no | all | no | no |
| secrets_egress | manage (Security team) | all | no | no | no | all | no | no |
| connections | view | all | all | all | all | no | no | no |
| connections | create | all | no | no | no | no | no | no |
| connections | edit | all | no | no | no | no | no | no |
| connections | publish | all | no | no | no | no | no | no |
| connections | delete | all | no | no | no | no | no | no |
| connections | run | all | no | no | no | no | no | no |
| connections | decide | all | no | no | no | no | no | no |
| connections | manage | all | no | no | no | no | no | no |
| files | view | all | all | all | all | no | no | no |
| files | create | all | all | all | all | no | no | no |
| files | edit | all | all | no | no | no | no | no |
| files | publish | all | all | no | no | no | no | no |
| files | delete | all | all | all | all | no | no | no |
| files | run | all | all | no | no | no | no | no |
| files | decide | all | all | no | no | no | no | no |
| files | manage | all | all | no | no | no | no | no |
| written | view | own | own | own | own | no | no | no |
| written | create | all | all | all | all | no | no | no |
| written | edit | own | own | own | own | no | no | no |
| written | delete | own | own | own | own | no | no | no |
| watches | view | all | all | no | no | no | no | no |
| watches | create | all | all | no | no | no | no | no |
| watches | edit | all | all | no | no | no | no | no |
| watches | publish | all | all | no | no | no | no | no |
| watches | delete | all | all | no | no | no | no | no |
| watches | run | all | all | no | no | no | no | no |
| watches | decide | all | all | no | no | no | no | no |
| watches | manage | all | all | no | no | no | no | no |
| documents | view | all | all | all | all | no | no | no |
| documents | create | all | all | no | no | no | no | no |
| documents | edit | all | all | all | all | no | no | no |
| documents | publish | all | all | no | no | no | no | no |
| documents | delete | all | all | no | no | no | no | no |
| documents | run | all | all | all | all | no | no | no |
| documents | decide | all | all | no | no | no | no | no |
| documents | manage | all | all | no | no | no | no | no |
| chat | view | all | all | own | own | no | own | no |
| chat | create | all | all | no | no | no | no | no |
| chat | edit | all | all | own | own | no | own | no |
| chat | publish | all | all | no | no | no | no | no |
| chat | delete | all | all | own | own | no | own | no |
| chat | run | all | all | all | all | no | all | no |
| chat | decide | all | all | all | no | no | no | no |
| chat | manage | all | all | no | no | no | no | no |
| memory | view | all | all | no | no | no | no | no |
| memory | create | all | all | no | no | no | no | no |
| memory | edit | own | own | own | own | no | own | no |
| memory | publish | all | all | no | no | no | no | no |
| memory | delete | all | all | no | no | no | no | no |
| memory | run | all | all | no | no | no | no | no |
| memory | decide | all | all | no | no | no | no | no |
| memory | manage | all | all | no | no | no | no | no |
| reviews | view | all | all | all | all | no | no | no |
| reviews | create | all | all | no | no | no | no | no |
| reviews | edit | all | all | no | no | no | no | no |
| reviews | publish | all | all | no | no | no | no | no |
| reviews | delete | all | all | no | no | no | no | no |
| reviews | run | all | all | no | no | no | no | no |
| reviews | decide | all | all | all | no | no | no | no |
| reviews | manage | all | all | no | no | no | no | no |
| approvals | view | all | all | all | all | no | no | no |
| approvals | create | all | no | no | no | no | no | no |
| approvals | edit | all | no | no | no | no | no | no |
| approvals | publish | all | no | no | no | no | no | no |
| approvals | delete | all | no | no | no | no | no | no |
| approvals | run | all | no | no | no | no | no | no |
| approvals | decide | all | no | no | no | no | no | no |
| approvals | manage | all | no | no | no | no | no | no |
| cases | view | all | all | all | all | no | no | no |
| cases | create | all | all | all | all | no | no | no |
| cases | edit | all | all | all | all | no | no | no |
| cases | publish | all | all | no | no | no | no | no |
| cases | delete | all | all | no | no | no | no | no |
| cases | run | all | all | no | no | no | no | no |
| cases | decide | all | all | no | no | no | no | no |
| cases | manage | all | all | all | own | no | no | no |
| deployments | view | all | all | all | all | no | no | no |
| deployments | create | all | all | no | no | no | no | no |
| deployments | edit | all | all | no | no | no | no | no |
| deployments | publish | all | all | no | no | no | no | no |
| deployments | delete | all | all | no | no | no | no | no |
| deployments | run | all | all | no | no | no | no | no |
| deployments | decide | all | all | no | no | no | no | no |
| deployments | manage | all | all | no | no | no | no | no |
| settings | view (Security team) | all | no | no | no | all | no | no |
| settings | create | all | no | no | no | no | no | no |
| settings | edit | all | no | no | no | no | no | no |
| settings | publish | all | no | no | no | no | no | no |
| settings | delete | all | no | no | no | no | no | no |
| settings | run | all | no | no | no | no | no | no |
| settings | decide | all | no | no | no | no | no | no |
| settings | manage (Security team) | all | no | no | no | all | no | no |
| access | view | all | all | all | all | no | no | no |
| access | create | all | no | no | no | no | no | no |
| access | edit | all | no | no | no | no | no | no |
| access | publish | all | no | no | no | no | no | no |
| access | delete | all | no | no | no | no | no | no |
| access | run | all | no | no | no | no | no | no |
| access | decide | all | no | no | no | no | no | no |
| access | manage | all | no | no | no | no | no | no |
| audit | view | all | all | no | no | no | no | no |
| audit | create | all | all | no | no | no | no | no |
| audit | edit | all | all | no | no | no | no | no |
| audit | publish | all | all | no | no | no | no | no |
| audit | delete | all | all | no | no | no | no | no |
| audit | run | all | all | no | no | no | no | no |
| audit | decide | all | all | no | no | no | no | no |
| audit | manage | all | all | no | no | no | no | no |
| activity | view | all | all | all | no | all | no | no |
| activity | create | all | all | no | no | no | no | no |
| activity | edit | all | all | no | no | no | no | no |
| activity | publish | all | all | no | no | no | no | no |
| activity | delete | all | all | no | no | no | no | no |
| activity | run | all | all | no | no | no | no | no |
| activity | decide | all | all | no | no | no | no | no |
| activity | manage | all | all | no | no | no | no | no |
| mcp | view | all | all | own | own | no | no | no |
| mcp | create | all | all | no | no | no | no | no |
| mcp | edit | all | all | no | no | no | no | no |
| mcp | publish | all | all | no | no | no | no | no |
| mcp | delete | all | all | no | no | no | no | no |
| mcp | run | all | all | no | no | no | no | no |
| mcp | decide | all | all | no | no | no | no | no |
| mcp | manage | all | all | no | no | no | no | no |
| webhooks | view | all | no | no | no | no | no | no |
| webhooks | create | all | no | no | no | no | no | no |
| webhooks | edit | all | no | no | no | no | no | no |
| webhooks | publish | all | no | no | no | no | no | no |
| webhooks | delete | all | no | no | no | no | no | no |
| webhooks | run | all | no | no | no | no | no | no |
| webhooks | decide | all | no | no | no | no | no | no |
| webhooks | manage | all | no | no | no | no | no | no |
| usage | view | all | no | no | no | no | no | no |
| usage | create | all | no | no | no | no | no | no |
| usage | edit | all | no | no | no | no | no | no |
| usage | publish | all | no | no | no | no | no | no |
| usage | delete | all | no | no | no | no | no | no |
| usage | run | all | no | no | no | no | no | no |
| usage | decide | all | no | no | no | no | no | no |
| usage | manage | all | no | no | no | no | no | no |
| workspace | manage | no | no | no | no | no | no | all |
| team | view | all | no | no | no | no | no | no |
| team | create | all | no | no | no | no | no | no |
| team | edit | all | no | no | no | no | no | no |
| team | publish | all | no | no | no | no | no | no |
| team | delete | all | no | no | no | no | no | no |
| team | run | all | no | no | no | no | no | no |
| team | decide | all | no | no | no | no | no | no |
| team | manage | all | no | no | no | no | no | no |
| risk | manage | all | no | no | no | no | no | no |

<!-- roles-matrix:end -->

Some cells are listed so the matrix is complete but no code checks them: `settings` create, edit, publish, delete,
run and decide; every `activity` action but view; `access` publish, run and decide; every `workspace`,
`install` and `team` action but manage. Ticking or clearing one has no effect. `memory.view` is unserved as well: no route returns another person's
memories (`GET /v1/me/memories` returns the caller's own), so the Admin and Builder cell grants nothing today.

Every role's cells, built-in or custom, are the `role_permissions` rows platform-service stores. The grid above is
the seed: platform-service writes it for a new workspace and **Reset to default** puts a built-in role back to it.
A workspace admin edits any role but Admin, Owner and Security admin on Access › Roles (`PUT /v1/roles/{id}/permissions`,
`POST /v1/roles/{id}/reset`, both audited as `role.edit` and `role.reset` and raising `perm_version`). Admin keeps
every cell (409 `admin_holds_every_cell`). Owner and Security admin come by rule, with the workspace's owner and the
Security team's admins, and hold privileged cells, so an edit to either is refused whatever it sends, an empty list
included (409 `role_set_by_rule`, `FIXED_ROLES` in `catalogue.py`); reset still puts them back to the seed. Only
Owner holds `workspace.manage` (row E42) and `install.manage`; the catalogue's Owner carries only `workspace.manage`, so
the matrix above has no `install` row, and platform-service writes `install.manage` into the Owner grid of the install's
own account alone (E59). A custom role refuses either (400
`not_for_custom_roles`) and an edited built-in role refuses either (400 `owner_only`). An empty list on any other built-in role is refused (400
`builtin_role_empty`): a built-in role with no rows reads as its seed, so clearing it would remove nothing; reset is
the way back to the seed. `can()` decides from the token's `grids` claim, and platform-service from
the rows it reads at the moment of the check. Every reader of a role's cells (the token's claim, the live check, the
group guard, the roles list's counts and its can-decide-reviews filter, and who holds a cell) goes through
`effective_grids` (`check.py`): the stored rows, or for a built-in role
with none, its seed. A token minted without the claim (a test token, the dev header caller) is answered from the
seed.

## Policies

The catalogue is `packages/ops_access/src/ops_access/policies.py`. Values are stored per tenant in platform-service
(`policies`, migration `0011_policies`), each change audited, and read with `policy(p, key)` from the token or, for a
`live` policy, from `GET /v1/policies/{key}` on each decision. `PUT /v1/policies/{key}` checks the policy's
`changed_by` cell. Every default is pinned in `access-exceptions-allowlist.txt`, so a new policy or a changed default
fails the commit until it is classified.

Every policy declares what its value decides (`Policy.decides`): whether a step waits for a review or an approval
(`waits`), how a person proves who they are (`sign_in`), whether a feature is on (`on_off`), or a number a step may not
pass (`limit`). A policy never decides who may act; that is a cell of the roles matrix. Four still do and are declared
`who` until the three-roles change moves each onto a cell: `requesterMayDecide` and the self-approval part of `approvalsFloor`
(moved onto `approvals.decide`; still declared, unread by `can()`, until tools-service stops reading them), `chatThreadsOwnerOnly` (onto `chat.view` on all records) and `securityTeamAddsSecrets`
(onto where the secrets cells are held). `scripts/check_access_exceptions.py` counts them in
`scripts/access-baselines/components.txt` and fails on a new one, on a policy with no declared kind, and on a
`policy(p, key)` call or `/v1/policies/<key>` fetch naming a key no policy declares.

| Key | Default | Open? | What on means | Changed by | Per team |
|---|---|---|---|---|---|
| `requesterMayDecide` | off (retired) | yes | Retired in 1.2.0: who approves their own request is the Approvals · decide cell, and `can()` no longer reads this value. A save is refused with 409 `policy_retired` naming the matrix row, so an older console is told where the setting went. The declaration stays, off, so an older service reads Admin only. Migration `20261220_1300_self_approve_reset` stored false at every tenant's `*` entry and for every team that had saved a value, dropped the floor's `requesterMayDecide` part, and wrote one `policy.reset` audit entry per team and per tenant default, so self-approval is Admin only from 1.2.0; the value is stored false, not deleted, so a rolled-back service reads Admin only too. A per-area part (`{reviews: true or false}`) is off for an area it does not name. Until agents-service and tools-service pass the record's own area, every caller asks about `reviews`, so a save takes only true, false or `{reviews: true or false}` (400 `policy_value` otherwise). Nothing reads it: tools-service asks platform-service's access check (`POST /v1/access/check`) instead | nobody (409 `policy_retired`) | yes, per area |
| `approvalsFloor` | `{}`: no floor | yes | The least every team's approval rules ask, which no team can loosen: `appChanges: person` or `reviewer` (every change to an app waits for at least that, at team and app level). A floor naming `requesterMayDecide` is refused with 400 `policy_value`: who approves their own request is the Approvals · decide cell. A team's looser value is refused with 409 `approval_floor` (row E55), and `effective_answer` applies the `appChanges` floor to a value saved before it (source `floor`; a floor tools-service cannot read counts as `reviewer`) | `settings.manage` (Security team) | no |
| `stepUp` | off | yes | Every approver steps up, besides operations that ask for it | `settings.manage` | no |
| `companySignInRequired` | off | yes | People on the workspace's verified company domains sign in only through its provider; the named break-glass Security admins (at most three) keep a password. Cannot turn on with nobody on the list (409 `break_glass_none`) | `settings.manage` | no |
| `mcpConnectionHours` | `8` hours, at most 720 (30 days) | yes | How long an assistant stays connected to a team's MCP address before the person signs in again; read when the person presses Allow, so a change reaches new connections | `settings.manage` | no |
| `chatThreadsOwnerOnly` | on | no (row E02) | A chat thread is read only by whoever started it, admins included | `settings.manage` | no |
| `publishReview` | `{}`: every area `major` | no (row E01) | Per team and area: `always`, `major` or `never` | `reviews.manage` | yes |
| `skillPublishStrict` | `{}`: off | yes | A skill written as text publishes a tool that changes something only behind a condition checked on a tool's result; off, such a line is a hint on its line and the skill publishes. Read live on each publish check; unreadable counts as on for a skill with such a line. Set on Governance › Policies | `reviews.manage` | yes |
| `evalsRequired` | `{}`: off | yes | An agent publishes only when its saved cases ran on that version; off, no cases or no run does not stop a publish. A failed blocking eval step stops it either way, and so does a run that no longer matches the version's content (the draft was saved since). Read live on each publish check, request and approval; unreadable holds the request for a reviewer and refuses the approval. Set on Governance › Policies | `reviews.manage` | yes |
| `ownerRequired` | `{}`: off | yes | An agent publishes only when it has an owner who is an active member of its team; off, an agent with no owner publishes. Read live on each publish check, request and approval; unreadable holds the request for a reviewer and refuses the approval. Set on Governance › Policies | `reviews.manage` | yes |
| `toolWritesNeedApproval` | Derived from `appChanges` for one release: on when the team asks a reviewer. A write to it lands in `appChanges` | yes | Read only; the decision comes from `appChanges` | `approvals.manage` in the team, because the write lands in `appChanges` | yes |
| `appWritesNeedApproval` | Derived from `appChangesByApp` for one release: the apps whose answer is a reviewer. A write lands in `appChangesByApp` | yes | Read only; the decision comes from `appChangesByApp` | `approvals.manage` in the team | yes |
| `appsChangeWithoutAsking` | Derived from `appChangesByApp` for one release: the apps whose answer is "none". A write lands in `appChangesByApp` | yes | Read only; the decision comes from `appChangesByApp` | `approvals.manage` in the acting team (`held_in="team"`), so the team's Admin sets their own team's part, under `approvalsFloor` | yes |
| `appChanges` | `{}`: no team asks, so agents change apps without asking | yes | The team's one switch, "Ask before an agent changes anything in an app": off, ask the person (a confirmation only the asker answers), or ask a reviewer (a role that can decide reviews); `testAccountsNeverAsk` (on); `testRunsAsk` (on) | `approvals.manage` in the acting team (`held_in="team"`), so the team's Admin sets their own team's part, under `approvalsFloor` | yes |
| `appChangesByApp` | `{}`: every app follows the team | yes | Per app: use the team setting, change without asking, ask the person, or ask a reviewer | `approvals.manage` in the acting team (`held_in="team"`), so the team's Admin sets their own team's part, under `approvalsFloor` | yes |
| `aiSteps` | `{}`: off | no (row E03) | The team's workflows may use Classify, Summarise, Extract from text and Draft steps | `workflows.manage` | yes |
| `taskAssist` | `{}`: off | no (row E03) | A typed task opens with AI help | `workflows.manage` | yes |
| `checkBeforeSend` | `{}`: off | no (row E03) | Every write is checked against the team's sending policy first | `workflows.manage` | yes |
| `aiStepsMaskPersonalData` | `{}`: on | no (row E34) | People see SSNs, card and account numbers, emails and phones masked in AI steps' output, run reads, batch results, document type examples and document reads (the Files panel's values, both readers' values, list cells, row quotes and corrections; a file's page text, blocks, table cells and captions, words, form field values and layout; a split's quotes, a type's sample values, a test run's compared values, a classification's reason; a read with no saved document type answers its envelope only, and a template suggestion's anchor words and compared values are hidden; a file's page Markdown is withheld; a page image is not masked; a value hidden from a person is not theirs to confirm or mark as checked), and any value under a field named as an SSN, account, card or tax id, numbers included (E34); services and API keys read real values; the console shows each as "Hidden" | `workflows.manage` | yes |
| `pageImages` | `{}`: off | no (row E03) | The team's document types may show the model the page image of a scan or a doubtful field; a type turns it on under `documents.manage` | `settings.manage` (Security team) | yes |
| `readingTier` | `{}`: none, so a read reads accurate where `pageImages` allows it, else fast | yes | How the team's documents are read when the read or its document type does not say: fast (text and OCR) or accurate (a vision model reads the pages, still only under `pageImages`) | `documents.manage` in the acting team (`held_in="team"`), the cell a document type's page images already need | yes |
| `extractRetries` | `{}`: none, so one more ask | yes | How many more times a document read asks the model again when its reply was cut off or empty: `0`, `1` or `2`; a declined or filtered reply goes to a person without another ask. documents-service makes the asks, the workflow engine none | `documents.manage` in the acting team (`held_in="team"`) | yes |
| `extractAfterRetry` | `{}`: none, so a person | yes | What a read with no answer after its asks becomes: `review` (done, outcome review, a person types the required fields) or `fail` (failed with the first ending's code) | `documents.manage` in the acting team (`held_in="team"`) | yes |
| `confirmNeedsRequired` | `{}`: none, so `unfinished` | yes | Whether Confirm of a read, and Approve of a review step, wait for every required field to have a value: `unfinished` (only a read no model reply answered) or `every` (any read) | `documents.manage` in the acting team (`held_in="team"`) | yes |
| `egressNewHosts` | `ask_security` | no (row E48) | What happens when an app or tool names an address the account has not listed: ask Security, builders allow it, any public address, or only listed ones | `settings.manage` | yes |
| `securityTeamAddsSecrets` | off | yes | Only the Security team adds secrets | `settings.manage` | no |
| `memoryRetentionDays` | none | yes | How long agents keep what they remember about each person in the workspace | `settings.manage` (Security team) | no |
| `reviewSlaHours` | 8 | n/a | When a waiting publish review shows as overdue | `reviews.manage` | no |
| `schedule_floor_minutes` | 5 | n/a | The shortest gap between two runs of any saved schedule, whatever its rule kind; a save under it is refused naming the field. Raising it leaves saved schedules running: a save applies at once, outside the workflow's versions, so only a save checks the floor, and each schedule under the new floor is refused at its next save. An install setting (`OPS_SCHEDULE_FLOOR_MINUTES`), changed by whoever runs the install, not by a role. Reading a schedule needs `workflows.view` in the team; saving or clearing one needs the right to pause the workflow and `deployments.create` in its team, and clearing needs nothing else | the operator | no |
| `extractionFloor` | 0.8 | n/a | The lowest confidence an extraction step accepts; a quality threshold, not an access rule | `settings.manage` | no |

Per-agent settings that decide what a person may do in a chat, saved with the agent's version and published through
its review:

| Setting | Default | What it decides | Changed by |
|---|---|---|---|
| `skillMenu` | `team` | Which skills a person may pick from the chat's / menu for one reply: `team` (any published team skill whose tools and knowledge bases the agent holds; the model may also load them on a match), `attached` (the agent's own skills), `off` (none; 422 `skill_menu_limit`). Picking needs `skills.view` in the conversation's team (403 `forbidden`) | `agents.edit`, on the agent's Skills tab |

## Approvals

Every approval behaviour is one of the settings below or the approve cell in the roles grid. The gateway's `needs`
expression (`services/tools-service/src/ops_tools/gateway_calls.py:448`) is the only place that decides whether a
write waits for a person; every setting in the table feeds it. Policies are changed in Governance › Policies or with
`PUT /v1/policies/{key}` (`services/platform-service/src/ops_platform/api/app.py:821`), and each change is audited.

| Setting | What it does | Default | Who changes it (cell) | Where | Code owner |
|---|---|---|---|---|---|
| The tool's own answer (`approvalMode`, `reviewerRole`) | Not set, don't ask, ask the person, or ask a reviewer (the role that reviews). Not set follows the app, then the team. A stored `requires_approval` is not read as an answer. A read never waits | Not set, so the app and team decide (the team default runs the write) | Whoever may edit the tool (`tools.edit`). A stricter answer (ask a reviewer; ask the person or follow the app where it ran without asking; a second approver) applies at once, even while a version waits for Security, and is written to the audit log. Loosening it is a major change, so a publish review applies (row E01) | Tools › the tool › operation › Access and approval; `PATCH /v1/tool-modules/{id}/operations/{op}` (`services/tools-service/src/ops_tools/modules/routes.py:196`) | `effective_answer`, `packages/ops_access/src/ops_access/policies.py`; the tool's part is read by `tool_mode`, `services/tools-service/src/ops_tools/modules/policy.py` |
| The team's answer for one tool (`appChangesByApp`, key `tool:<tool name>`) | Use the app's setting, don't ask, ask the person, or ask a reviewer. It replaces the tool's own answer above, so a plugin tool whose manifest asks first (its module row has no editor) can still be loosened | Not set, so the tool's own answer, then the app and team decide | A team admin (`approvals.manage` in the team), the same cell as the app and team answers | Tools › the tool › operation › "When an agent calls this tool"; `PUT /v1/policies/appChangesByApp` | `WriteApprovals.answer`, `services/tools-service/src/ops_tools/modules/policy.py`, then `effective_answer` |
| A test run's yes (`confirmed` on `POST /v1/tool-modules/{id}/test`) | The person who pressed Run answers a Real test run of a write on a live account, on the console's approval card. Honoured only on the console channel, only while the answer is "ask the person", and never for a reviewer's answer | Asked while "Test runs on live accounts ask first" is on | The person running it; the checkbox is the team admin's | Tools › the tool › Test panel | `GatewayCalls.call`, `services/tools-service/src/ops_tools/gateway_calls.py` |
| Ask before an agent changes anything in an app (`appChanges`, `appChangesByApp`) | Off: writes run. On: the person in the chat confirms (only the asker answers, row E50) or a reviewer chosen by role approves; a person approves their own request only while a role they hold in the team has Approvals · decide (next row; Admin by default), which Approvals points to on the Roles page. The most specific level wins: tool, then app, then team | Off, so writes run | A team admin (`approvals.manage` in the team) | Governance › Policies › Approvals | `packages/ops_access/src/ops_access/policies.py` (`effective_answer`, the one rule); `services/tools-service/src/ops_tools/gateway_calls.py` (`needs`) |
| Approve own requests (`approvals.decide`, was the two-person rule) | The person who asked for, saved or started a decision takes it only while a role they hold in the deciding team has the cell; otherwise 403 `own_request` | Admin only | A workspace admin, by ticking the cell on a role | Access › Roles | `can()`, `packages/ops_access/src/ops_access/check.py`; checked again when a write is sent, `_asker_refusal` in `services/tools-service/src/ops_tools/gateway_calls.py` through `OwnRequests.refusal` (`modules/policy.py`), which asks platform-service's access check for the asker's roles now |
| Tool writes need approval (`toolWritesNeedApproval`) | Derived from `appChanges`; read only. A write to it needs `approvals.manage` in the team (the code checks nothing else), and lands in `appChanges` | Off | `approvals.manage` | Governance › Policies › Approvals | `services/platform-service/src/ops_platform/store/policies.py` |
| Apps whose writes need approval (`appWritesNeedApproval`) | Derived from `appChangesByApp`; read only | No app listed | Via `appChangesByApp` | Governance › Policies › Approvals | `services/platform-service/src/ops_platform/store/policies.py` |
| Approval floor (`approvalsFloor`) | The least every team's rules ask: every change to an app waits for the person or a reviewer. A team's looser value is refused (409 `approval_floor`, row E55) | No floor | The Security team (`settings.manage`) | `PUT /v1/policies/approvalsFloor` (no console control yet) | `below_floor`, `packages/ops_access/src/ops_access/policies.py`; checked in `PolicyStore.set`, `services/platform-service/src/ops_platform/store/policies.py` |
| The team's approval rules cell (`approvals.manage`) | Who may change the team's approval rules above. `approvals.view` reads them | `manage`: Admin; `view`: Admin, Builder, Reviewer, Viewer. Tickable on any role, custom roles included | A workspace admin (`access.manage`) | Access › Roles | `packages/ops_access/src/ops_access/catalogue.py` |
| Approve own requests cell (`approvals.decide`) | Approve own requests: `can()` lets whoever asked take a decision only while a role they hold in the deciding team has it (an API key never). Migration `20261220_1200_self_approval_cell` cleared it from every role but Admin, with one `role.self_approval` audit entry per role, so no role holds it from a tick made while it meant nothing. A new role copied from any role leaves it out and names it in `leftOut`. Every role edit or reset that ticks or unticks it writes `role.self_approval` beside `role.edit` or `role.reset`, in the same transaction | Admin only | A workspace admin (`access.manage`), by ticking it on a role | Access › Roles | `packages/ops_access/src/ops_access/catalogue.py`; copies, `create` in `services/platform-service/src/ops_platform/roles.py` |
| Approve cell (`reviews.decide`) | Who may decide a review at all. Without it a person cannot approve, whatever the policies say. A holder is not asked for their own write when approval is on | Held by the built-in Admin and Reviewer roles | An admin (`access.manage`) | Access › Roles; `PUT /v1/roles/{id}/permissions` (`services/platform-service/src/ops_platform/api/app.py:848`) | `packages/ops_access/src/ops_access/catalogue.py:94`; `approves_own_writes`, `services/tools-service/src/ops_tools/modules/policy.py:81` |
| Finish a waiting workflow step | One function says who may finish a step a run waits at, by the step's type: a review step or a held call by a decision in Reviews; an Ask step by an answer in Reviews or through its link; a Wait for step through its link (row E65), by its event or by its time limit; a step waiting for a person's own account by that person signing in, or by the team login for whoever may use it; a Wait step by its time; the other waits by the service or runs they wait for. Reviews refuses a decision on any step it does not decide (409 `not_decided_in_reviews`, or `connect_wait` for an account) and says who finishes it | By step type | Nobody; not a setting | The task in Work › Human Tasks; `GET /v1/runs/{id}` for the link | `finished_by`, `packages/ops_engine/src/ops_engine/definition.py`; `_require_decidable`, `services/agents-service/src/ops_agents/api/engine_reviews.py`; `answers_by_link`, `services/agents-service/src/ops_agents/api/engine_resume.py` |
| Withdraw a waiting publish request | Only the person who asked may take back their own waiting agent, skill, guardrail, widget or workflow publish request; anyone else gets 403 `not_the_asker` (the asker rule, row E50), and a decided request 409 `already_decided`. The version reads as a draft again and a new request may name it in `follows`. Tool module and new-host reviews cannot be withdrawn (409 `not_withdrawable`) | Always the requester | Nobody; not a setting | The waiting notice on the agent, skill and workflow pages; `POST /v1/publish-requests/{id}/withdraw` | `services/agents-service/src/ops_agents/api/publish_reviews.py` (`withdraw`) |
| Test accounts never ask (`testAccountsNeverAsk`, inside `appChanges`) | A write on an app's test account does not wait or ask, because it changes no live data | On | A team admin (`settings.manage`) | Governance › Policies › Approvals; the app's Accounts tab chooses the account | `effective_answer` (source `test-account`); `on_test_account`, `services/tools-service/src/ops_tools/gateway_calls.py` |
| Test runs ask first (`testRunsAsk`, inside `appChanges`) | A test run in the tool page of a write on a live account pauses for the person's yes. Chats and workflows keep their own answer; a test account never asks | On | A team admin (`settings.manage`) | `PUT /v1/policies/appChanges` (Governance › Policies › Approvals has the control) | `effective_answer` (channel `test`, source `test-run`); the test console, `ModuleService.test` in `services/tools-service/src/ops_tools/modules/service.py` |

One owner decides whether a write waits: `effective_answer`, called through the gateway's `needs()` in `gateway_calls.py`, the tool list, the test console and the chat. The person who asked is checked again live when the write is sent (`asker_refusal`, `modules/policy.py`), and every route that records an approval (`record_approval`, `services/agents-service/src/ops_agents/api/routers/reviews.py`) runs the same decider check. Two rules are not settings: over MCP, a signed-in assistant's calls included, starting a workflow and making a draft run at once, and any other write is refused with nobody asked, whatever its owner may approve; and one person's yes is one approval, so a write that needs two approvers waits even when its caller may approve their own.

## Team and workspace scope

| Fact | Detail | Source |
|---|---|---|
| A team owns every asset | Agents, workflows, tools, knowledge bases and secrets belong to one team; teams are flat in v1 | — |
| The acting team | `X-Team-Id`, which must be one of the caller's teams; several teams and no header is 403 `team_required` | `resolve.py:43-50` |
| A record of another team | 404, the same as one that does not exist, with no team named; a record of another tenant is 404 | uc-526 |
| A record no team owns | None remain among a team's work: account records and the background processes, each named in `scripts/tests/test_team_boundary.py` | `scripts/tests/test_team_boundary.py` |
| A workspace admin | Admin in team `*`, acts in any team without joining it | — |
| Workspace settings | Policies are per tenant unless marked per team; a per-team value is changed in that team only | `policies.py` `per_team` |
| The Security team | The workspace's record (`tenants.security_team_id`, set on Settings > Workspace), carried in the token as `security_team`; `SECURITY_TEAM_ACTIONS` are held there whatever team the request acts in. A workspace that names none has no Security team: those actions are refused with 403 `no_security_team`. The install setting `security_team_id` only names a new workspace's team at bootstrap and in the dev seed | `catalogue.py:55`, `check.py:97`, migration `0029_tenant_security_team` |
| The default team for new people | A setting, read at first sign-in | — |
| Last admin | A team cannot lose its last admin | `services/platform-service/src/ops_platform/store/members.py:241` |
| Limits per caller | Each person (or API key) may make `OPS_TOOLS_RATE_PER_CALLER_PER_MIN` calls (default 30) to one tool operation in a minute, spent before the operation's own `rateLimitPerMin`, so one caller held at their limit spends none of the count the team shares; a call a service makes acting for nobody is held by the operation's limit alone. Wrong passwords at sign-in count per source address as well as per email and person: `OPS_SIGNIN_ADDRESS_MAX_FAILURES` (default 50) in the failure window lock that address for the lockout time whatever email it names, and a right password never clears the address's count; 0 turns the per-address count off, for an install whose proxy cannot pass the caller's address on. An IPv6 caller is counted by its /64. Counts whose window and lock have passed are removed as later ones are counted. The address is read through a trusted proxy only: from a peer inside `OPS_FORMS_TRUSTED_PROXIES` it is the right-most `X-Forwarded-For` entry outside them, from any other peer the peer itself. The list holds the install's own proxies only (the TLS terminator or ingress in front, and Fly's proxy on Fly), since a caller inside a trusted range can name the address it is counted as. A dev install that sets `OPS_ENVIRONMENT=dev` (not one that leaves it unset) does not count a local caller with no proxy in front, so local sign-ins and use-case runs never lock each other | `services/tools-service/src/ops_tools/gateway_calls.py` (`caller_window`); `services/platform-service/src/ops_platform/passwords.py` (`screen_email`); `packages/ops_service_kit/src/ops_service_kit/client_address.py` |

## Service principals and keys

| Caller | What it may do | Source |
|---|---|---|
| Person | The union of their roles' cells in the team | `check.py:106-200` |
| API key | Bound to one team; read-scoped keys only read; holds `workflows.run` (live runs, never test runs), `cases.manage` own and `tools.run` (the team's read tools over MCP); optionally pinned to one agent or workflow (`key_target`). A key reads as its maker and is never that person: it answers no question asked of them and tries no tool (`require_person`) | `KEY_GRANTS` `check.py:54` |
| Cells a key may never hold (`KEY_NEVER`) | Whatever its maker holds, a key never holds the privileged cells (every `access` action but `view`, `workspace.manage`, `install.manage`, the Security team's actions), `team.manage` or a team's secret writes (`secrets_egress` create, edit, delete). Data only: nothing reads it until keys carry cells. Decided 2026-12-19 | `packages/ops_access/src/ops_access/catalogue.py` (`KEY_NEVER`) |
| Service token | Ed25519 signed, subject `service:<name>`; exactly the `area:action` scopes it lists; a team record needs the team in the token; a person's token passed through is checked as that person | `check.py:212`; [identity and tenancy](identity-and-tenancy.md) |
| tools-service starting a run for a person | `POST /v1/runs` takes tools-service's token with `X-Acting-For` (an MCP link's workflow): the run records that person as its starter, `can` decides on the token's cells, which tools-service sends only when the person holds them (`workflows.run`), and its review steps wait for a person like every run's. A token acting for nobody holds no cell there. Default on; changed by nobody; owner approved 2026-11-13 | `services/agents-service/src/ops_agents/api/routers/engine.py` (`starter`); `packages/ops_service_kit/src/ops_service_kit/settings.py` (the tools scope list) |
| tools-service acting for a person on the members routes | `POST /v1/settings/members/invite`, `/reinvite` and `/role` take tools-service's token with `X-Acting-For` minted for platform (the assistant's `invite_people`): the person is the token's, in the service token's team, and `require_admin` decides from the roles the database holds now, never from either token. A missing or forged token, one minted for another service, or one for another team is refused (403 `acting_for_refused`). Only tools-service may have a token minted for platform. Default on; changed by nobody; owner approved 2026-11-22 | `services/platform-service/src/ops_platform/api/app.py` (`acting_as_person`); `services/platform-service/src/ops_platform/acting_for.py` (`AUDIENCES`) |
| documents-service acting for a person to make a download | A download is started by a signed-in person (`POST /v1/written/{id}/exports`; an API key, a workflow step, a schedule and a call for nobody are refused). Their id is stored on the job, and the job asks platform-service for a 60-second acting-for token for Files when it reads the document and again when it hands the file back; a token naming anyone else, a person who has left the team or a document that is gone ends the job with no file. documents-service holds `files:letters` at Files and at no other service (`service_scopes_at`), and Files checks the owner on every read. The made file is as private as the document and is removed after `written_export_keep_days` (30). Default on; changed by nobody | `services/documents-service/src/ops_documents/exports.py`; `services/files-service/src/ops_files/written_export_routes.py`; `services/platform-service/src/ops_platform/acting_for.py` (`AUDIENCES`) |
| agents-service saving typed values for a person | `POST /v1/documents/extractions/{id}/corrections` takes `enteredBy` only from a service token holding `documents:edit` (the Save typed values step after a Human Task over a read): the values are shown as corrected by the person who decided the task, whom the decide route checked in the run's team. A person's token naming `enteredBy` is refused (403 `entered_by_service_only`), and a person is always recorded as themselves. Default on; changed by nobody | `services/documents-service/src/ops_documents/app.py` (`correct_fields`); `packages/ops_service_kit/src/ops_service_kit/settings.py` (agents scopes) |
| The Workspace built-in app (`draft_agent`, `invite_people`) | Runs for an agent's call only as the person the call acts for, in their own team: the acting-for token carries the person's roles in that one team, and tools-service sends the owning service only the cells they hold (`agents.view` and `agents.create`, `access.create`); the owning service decides again. A call acting for nobody runs nothing (`acting_for_required`). A draft runs at once (its publish review is the approval); an invite asks the person on a card, and its answer names who was invited, not the link. Every team's Ops Assistant holds both. Default on; changed by nobody; owner approved 2026-11-22 | `services/tools-service/src/ops_tools/tools.py` (`_workspace`); `services/tools-service/src/ops_tools/modules/seed.py` (`WORKSPACE_TOOLS`) |
| MCP links | Read with `deployments.view`, made with `deployments.create`, paused with `deployments.edit`, in the team they belong to; their calls read with `mcp.view`: one's own calls by default, everyone's for builders and admins (`services/tools-service/src/ops_tools/modules/service.py` `link_calls_of`) | `services/tools-service/src/ops_tools/mcp_links.py` |
| tools-service deciding a request its asker made | Holds `access:view` (`packages/ops_service_kit/src/ops_service_kit/settings.py`): when a decision is made, and again when the write is sent, it asks `POST /v1/access/check` whether the asker may decide their own request now; with no platform-service configured, or a check that cannot be made, it refuses the asker. It builds the call with `own_request_answer` (`packages/ops_identity/src/ops_identity/client.py`). agents-service asks no access check for a run's starter | `OwnRequests`, `services/tools-service/src/ops_tools/modules/policy.py` |
| agents-service, before a running reply reads words its person added | Holds `access:view` for this one question to `POST /v1/access/check`: may the person the reply runs for take `chat.run` in the agent's team now, the cell and the team a message is checked with when it is sent. Yes lets the words in, no refuses them, and with no answer they wait. Only the client that asks it claims the scope. The right to add them is checked before that: the signed-in person who owns the chat and started the reply, whatever `chatThreadsOwnerOnly` lets others read. Not in use: no reply takes added words yet ([ADR-0019](decisions/messages-during-a-reply.md)) | `packages/ops_service_kit/src/ops_service_kit/settings.py` (agents scopes) |
| Provisioning service | Holds `<area>:provision`; the only caller that sets `templateId` or `protection` | `require_provisioner`, `check.py:281` |
| Widget session | 15 minutes, bound to its deployment, origin and person; chats as that person; approves for no team | — |
| Dev header caller | Dev only; passes every role rule, on its own records only where a record has an owner; still bound by separation of duties. Acts in the one team its request names inside agents-service; at the request level elsewhere | `check.py:158` (row E09) |

### Surfaces checked with another area's cell

Pages and routes with no area of their own. Each row names the cell the code checks, so a question about one is
answered here. Defaults follow the grid above for that cell.

| Surface | Cell the code checks | Who holds it by default | Source |
|---|---|---|---|
| Thread routes (`GET /v1/threads`, a thread's `state` and `runs`, a run's `events`, `GET /v1/events`) | A chat thread, or a call an agent made for a person: `chat.view` with that person as owner, so only they read it while `chatThreadsOwnerOnly` is on, admins included; any other thread: the team rule; a scoped API key: its own target only | Every role, its own chats | `services/agents-service/src/ops_agents/api/chat_threads.py` (`may_read_thread`) |
| The Risk area (`/risk`, `GET /v1/risk/portfolio`, `/v1/risk/projects/{id}/hub`, `/v1/risk/assessments/{id}/draft`, `GET`/`POST /v1/risk/corpus`, `GET /v1/risk/owner-options`, `GET /v1/risk/assessment-form`, `POST /v1/risk/projects`, `GET`/`PATCH /v1/risk/projects/{id}`, `POST /v1/risk/projects/{id}/answers`, `POST /v1/risk/answers`), flag `risk_area` | `risk.manage` (Manage in AI Risk, the area's one action, for reads and writes alike) in the acting team, read from the roles stored now, checked after the flag (off: 404 for everyone; on, no cell: 403 `admin_required`; another team: 403 `team_forbidden`; a person with no role in the team: 403 `admin_required`; an API key in either header: 401 `person_sign_in_required`, before any credential is read). Creating a project also makes its knowledge base as the person, so it needs `knowledge.create` too. The project's owner (`ownerUserId`, an active member of the team) gets no access from being named: the cells above still decide. An Ask is asked as the person, so it needs `knowledge.view` (403 otherwise); a corpus the person cannot read is left out of the answer and said so. Changing a project's owner needs `team.manage` as well (403 `admin_required`); its other fields need only `risk.manage`. Creating the corpus needs `team.manage` in the acting team as well, checked after the sample check, and `knowledge.create`. The console offers the row to the same people, and a role changed in the console takes effect there when the token is next refreshed, while the route follows it at once. Migration `20261222_0100_risk_register` gave `risk.manage` (scope all) to every role that held `access.manage` | Admin, and any role that held `access.manage` at the migration; tickable on custom roles | `services/platform-service/src/ops_platform/api/risk_routes.py` |
| The team's AI Risk business lines (team policy `riskBusinessLines`, a list of names of up to 80 characters; listed only while `risk_area` is on) | `team.manage` in the team. Default: none, so a project names no business line; once the list has any, a new project's line must be one of them | Admin | `packages/ops_access/src/ops_access/policies.py` |
| The team's AI Risk corpus (team policy `riskCorpusKbId`, the id of one knowledge base named "Policy library", shown as the Policy library; listed only while `risk_area` is on) | `team.manage` in the team, through `POST /v1/risk/corpus` only: the generic policy write refuses every value (400 `policy_value`), so the setting never points at a base someone chose. Default: none, so an Ask answers from the project's documents alone and says so | Admin | `services/platform-service/src/ops_platform/risk_corpus.py` |
| API key scopes (`GET /v1/settings/lookups`) | None: any member of the acting team reads the list | Every role | `services/platform-service/src/ops_platform/api/app.py` (`settings_lookups`) |
| Opening a thread and sending it input (`POST /v1/threads`, `POST /v1/threads/{id}/runs/stream` with `input`) | An `agent:` graph: `chat.run` in the agent's team, as chat is (a person of another team is refused with the team named), and a turn in someone else's agent thread keeps `workflows.run`; a workflow graph, or any thread a key opens: `workflows.run`. The agent that answers is checked in its own team on every message, whichever team the thread is in: `chat.run` or `workflows.run` for a person, `workflows.run` for a key. The person who sends the run is its asker; a run a key sends has none, so its changes wait for a reviewer | An agent: every role of its team; a workflow: Builder and Admin | `services/agents-service/src/ops_agents/api/routers/graphs.py` (`create_thread`, `stream_run`); `api/auth.py` (`require_agent_reach`); `api/agent_input.py` |
| The team default agent's look-ups in chat (cases, Human Tasks, workflows and runs, and the cards they draw) | The view cell of the page the record is on: `cases.view`, `reviews.view` or `workflows.view`, asked when a look-up is offered, when it is called and when its card is filled. A visitor of an embedded page gets no look-up, and reaches only the helper agents granted to the agent | Every role but Security admin and Chat user | `services/agents-service/src/ops_agents/api/ops_tools.py` (`PAGE_OF`); `api/agent_calls.py` (`offers_in`) |
| Starting or stopping a reply in an existing conversation (send, regenerate, retry, a message on the thread run route, stopping a running reply) | `chat.run` in the conversation's agent's team, checked in one place for every route (`require_reply_use`); a test conversation skips it, as at its start. A budget continue keeps its own rule (owner or `chat.manage`) and an approval is decided under the review policy, so neither needs `chat.run`; reading the conversation needs `chat.view` alone | Every role of the agent's team | `services/agents-service/src/ops_agents/api/routers/chat.py` (`require_reply_use`) |
| Background processes (`/govern/activity/background`, `GET /v1/background`) | `access.manage` in every team (`*`) | Workspace admins only | `services/agents-service/src/ops_agents/api/routers/background.py` |
| Tool calls that named no team (`GET /v1/executions` and `GET /v1/executions/{id}`: a call from a service token for the whole tenant, refused before any module answered, is logged with no team) | `activity.view` in every team (`*`), as platform-service reads the account's own audit entries (`audit.view` in `*`); a team's own reader, a service token and an API key read their team's calls only | Admin, Builder and Reviewer assigned in every team (`*`), a workspace admin among them; not a Security admin through the Security team alone | `services/tools-service/src/ops_tools/modules/service.py` (`reads_teamless_calls`) |
| Every team's background jobs (`GET /v1/jobs?team=all` in platform-service, which asks each service that owns jobs; each checks again). The acting team's jobs, one job, try again and stop need no cell in platform-service: the owning service decides by its own | `activity.view` in every team (`*`) | Admin, Builder and Reviewer assigned in every team (`*`), a workspace admin among them | `services/platform-service/src/ops_platform/jobs.py` (`Jobs.page`) |
| A tool's access class (`GET /v1/tools/{name}`, the review service's question) | `tools:view` on the service token, as `GET /v1/grantable-operations`; a tool of another team answers 404 | agents-service's tools client (`PUBLIC_SCOPES`) | `services/tools-service/src/ops_tools/app.py` (`tool_access`) |
| Who may and the workspace's names (`GET /v1/access/holders`, `GET /v1/policies` and `GET /v1/policies/{key}` for a person, another person's `GET /v1/people/{id}/role-grants` and `GET /v1/people/{id}/permissions`, `GET /v1/people-names` and `GET /v1/team-names` for a person) | `access.view` where the request acts; with no team named by a caller of several, in one of their teams. One's own grants and permissions need no cell; a service token reads policies and names with `settings:view`, and with it alone a team's active people and admins (`GET /v1/team-people`, which refuses a person) | Every membership role but Chat user (D23): Admin, Builder, Reviewer and Viewer, a Security admin through their Admin membership; a custom role given to a Chat user grants it only if it holds `access.view` | `services/platform-service/src/ops_platform/api/app.py` (`reads_access`, `others_access`) |
| Give a custom role from its page (`GET /v1/roles/{id}/holder-options`, the team's people and the workspace's groups as one list; `POST /v1/roles/{id}/holders`, to a person or a group) | `access.manage` in the team the request acts in, checked by `can()` on the caller's live roles (`require_admin`); audited as `role.grant` by the store | Admin of that team, a workspace admin; a custom role holding `access.manage` cannot be given to a group | `services/platform-service/src/ops_platform/api/app.py` (`role_holder_options`, `give_role_to_holder`), `services/platform-service/src/ops_platform/roles.py` (`give`) |
| Plugins per team (turning a plugin on, its team settings and updates, `PUT /v1/apps/{id}/team`) | `connections.manage` | Admin | `services/tools-service/src/ops_tools/plugins/routes.py`; refusals in E53 |
| Who signs in to an app: Everyone uses the team's login, or Each person signs in (`PATCH /v1/apps/{app}/accounts/{id}` `signIn`, the app page's Settings › Who signs in); default is the team's login, or the app's own default when it declares one. Chat users never choose; a team-login call records the login and the person who asked (`runAs.login`, `runAs.askedBy`) | `connections.manage` | Admin | `services/tools-service/src/ops_tools/connections/service.py` (`change`) |
| Let a run waiting for someone's sign-in go on with the team login (`POST /reviews/{id}/team-account`): refused today, since no app keeps the team login as a backup for each person | `connections.run` | Admin | `services/agents-service/src/ops_agents/api/engine_reviews.py` (`run_as_team_account`) |
| Connected apps › People: every person's own app sign-ins with counts by state and last used (`GET /v1/apps/people`, console `/data/connectors/people`, CLI `opsai apps people`) | `connections.manage`; a refusal names it, and the console offers the tab to nobody else | Admin; a custom role that ticks `connections.manage` | `services/tools-service/src/ops_tools/connections/service.py` (`people`); `apps/console/src/components/connections/people-page.tsx` |
| End another person's sign-in (`POST /v1/apps/{app}/accounts/{id}/people/{person}/sign-out`, the People sheet, CLI `opsai apps end-sign-in`) | `connections.manage`; marks the person's sign-in refused with `ended_by_admin`, writes one `sign_in_ended` audit row, and changes nothing the second time | Admin; a custom role that ticks `connections.manage` | `services/tools-service/src/ops_tools/connections/service.py` (`end_sign_in`) |
| A person's own app sign-ins (My connections, CLI `connectors connect` and `disconnect`) | `chat.run`, own accounts only | Admin, Builder, Reviewer, Viewer and Chat user, each their own | `services/tools-service/src/ops_tools/connections/service.py`; E52 |
| Workflow runs and their steps (`/build/runs`, `GET /v1/runs`, a run's page and its `events`; `GET /v1/workflows`, a workflow's page, versions, last validation, runs, forms and `live`; the node types and route fields the canvas reads) | `workflows.view` where the request acts (`Reader` in `routers/engine.py`, `routers/workflows.py`, `routers/forms.py`, `routers/channel_list.py`); a scoped API key is not asked and reads only its own workflow's runs | Read by every role but Security admin and Chat user | `services/agents-service/src/ops_agents/api/routers/engine.py`; every GET on those routers is walked by `services/agents-service/tests/engine/test_lifecycle_rights.py` |
| Batches (`/build/runs/batches`) | Read (a batch's page and its results file): `workflows.view`; started: `workflows.run`; retried: `workflows.edit` (a builder or admin; a reviewer decides runs but does not start them), and the reply counts the files a retry cannot run again; listed per workflow (`GET /v1/workflows/{id}/batches`): `workflows.view` | Read by every role but Security admin and Chat user | `services/agents-service/src/ops_agents/api/routers/batches.py` |
| Files and their bytes (`GET /v1/files`, the picker `/v1/files/options`, a read request, watched folders; and by id a file, its `content`, `POST /v1/files/{id}/download-url`) | Listing and searching: `files.view` in the team the person acts in (`READS` and `service_scope("view")` in `app.py`), and `files:view` on a service token. By id: membership of the file's team, and for a knowledge base's file (purpose `knowledge_*` or a `source` reference) `knowledge.view`, the check knowledge search makes (`can()` in `_owned` on `Who.person`). The list and picker follow `files.view` alone and show knowledge files' names to it: every built-in role holds both cells or neither, so only a custom grid that unticks `knowledge.view` lists a file it cannot open. A service that reads a file by id for a person (agents-service: a chat attachment, a batch's CSV, a test email's attachment; documents-service: every person route that reads a file; tools-service: an agent's `read_file` and `read_document`, by id or by name, for the person the call acts for, or the person who calls over MCP or runs the tool from the console; an API key that calls over MCP never opens one; a workflow run a schedule, an event or an API key started reads as its team) asks `readable_by` in `ops_files_client`, which needs `knowledge.view` for a knowledge file. Not yet through it: a run started with a file input, and file names on run and case pages. Upload dedupe never joins a knowledge file and another file | A chat user lists no files but downloads the attachment they sent; given a knowledge file's id from a citation they are refused (403 `role_required`) on Files and when they attach it in chat, as knowledge search refuses them. A teammate's chat attachment stays readable by id to any member until the access rebuild | `services/files-service/src/ops_files/app.py` (`who`), `tenant_files.py` (`_owned`, `complete`); `packages/ops_files_client/src/ops_files_client/__init__.py` (`readable_by`); `services/documents-service/src/ops_documents/files.py` (`Files.readable`); `services/files-service/tests/test_api.py`, `services/agents-service/tests/api/test_chat_attachment_rights.py`, `test_file_start_rights.py`, `services/documents-service/tests/test_knowledge_file_rights.py` |
| Written documents, decks and sheets (purpose `written_document`, `/v1/files/written`) | Private to the person who made it, by the `written` cells: `view`, `edit` and `delete` are capped to one's own in `scope()`, so no custom role widens them, and another person, an admin included, gets the 404 of an id that does not exist. No general file route (get, content, versions, download, list, options, delete, bulk delete, references) answers or lists one, for its maker or anyone; a legal hold and retention still reach it by id. A deletion event and a "used by" list name it "A document". An API key is refused. A service token is taken only with the scope `files:letters` and `X-Acting-For` minted for files (tools-service, and documents-service for a download); the person named must be in the token's own tenant and team and is the author; with nobody named it is refused (403 `acting_for_refused`). A source's file and a picture are checked with the writer's own rights when put in and raise the item's sensitivity; the picture's bytes are asked for on the file routes each time. A picture uploaded from a document (purpose `written_picture`, PNG or JPEG) is its uploader's alone: the general file routes serve, list and offer it to them only, a service with no person gets 404 (the virus scan, retention and holds apart), and it is never joined with another file holding the same bytes. | A role with no `written` cell is refused (403 `role_required`); another person's or team's is 404 | `services/files-service/src/ops_files/written.py`, `written_routes.py`, `tenant_files.py` (`_owned`); `packages/ops_access/src/ops_access/catalogue.py`, `check.py`; `services/files-service/tests/test_written_access.py`, `test_written.py` |
| Written templates (`/v1/files/written/templates`), what a person starts a document from | Each belongs to one team. Listing, opening, reading the source and composing ask for `written.create` in the team the request acts in; composing answers the body of a new document and saves nothing. The person sends that body to `POST /v1/files/written` themselves, where `written.create` is asked again, each picture is checked with the person's own rights and they are recorded as the maker. Adding, replacing, deleting and importing templates ask for `documents.publish` as well, and so does saving a document as a template (`POST /v1/files/written/{id}/save-as-template`), which reaches the caller's own documents only: another person's is 404. A template holds no file id and no fact's value, and no route says who added it or from which document. `typeId` on a document says what it was made from, as its maker sent it, and decides no access | Reading: Admin, Builder, Reviewer and Viewer. Writing: Admin and Builder. A Chat user, a Security admin through that role alone and an Owner through that role alone are refused, and so is an API key (403 `role_required`). A service token is taken only with `files:letters` and the person it acts for, to list, compose and save a document as a template, where that person's own cells decide (a service's save that would write over a template or keep a typed value, `replaces` or `confirm`, is 403 `scope_required`); on every other template route it is refused (403 `scope_required`). Another team's template is 404 | `services/files-service/src/ops_files/written_templates.py`; `services/files-service/tests/test_written_templates.py` |
| Watched folders (Files › Watched folders, `/v1/watches`) | Add, change, Check now and delete: `watches.manage`; read (the list, a watch, its events and the picker): `files.view`, and `files:view` on a service token. Check now is also open to agents-service holding the service scope `files:check` (a Files changed trigger's schedule); the scope has no cell and is read from the token. Stop watching is refused while a workflow names the watch | Changed by Admin and Builder; read by every member who reads Files. `files.manage` (legal holds, storage) is not widened for it, since a watch copies a folder into Files for every member while the source's own access list is not applied | `services/files-service/src/ops_files/watch_routes.py`; `packages/ops_access/src/ops_access/catalogue.py` |
| Evals (`/govern/evals`, `POST /v1/agents/{id}/eval-runs`) | Read the suites, runs and gates: `evals.view` (`Reader` in `assurance.py`); run, save and delete cases: `evals.run`; the console's menu entry asks `evals.view` | Run by Admin and Builder; the page is offered to Admin, Builder, Reviewer and Viewer | `services/agents-service/src/ops_agents/api/routers/agents.py`, `assurance.py`; `apps/console/src/lib/nav.ts` |
| Models (`/govern/models`, Settings › Workspace › Models › Connections) | Alias list for agents: `agents.view`; providers, provider keys and reading aliases and their versions: `settings.manage` in the Security team; creating an alias, adding a version and choosing the chat model (`PUT /v1/models/chat-model`): the same `settings.manage` (403 `admin_only`); model keys and the call log: the install's service token only (E24); the shared default (the install's own model, under the reserved shared scope): read by every workspace's `settings.manage` holders as its type, model and aliases, changed with `install.manage` (E59) | Alias list: every role but Security admin and Chat user; providers and alias reads: Security admin and Admin of the Security team; alias writes: the same | `services/agents-service/src/ops_agents/api/routers/model_alias_catalog.py`; `services/models-service/src/ops_models/app.py` |
| The team's default agent (Settings › Team › General, Agents › Make default, `GET`/`PUT /v1/chat/default-agent`) | Read: no cell, every member of the team, with `canChange` saying whether they may change it; changed with `team.manage` in the team. `chat.manage` (raising a spent chat's budget, E14) does not change it, so a builder, who holds `chat.manage` under D59, does not | Read by every role of the team; changed by the team's Admin, or a custom role an admin ticks `team.manage` on | `require_default_agent_changer`, `services/agents-service/src/ops_agents/api/routers/chat.py`; the console offers the control only on `canChange` (`useCanSetDefaultAgent`, `apps/console/src/hooks/chat-queries.ts`) |
| Agent instructions (Settings › Workspace › Agent instructions, `GET`/`PUT`/`DELETE /v1/agent-instruction-sections`) | Read: `agents.view`; replace and reset: `settings.manage` held in the acting team (`can(in_team=True)`), not the Security team (E58) | Read by every role but Security admin and Chat user; changed by the team's Admin | `services/agents-service/src/ops_agents/api/routers/instruction_sections.py`; the console reads the cell from the acting team's `heldInTeam` in `GET /v1/me` (`permissions_view`, `services/platform-service/src/ops_platform/roles.py`) |
| Templates (`GET /v1/templates`, install, MCP `list_templates` and `install_template`, CLI `templates`) | List: `agents.view`; install: `<area>.create` for the template's kind | List: every role but Security admin and Chat user; install: Admin and Builder | `services/agents-service/src/ops_agents/api/routers/templates.py` |
| Task and case types (`GET /v1/task-types`, case types) | Read: `workflows.view` where the request acts, then every type in the workspace, a team's own included; created with `workflows.create`, changed with `workflows.edit` and `workflows.publish` | Read by every role but Security admin and Chat user; changed by Admin and Builder | `services/agents-service/src/ops_agents/api/routers/task_types.py`, `case_types.py`; a team's own types reading tenant-wide is to fix |
| Hosted forms (`/forms/{slug}`) | Built with `workflows.edit`; a public form is submitted by anyone; a members-only form by the sharing team's members (E47) | Built by Admin and Builder | `services/agents-service/src/ops_agents/api/routers/forms.py` |
| Usage (`/settings/workspace/usage`) | Runs in progress: `workflows.view`; cost and chargeback: `usage.view`, unserved until the page reads a service | Runs: every role but Security admin and Chat user; cost: Admin | `services/agents-service/src/ops_agents/api/routers/team_usage.py` |
| Webhooks (`/settings/team/webhooks`) | Unserved: no service has a webhooks route; the page is console mock data | The `webhooks` rows above describe no feature yet | `apps/console/src/lib/api/mock/` |
| Template submission reviews | Unserved: the kind exists only in the console mock. When built, decided with `reviews.decide` in the platform team, never by the submitter (`requested_by`, E51) | None yet | `apps/console/src/components/reviews/review-detail.tsx` |
| MCP masking on a link | No cell is checked when masking is turned off; to fix | Whoever may edit the link (`deployments.edit`) changes it today | `services/tools-service/src/ops_tools/mcp_links.py` |
| A deployment no person owns | No owner rule: changed by whoever holds the `deployments` cell | Admin and Builder | `services/agents-service/src/ops_agents/api/routers/widget.py` |

API keys are created only by an admin of the team they are bound to (`access.create`), stored as a SHA-256 hash, and
shown once.

## Exceptions register

Every place a default is not open, or a refusal does not come from the grid or a policy. `Status` says whether the
exception stays (decided), is to go (to fix), or has no decision yet (no decision). Rows the script checks carry the same id in `access-exceptions-allowlist.txt`,
where each line also says what its migration lane does with it (keep, convert or delete). A line on a row with no
decision fails the script, so a row is decided here before code rests on it.

| Row | Exception | Code path | Decision | Date | Status |
|---|---|---|---|---|---|
| E01 | Publish reviews default to `major`: a first publish or a major change waits for a second person. A tool made to ask more applies at once and is audited instead | `policies.py:69`; `publish_mode` | Major changes only is the default; never still reviews a security change | 2026-10-17 | decided |
| E02 | Chat threads are private by default; admins do not read the team's threads | `policies.py:80`; `check.py:112` | People's chats stay private; off lets admins read them | 2026-10-17 | decided |
| E03 | AI features are off per team: `aiSteps`, `taskAssist`, `checkBeforeSend`, `pageImages` | `policies.py:116-146` | Off by default, turned on through `can()` (`workflows.manage`; `settings.manage` in the Security team for `pageImages`) | 2026-10-18 | decided |
| E04 | Resolved 2026-11-05: built-in roles are edited like custom ones, every service decides from the stored rows the token carries, and Admin keeps every cell | `check.py` (`Access.scope`), `services/platform-service/src/ops_platform/roles.py` | Admins edit built-in roles' cells as a checkbox matrix | 2026-10-18 | resolved |
| E05 | A `system` record needs `<area>.manage` to edit or delete: roles holding manage, Builder and Admin by default (D59), and any role an admin ticks it on; tools-service's bulk delete asks the same `can()` per module | `check.py` (`_may_change_system`); `services/tools-service/src/ops_tools/modules/service.py` (`bulk_remove`) | Roles with `manage` change system records; the next provisioning run restores template fields. Was admins only until D59 | 2026-10-17 | decided; widened to roles with manage 2026-11-05 |
| E06 | `apply_access` runs only from the `tool_access_request` system workflow; system-only platform tools are kept out of modules | `services/tools-service/src/ops_tools/app.py:145,457-467`; `modules/review_events.py:17`; `registry.py:28,172` | Each such lock becomes a grid cell or a policy | 2026-10-18 | to fix |
| E07 | tools-service accepts a review decision only from `service:agents`, compared as a string | `modules/routes.py:227-228` | Becomes a scope check; the route goes when reviews run as workflows | 2026-10-18 | to fix |
| E08 | agents-service opens a tool module review (or a held host) for a person only beside a service token in `X-Service-Authorization`; with none, or one for another tenant, it refuses `service_required` before `can()` | `services/agents-service/src/ops_agents/api/tool_module_reviews.py` (`tools_service`) | The import route is deleted. Both paths decide with `can(svc, "tools", "publish")`: tools-service's seed with its own token, the person path with the token beside their credentials; the scope cap gives `tools:publish` to tools-service only. The missing or other-tenant token refusal remains | 2026-10-18 | to fix |
| E09 | The dev header caller passes every role rule and skips the Security-team check | `check.py:158`; `_principal` and `_dev` in `services/agents-service/src/ops_agents/api/auth.py`; `packages/ops_store/src/ops_store/isolation.py:111` (its tenant-wide scope, reason `dev`); `services/tools-service/src/ops_tools/callers.py:34` | Accepted for dev only; `ops_identity` refuses dev headers elsewhere | 2026-10-16 | decided (dev only), under review |
| E10 | Separation of duties outside the grid: a step's `notDecidedBy`, and two money approvers who must differ | `services/agents-service/src/ops_agents/api/engine_reviews.py:503,696`; `routers/reviews.py:95` | Security sits in the step that acts; money needs two distinct approvers | 2026-10-18 | decided |
| E11 | tools-service decides whether a request's asker may decide it themselves at the moment of the decision, outside the person's own token | `OwnRequests`, `services/tools-service/src/ops_tools/modules/policy.py`; read in `modules/service.py` `apply_access_decision` and `gateway_calls.py`; answered by `POST /v1/access/check` for a service token with `access:view` (`services/platform-service/src/ops_platform/api/app.py`) | The asker is asked of platform-service's `can()` with Approvals decide in the deciding team, read now; only its `own_request` refusal counts, and a failed check refuses | 2026-10-17 | resolved; live cell check 2026-11-24 |
| E12 | Step-up is required for an operation that asks for it, whatever the workspace's `stepUp` says. Two approvers alone ask for none | `registry.py`, `approval_policy` | A person signed in through their company's provider approves without signing in again; an operation or a workspace can still ask for it | 2026-12-28 | decided |
| E13 | A refusal raised from a `can()` answer computed earlier (review teams, legal hold, and the `edits`, `manages` and `deletes` flags documents-service and files-service compute once per request and raise as typed errors) | `require_reviews_decide` in `services/agents-service/src/ops_agents/api/auth.py`; `services/files-service/src/ops_files/app.py:328`; `services/documents-service/src/ops_documents/app.py:127,278`, `document_types.py:162,233`; `services/files-service/src/ops_files/tenant_files.py:229,262,686` | Consistent with the grid (`reviews.decide`, `files.manage`); the legal hold answers `forbidden` where `role_required` is the code | 2026-10-17 | decided |
| E14 | Budget continue and stop: the thread's owner or `chat.manage`; raise: `chat.manage` | `services/agents-service/src/ops_agents/api/chat_budget.py:109,200,207,219` | Owner continues, `chat.manage` (Builder and Admin by default) raises; both through `can()`, with codes `not_owner` and `admin_only` | 2026-10-17 | decided |
| E15 | Team isolation and key refusals raised without a baseline code | `services/tools-service/src/ops_tools/modules/directory.py:103`; `send_policy_routes.py:54` | Team isolation (baseline); an API key holds no sending-policy cell. The codes should be `team_forbidden` and `role_required` | 2026-10-17 | decided; codes to fix |
| E16 | Gateway refusals from a record's settings: approval token (OPA), amount limit, egress allow list, model alias sensitivity and image clearance, and a module's hidden operation, unpublished module or tool list that drifted from its review (403 `operation_hidden`, `module_not_published`, `module_drifted`) | `services/tools-service/src/ops_tools/app.py:456`; `limits.py:38`; `mailboxes.py:269,300`; `gateway_calls.py` (`refusal`); `services/models-service/src/ops_models/app.py:650` | Each comes from data an admin or builder edits through `can()`: the operation, the egress list, the alias version | 2026-10-11 to 2026-10-17 | decided |
| E17 | A team's admin count and the people re-mirrored as Security admin when the Security team moves are the team's members whose membership gives the built-in Admin role; Admin given by a grant is neither | `membership_admins`, `services/platform-service/src/ops_platform/store/roles.py`; read by `store/teams.py` (`_listing`) and `store/workspace.py` (`set`) | Membership roles map to built-in assignments in the same transaction, so the queries read `role_assignments` and compare no role name | 2026-10-17 | decided; on role assignments 2026-11-16 |
| E18 | An invite from an email domain outside the workspace's allowed domains is refused | `services/platform-service/src/ops_platform/teams.py:133` | `allowedDomains` is a sign-in policy setting; empty means any | 2026-10-16 | decided |
| E19 | The console decides by role name on the mock only (`useCanCheck` without `GET /v1/me/permissions`); nav pages name the grid cell they need (`lib/nav.ts` `needs`) | `apps/console/src/hooks/me-queries.ts:47` | The behaviour is decided; the mechanism goes to `GET /v1/me/permissions` | 2026-10-18 | **resolved** |
| E20 | The Access table styles the admin badge by role name | `apps/console/src/components/access/members-panel.tsx:53` | Presentation only; decides nothing | | consistent |
| E21 | `GET /v1/api-key-summaries` refused every person, workspace admins included | `services/platform-service/src/ops_platform/api/app.py` | Resolved 2026-10-19: a person with `can('access', 'manage')` in every team reads it; a service still needs `settings:view` (test_workspace_admin) | | **resolved** |
| E22 | The console maps team roles to a session role `admin`, `member` or `viewer` | `apps/console/src/lib/auth/providers/platform.ts:70` | The three-valued session role is retired; each console screen asks `useCan` for the cell it needs. The console's code changes in its own step of the migration, and the two lines go with it | 2026-11-15 | **resolved** |
| E23 | A tool write runs without approval unless the team turns approval on: every write (`toolWritesNeedApproval`), the apps it lists (`appWritesNeedApproval`) or one tool (its operation's switch); when on, a person holding reviews.decide in the team is not asked | `services/tools-service/src/ops_tools/gateway_calls.py` (`self_approved`); `modules/policy.py` `approves_own_writes` | Approvals are off by default and role-based when on; E49 replaces this row | 2026-11-01 | superseded |
| E24 | Models-service model keys and the call log take a service token only; no person reaches them. Providers, provider keys and alias reads take a person with `settings.manage` in the Security team; alias writes take the same `settings.manage` through `can()` | `services/models-service/src/ops_models/app.py` | A prototype shortcut until the Govern models page | 2026-10-16 | to fix |
| E25 | Writes before a first publish: a draft test uses the draft, a live run needs the live version | `require_builder` and `require_runs_start` in `services/agents-service/src/ops_agents/api/auth.py` | A test run is a draft activity (`workflows.edit`); a live run is `workflows.run` | 2026-10-17 | decided |
| E26 | A team admin outside the Security team does not change egress, another team's secrets, storage settings or security reviews | `SECURITY_TEAM_ACTIONS` `catalogue.py:55` | These decide what every team may reach, so they are held in the Security team | 2026-10-17 | decided |
| E27 | An admin edits only their own memory (`memory.edit` own) | `catalogue.py:135` | What agents remember about a person is that person's to correct or forget | 2026-10-17 | decided |
| E28 | API keys hold three fixed cells in code rather than a role | `KEY_GRANTS` `check.py:56` | A key is a bank system acting for one team: live runs, cancelling its own, and running the team's tools over MCP (reads only; a write waits for a person, `gateway_calls.py`) | 2026-10-19 | decided |
| E29 | `requesterMayDecide` is per team and per area, changed with `approvals.manage` in the team under the Security team's floor | `packages/ops_access/src/ops_access/policies.py` (`requesterMayDecide`, `requester_may_decide`) | Approval rules are set per team, and per area for whoever asked deciding | 2026-11-20 | resolved |
| E30 | A first SSO sign-in or an IdP group can give `chat_user`, `viewer`, `builder` or `approver`, never `admin`; and a first SSO sign-in never links by email to a person already in the workspace: they link a provider account from their own signed-in session after a step-up, the provider asking for credentials again and answering with their own email on a verified domain (OIDC `email_verified` true) (`/v1/auth/sso/link/*`), or from a link invite mailed only to their own address (`/v1/settings/members/reinvite`, never returned, single use, expiring, changing no role; holding it proves the mailbox, so no `email_verified` is needed); a team invite to an existing account never links it; a person on the break-glass list or holding `access.manage` in any team, by any role (built-in or custom), links from their own session only, decided by `can()` on the caller `RoleStore.live` builds from the database; one provider account per person per provider, and every link and unlink is audited (`signin.link`, `signin.unlink`), and an admin or the person removes a link (`/v1/settings/members/unlink`, `DELETE /v1/auth/sso/links/{provider}`) | `JIT_ROLES`, `services/platform-service/src/ops_platform/signin_settings.py:30`; `_person`, `link`, `unlink`, `services/platform-service/src/ops_platform/store/signin.py`; `holds_admin`, `services/platform-service/src/ops_platform/store/roles.py` | Admin stays a person-to-person grant, so editing a group at the provider cannot make anyone an admin, and whoever controls the provider cannot sign in as an admin by naming their email; admins link from their own signed-in session. The link check reads the `access.manage` cell, not the Admin role name. The same holds for every existing person, not only admins, since a provider that names a member's email would otherwise open that member's account; an invite also links, and a person holds one account per provider. A link invite to an existing account is mailed to that address only, never returned, single use and expiring, links only and never grants a role; it needs no email_verified, so it works on Entra | 2026-11-10 | decided |
| E31 | An invite or a role change gives the `chat_user` membership like any other membership role | `INVITE_ROLES`, `packages/ops_access/src/ops_access/catalogue.py`; the `ROLE` pattern in `services/platform-service/src/ops_platform/api/schemas.py`, built from `INVITE_ROLES`; invite roles in `apps/console/src/components/access/roles.ts` | Chat user is given like any other role, through an invite or a role change; the catalogue and the console's invite roles list it. The catalogue and the routes accept it; the console's list follows in the console's step of the migration | 2026-11-15 | decided; routes accept it, console list to build |
| E32 | Test threads need `agents.test`, which the code maps to `agents.edit`; no separate cell | `require_builder` in `services/agents-service/src/ops_agents/api/auth.py` (its default for an action its table does not hold); `_test_agent` in `services/agents-service/src/ops_agents/api/routers/chat.py` | Test threads are gated by `agents.test`, badged everywhere and kept out of counts and memory | 2026-10-18 | decided; separate cell not built |
| E33 | Anyone holding `connections.manage` may create shared connections | `connections` in `AREAS` (`packages/ops_access/src/ops_access/catalogue.py`); `connection_rights`, `services/tools-service/src/ops_tools/connections/service.py`; grid migration `0025_connections_cells` | Admins hold it by default; every member reads (`connections.view`) | 2026-10-19 | built (1f1866c7) |
| E34 | `redactPii` masks what people see and defaults on; the model sees real values. AI steps follow the same decision through `aiStepsMaskPersonalData`, on unless a team sets false. One rule masks everywhere (`ops_pii.mask` for text, `ops_pii.masked` for a JSON value): the patterns (SSN, card, account and phone numbers, emails), and every value under a field named as an SSN, account, card or tax id, whatever its type, a number included. A field is named so when its name holds `ssn`, or `account`, `acct`, `iban`, `card`, `tax` or `taxpayer` followed only by identifier words (id, number, last 4, ref, code, key, token: `ssnLast4`, `accountId`, `accountIds`, `account_number`, `accountRef`, `card_token`, `cardLast4`, `taxId`), or `account`, `acct`, `iban` or `card` alone (`account`, `bankAccount`, `debitCard`), in any case and with no word break (`accountid`); a name that only mentions one (`accountName`, `accountCount`, `cards`, `card_limit`, `tax`) is left, and so is a bare `account` whose value is `team` or `own` (tools-service's word for which account a connection signs in with); `accountId: team` is still masked. The name is a JSON key (an object under it has its identifiers masked: `account.id`, `ssn.last4`), the label, name, key or field of a `{label, value}` row, or a key written in text: JSON, a repr, `key=value`, an arrow, a table cell, a tab, XML, or a call worded `account_id CHQ-2219`; a value with no digit is masked only after a separator, so prose about a field stays readable. One walk masks JSON by key (`ops_pii.masked`); a task view, a run's story and logs call it. A tools-service `accountId` (an app connection's id) is masked like any other account id where people read it. A record's own number is not personal data and stays readable in every shape a record is written (a key, a `{label, value}` row, an object under `Account`, XML, a labelled text, one helper `_shown_as_is`): a Salesforce Account id (the `001` key prefix, 15 or 18 characters) under `AccountId` or `Account.Id`, and a case number, ticket id or order number under its own name; `memberId`, `customerId`, `callerId`, `ContactId`, a bare `Id` and the Account id's shape under `accountNumber` or `bankAccount` stay masked, a number under such an id name too. The built-in masking list ships as a stopgap (decided 2026-12-14). The console words a mask token as "Hidden" wherever it shows a value, never writes that word back into a form's values, and keeps the service's tokens as the only masked form. The console keeps its own copy of the token words instead of a list both read, and a console test reads the placeholders from `ops_pii` and fails on a token with no word. Chat tool results, run reads and run events, a batch's page and `results.csv`, document type examples and logs all use it. A Human Task shows its real values to whoever holds `reviews.decide` in its deciding team (Approver, Builder and Admin by default), decided by `can()`, to whoever may decide it now (`canDecide`: the asker of an ask-first step, its only decider), and to an API key or a service. A key reads every task of its team with real values: `/reviews` applies no key scope, so a key pinned to one agent or workflow is not limited to the tasks its own calls started (a gap, not built). Any other person who may open it (a Viewer) sees its personal data masked by the same rule, its ids, state and team kept. One check decides it (`sees_real_values`, and `sees_real_values_in` by team where no task view is built) wherever a task is read: `GET /reviews`, `/reviews/{id}`, `/reviews/by-run-key/...`, a decision's answer (a replay of one reaches only a decider: it runs the decision's own decider check first), `POST /reviews/{id}/team-account`, Overview's urgent and assigned tasks, the case page's waiting tasks, next action and drafted actions, the chat tools that list and read a task, `GET /v1/tasks/{id}` (its decision reason and values), `GET /v1/threads/{id}/state` (its values and pending step) a waiting step's payload in a thread run's events, a replay of a thread run (`POST /v1/threads/{id}/runs/stream` with a run id sent again) and the team's event stream (`event_as_seen_in`), and a chat's approval cards (`card_as_seen_by`: the conversation read, the live stream and its final message, the card's action answer and the budget answer, the embedded widget's routes through them), so a conversation's owner or a reader of every chat who may not decide the write reads its values masked. Activity words a workflow's tool call from its input masked as the run's page is (`aiStepsMaskPersonalData`), and a decision's or reminder's title as its task. A task's view follows the decide cell, not `aiStepsMaskPersonalData`: who may decide it is a matrix cell, so a team that turns the setting off still masks a task for a Viewer; a run's reads and events, a batch's page and `results.csv` follow the setting, for deciders and Viewers alike. A document read's field (`{value, extractedValue, confidence, citation}`) under a field named as personal data has its value masked, and its page quote where the value recurs. For a person in a team with `aiStepsMaskPersonalData` on, documents-service masks every document read it answers (the Files panel list, one read, a new read, corrections and rows: values, both readers' values, the judge's pick, list cells, row quotes and a correction's original and corrected, by the leaf field name), keeps the envelope (ids, status, revision, who corrected and when), refuses a correction, a new row or a sample's expected value holding a mask placeholder with 400 (from any person when the value is a placeholder alone), and withholds a file's page Markdown on its reading (`markdownWithheld`); one gate decides it (`Extractor.sees_masked`), and a service or an API key reads real values. A reading and a layout are masked on the same gate (`masked_reading` and `masked_layout`, `services/documents-service/src/ops_documents/masking.py`): page text, blocks, lines, table cells (by the label of their row or the header of their column), table captions, words (a number printed over several words is hidden in each) and form field values. Every other documents answer such a person gets (a read, a classification, a split, a document type with its versions and samples, an example, a test run, a template suggestion) goes through one function, `seen`, over one table in that module, `MARKS`: each place an answer can hold something, by its path, with one mark. `show`: as it is (ids, codes, counts, the product's sentences, the team's own names). `field`: masked as the field its path names. `text`: the document's or the model's words on a field (a quote, a reason, a doubt, a crossed-out value), hidden whole where the document type protects a field and masked by the patterns elsewhere. `blank`: words with no field to judge by (a classification's reason, a split's quote), masked by the patterns and with their numbers blanked. `hide`: one fixed placeholder, a list keeping its length. A place the table does not name is left out of the answer, so a new answer field reaches such a reader only once it has a mark (`tests/test_masked_route_table.py` fails until then). What a place shows depends on that place and the document type, never on another value of the answer. A field is protected by its path: its key or its label names personal data, or the keys or the labels from its group down, read together, do (`account` and `number` do, `account` and `balance` do not). Where a document type protects a field, a number in its other text fields is blanked and the words around it stay: neighbouring words that hold digits, four or more digits together, except a year alone. A number stays where it belongs: in a field of type number, money, rate, date, boolean or enum, and in a field whose key or label ends in an identifier word (an invoice number), unless the key, the label or either read from its group down holds a word for an account, card, tax or social security number; a record's own number such as a tax invoice number still stays. The words a value was read from (`extractedValue`, `reads`) are blanked too when the value was refused, when a person typed the value, or when they are none of a choice's options. The patterns still apply there. The page and box of every field stay. A read is judged by the field definitions it was read with; a sample and a test run, which belong to no version, by every version of their type: a field any version protects is protected, and a number belongs in a field only where every version that has it says so. A partly blanked value is not such a reader's to confirm, and a value they type in such a type teaches it no example. A read with no saved document type (its fields named by the request or proposed by the model) has no definition to judge by, so such a reader gets its envelope only (id, revision, file, status, error, the pages read and the reading tier) with `valuesHidden`. Such a reader's own request that names fields is refused with 400 and one sentence saying to read the file with a saved document type. That refusal is no access decision: the person may read the file, and with any saved type; the envelope is what keeps the values from them, and the refusal only stops a read being paid for that would answer them nothing. A change to a read whose answer shows its caller no fields answers 400 with one sentence, whatever field or record it names. A detect read that found no sure kind has no fields and goes through the table: its type id, name, confidence and floor stay and its reason is masked. A template suggestion keeps its pages, boxes, zones and match flags; its anchor words, missing anchors and compared values are hidden, with `valuesHidden`. A saved template's anchor words and the anchors a read missed are hidden, and such a reader's save of what a hidden anchor is shown as is refused, so templates left out of a new version are kept as they are. A reading's sheet names, form field names and warnings are masked as its text is, and the warnings of a reading asked for by one page are hidden whole. What is stored is never changed, so a service, an API key and a team that does not mask read it as stored. What a documents route answers beyond that is not masked: a page image is a picture, a person's name is not in the rule, and a sample's and a file's name are shown as stored. A publish request holds no customer data and is left; any other task naming no deciding team is masked for a person. Not masked: a person's own memories export (their own data, to them only) | `services/agents-service/src/ops_agents/api/agent_registry.py:39`; `packages/ops_access/src/ops_access/policies.py` (`aiStepsMaskPersonalData`, `team_off`); `field_kind`, `masked`, `packages/ops_pii/src/ops_pii/__init__.py`; `sees_real_values`, `as_seen_by`, `card_as_seen_by`, `services/agents-service/src/ops_agents/api/hitl_facade.py`; `list_activity`, `services/agents-service/src/ops_agents/api/routers/activity.py`; `_shown_rows`, `services/agents-service/src/ops_agents/api/routers/batches.py` | Mask by field name and number-typed values in ops_pii, so every caller gets it; a task's real values are for whoever may decide it, through the decide cell, not a setting | 2026-10-19; field names and task view 2026-11-24; record ids and Hidden wording 2026-12-14 | in review; field names and task view built |
| E35 | A widget session approves for no team; the decision is made in Reviews | widget routes | Decided | 2026-10-17 | decided |
| E36 | Builder help and route by meaning have no policy yet; page images (`pageImages`) is uncommitted | `policies.py` | Off per team until turned on through `can()` | 2026-10-18 | not built |
| E37 | Credentials are entered only by a person in the console; outside dev, start refuses a credential still set in the environment | tools secrets, platform sign-in settings | Root signing keys stay in the environment | 2026-10-18 | decided |
| E38 | A seeded library widget answers 409 `seeded_widget` to an edit, whoever asks: it is locked by where it came from, not by a cell | `services/agents-service/src/ops_agents/api/routers/widgets.py:60` | A defect: seeded definitions are records editable through `can()`, never locked (owner's standing rule, 2026-10-18); the lock goes | 2026-10-19 | to fix |
| E39 | Check before sending fails closed: a `checkBeforeSend` platform-service cannot read counts as on, and a judge that cannot answer holds the write for a person (`NO_JUDGE`), so an outage never lets a write skip its check | `services/tools-service/src/ops_tools/modules/policy.py` (`CheckBeforeSend.on`); `send_check.py` | Writes wait for a person while the policy or the judge is unreachable; nothing goes out unchecked | 2026-10-19 | decided |
| E40 | The MCP server refused `/mcp/production/{team}` | — | The address is `/mcp/{team}` and every call over it is a test run, which uses an app's sandbox account when the team has one; a write still needs a person | 2026-11-03 | superseded |
| E41 | An API key is refused at a module's test console and at a try of one tool though it holds `tools.run` | `services/tools-service/src/ops_tools/modules/service.py` (`ModuleService.test`), `modules/tries.py` | Keys hold `tools.run` for the gateway call path over MCP (E28), which logs and rate-limits each call; the test console is a person's and its reads are neither logged nor limited. Resolves once the test console's calls go through the logged, rate-limited gateway path | 2026-10-19 | to fix |
| E42 | The workspace's owner cannot leave it, or be removed or demoted on the member routes, until they transfer it (409 `owner_must_transfer`) | `services/platform-service/src/ops_platform/store/lifecycle.py` (`leave`, in the transaction that would remove them); `workspace_lifecycle.py` (`refuse_owner`) | A workspace always has one owner; ownership itself is the grid cell `workspace.manage` held by the built-in role Owner, moved only by a transfer | 2026-10-23 | decided |
| E43 | A team's last active admin cannot leave it (409 `last_admin`) | `services/platform-service/src/ops_platform/workspace_lifecycle.py` (`leave_team`) | A team never exists without an admin, as the member routes already keep for a removal or demotion | 2026-10-23 | decided |
| E44 | A closed workspace refuses sign-in, sessions and service tokens to everyone but its owner (403 `workspace_closed`), whatever their roles | `services/platform-service/src/ops_platform/auth.py` (`start_session`); `workspace_lifecycle.py` (`closed`) | A deleted workspace stays restorable by its owner for the restore window and is closed to everyone else; the owner reaches only `/v1/me`, sign-in and Restore | 2026-10-23 | decided |
| E45 | A plugin's tool module answers 403 `plugin_module` to every edit, publish, delete, review request and access request, whoever asks: its tools change only when the installed plugin is upgraded | `services/tools-service/src/ops_tools/modules/service.py` (`_not_a_plugin`) | The module is system-held, as the platform's tools are; teams turn the plugin on or off instead | 2026-10-29 | prototype |
| E46 | The `plugins` policy (the install switch) | — | The policy is gone; an installed plugin is available to every team, which turns it on for itself, and settings fixed for every team come from the install config (`OPS_PLUGIN_LOCKED`); the refusals that follow are E53 | 2026-11-03 | superseded |
| E47 | A members-only hosted form refuses anyone signed in outside the team that shares it, and answers the same for a form that does not exist (403 `form_members_only`) | `services/agents-service/src/ops_agents/api/routers/forms.py` (`_member_form`) | The form is the team's own start form shared with its members; reading it in another team would cross the team boundary, so a person outside it learns nothing about it | 2026-10-30 | prototype |
| E48 | `egressNewHosts` defaults to `ask_security`: a host the account has not listed waits for the Security team, unless the policy says builders, any public host or block; an unreadable policy counts as `ask_security`. A new workspace's first seed writes `any_public`. Under `builders` or `any_public` the host is listed in the name of the person who named it, audited, because a module's hosts are rows of the list | `packages/ops_access/src/ops_access/policies.py`; `services/tools-service/src/ops_tools/egress.py` (`NewHosts`) | Reaching a new outside address is a security decision, so the default asks Security; private, loopback, link-local and metadata addresses are refused under every value | 2026-11-03 | prototype |
| E49 | `appsChangeWithoutAsking` defaults to no app listed, so a write in a chat runs without asking. When a team turns asking on, the person in the chat answers Allow, Deny or Allow for this chat; a write on a test account never asks, and a workflow or an agent run with nobody in it is not asked | `packages/ops_access/src/ops_access/policies.py`; `services/tools-service/src/ops_tools/gateway_calls.py` (`needs`, loosened by `app_changes_quietly`); `services/tools-service/src/ops_tools/app.py` (grantable operations carry the same answer in `requiresApproval`); `services/agents-service/src/ops_agents/graphs/agent_wrapper.py` | Writes run by default; asking is one team switch, designed and not yet built (the code keeps the separate fields). An unreadable list counts as off | 2026-11-10 | decided |
| E50 | In a chat, a write whose app asks before changes is answered (Allow, Deny, Allow for this chat) only by the person who asked, whatever their role; an admin or reviewer cannot answer it for them, and an API key they made is not them. A run a person sends to an agent through the API follows the same rule; one an API key sends has no person to ask, so a reviewer decides its writes. A write any reviewer approval holds is decided as before | `services/agents-service/src/ops_agents/api/auth.py` (`require_asker`); `api/hitl_facade.py` (`check_thread_decider`); `api/routers/reviews.py` (`record_approval`); `api/publish_reviews.py` (`withdraw`, a requester taking back their own publish request); `services/tools-service/src/ops_tools/approvals.py` (no token for an "ask the person" write from another's approval) | The answer is the person's consent to their own change, not an approval, so no grid cell grants it to anyone else | 2026-11-10 | decided |
| E51 | Superseded 2026-11-24 by row E62. Was: `requesterMayDecide` is on by default, so approvals follow the team's roles; the two-person rule (the value off) is an advanced team setting, and an Admin of the team decides their own request whatever it says. No refusal is held back by default | `packages/ops_access/src/ops_access/policies.py` (`requesterMayDecide`, `requester_may_decide`); `can()` in `packages/ops_access/src/ops_access/check.py` | Owner decision: admins can do everything, including deciding their own requests | 2026-11-22 | resolved |
| E52 | A person's own app account is used only by that person: a call that names it without acting for them (a workflow step, a schedule, someone else) is refused (403 `ACCOUNT_NOT_YOURS`), and a person with two accounts of an app and no default is asked which (403 `ACCOUNT_CHOICE_NEEDED`) | `services/tools-service/src/ops_tools/gateway_calls.py` (`refusal`), from the account's owner in `connections/service.py` | The account and its sign-in are the person's; nobody acts on them in their name | 2026-11-14 | decided |
| E53 | A tool call is refused when the team has not set the app up: the app is off for the team (403 `APP_OFF_FOR_TEAM`), the install does not load the plugin (`PLUGIN_DISABLED`), the tool is not added to the team (`TOOL_NOT_ADDED`), or the account it needs is not signed in (`CONNECTION_NOT_LINKED`, `NOT_SIGNED_IN`). One exception: a tool that only loads knowledge needs no adding when kb-service or files-service calls it to read a source (`SOURCE_READERS`, told by the signed service token); it runs while the app is on, and every other caller of one that was taken out is refused | `services/tools-service/src/ops_tools/gateway_calls.py` (`_before_policy`); the team switch is `PUT /v1/apps/{id}/team` (`connections.manage`), the install config is `OPS_PLUGIN_LOCKED` | Each comes from the team's own set-up, changed through `can()` (`connections.manage`), or from the install; replaces E46 | 2026-11-14 | decided |
| E54 | Resolved 2026-11-16: the membership roles a sign-in provider may give through a group rule are the catalogue's rank, lowest first (`chat_user`, `viewer`, `builder`, `approver`), without its top, admin, which a provider never gives (D5) | `packages/ops_access/src/ops_access/catalogue.py` (`MEMBER_ROLES_BY_RANK`), read by `services/platform-service/src/ops_platform/store/signin.py` (`SIGNIN_ROLES`) | The rank is the roles grid's own; no role name is listed in platform-service | 2026-11-15 | resolved |
| E55 | A team's approval rule looser than the Security team's floor (`approvalsFloor`) is refused with 409 `approval_floor`, whoever holds `approvals.manage` | `PolicyStore.set`, `services/platform-service/src/ops_platform/store/policies.py`; `below_floor`, `packages/ops_access/src/ops_access/policies.py` | Owner, 2026-11-20: the Security team may lock a workspace floor per rule that teams cannot loosen, as Power Platform's environment group rules lock a setting for environment admins | 2026-11-20 | decided |
| E56 | A role that holds a permission no group is given (a privileged cell) is given to people only: giving it to a group is refused with 409 `privileged_for_group`, naming the cells, so a membership change in the sign-in provider never grants it | `RoleService.assign`, `services/platform-service/src/ops_platform/roles.py`; `PrivilegedForGroupError`, the roles store | Owner, 2026-11-22: privileged roles go to people only, never to a group | 2026-11-22 | decided |
| E57 | A file brought in from a watched folder is readable by every member who reads Files, whoever may see it in the source: the source's access list is stored with the time it was read (and "not known" is kept apart from an empty list) but not applied. Conditions: only Admin and Builder add a watch (`watches.manage`), each change writes an audit entry naming the folders, and the dialog's review step says the whole team can read the files. Applying the list waits for the person-to-source identity match | `services/files-service/src/ops_files/watch_routes.py` (`watch_manager`), `services/files-service/src/ops_files/watches.py` (the stored `access_list`), `apps/console/src/components/files/watch-folder-dialog.tsx` (the notice) | Record the list as a dated snapshot and apply it later, as knowledge sources hold the same position today | 2026-11-23 | decided |
| E58 | The workspace's agent instruction sections are changed with `settings.manage` held in the team the request acts in, so a team's Admin outside the Security team changes them, unlike the other `SECURITY_TEAM_ACTIONS` (E26). `GET /v1/me` lists the Security-team cells a team's own grid holds apart, under each team's `heldInTeam`, so a Security-only screen still reads them as held in the Security team only | `_may_change`, `services/agents-service/src/ops_agents/api/routers/instruction_sections.py`; `permissions_view`, `services/platform-service/src/ops_platform/roles.py` | The section list is a workspace setting an Admin keeps; a cell of its own (as `approvals.manage` replaced `settings.manage` for the approval rules) is the cleaner follow-up | 2026-11-24 | decided |
| E59 | The seeded Owner role differs by account: only the install's own account's Owner (`install_account()`: the bootstrap tenant, or the development tenant when none is set in single mode) is granted `install.manage`, the right to change the shared default model. On an install with many accounts and no bootstrap account no person is granted it, and models-service writes the shared default from its own settings at start-up, with no API call | `services/platform-service/src/ops_platform/tenants.py` (`install_account`); `store/roles.py` (`grant_install_right`), called at boot (`__main__.py`) and when the account is seeded (`store/seeding.py`); migration `20261128_1200_install_right` | One install serves its own account first; an Owner of any other account holds no install right, so a hosted sign-up never changes what every account uses. Reset of the install account's Owner keeps the cell | 2026-11-28 | decided |
| E60 | An approval token is minted only for what agents-service recorded: an approver with no recorded `reviews.decide` approval is refused with 409 `approver_not_recorded`; a mint that names no person (no X-Acting-For) is refused with 403 `asker_required` unless the record names no asker and the header says `no-person`; and a mint whose X-Acting-For differs from the recorded asker is refused with 403 `asker_mismatch` | `ApprovalMinter.mint`, `services/tools-service/src/ops_tools/approvals.py` | These are data checks against the recorded review, not role rules: who may approve is decided by `can()` in agents-service when the review is decided (E13); the gateway checks the token matches that record, so the own-request rule holds the person who really asked | 2026-11-29 | decided |
| E61 | An agent spec grants only what its author may pick: on create (`POST /v1/agents {spec}`), spec save (`PUT /v1/agents/{id}/spec`), try (`POST /v1/agents/spec/try`) and validate, each tool, knowledge base, skill, guardrail or helper the spec adds over the newest version needs the author's view cell for that kind in the agent's team (`chat.run` for a helper); each hook needs `secrets_egress.manage` (a Security admin); each sandbox host (`sandbox.network.allow`, a secret's hosts) needs `tools.create`, as setting an app's address does; and a budget ceiling above the one the newest version holds needs `agents.publish`. Otherwise 403 `grant_refused` with one problem per item and its path, and nothing is saved. What the newest version already holds stays, and the provisioning service is not checked | `GRANTS`, `grant_problems`, `services/agents-service/src/ops_agents/api/routers/agent_spec.py`; the chat builder's offers (`_offers`, same file) read the same `GRANTS` table | A drafted or uploaded spec must not grant more than the person saving it could choose by hand; the drafter's offers filter alone left the routes open. The hook, host and budget cells are existing cells chosen because none of their own exists | 2026-11-30 | decided, after the chat builder security review |
| E62 | `requesterMayDecide` is retired: declared off so an older service reads Admin only, and a save is refused with 409 `policy_retired` naming the Approvals · decide row. Who approves their own request is that cell, read by `can()` | `packages/ops_access/src/ops_access/policies.py` (`requesterMayDecide`); `Policies.set`, `services/platform-service/src/ops_platform/policies.py` | The declaration and stored values go once no supported service reads them (three roles, I7) | 2026-11-24 | decided |
| E63 | Saving typed values names who typed them (`enteredBy`) only from a service token; a person's token naming it is refused with 403 `entered_by_service_only`, and a person's own corrections are recorded as themselves | `correct_fields`, `services/documents-service/src/ops_documents/app.py` | A data check on who the caller is, not a role rule: whether the caller may edit the read is `can(.., "documents", "edit")`; the decider named by the Save typed values step was checked in the run's team by the decide route | 2026-12-20 | decided |
| E64 | The AI Risk review decision route accepts only a service token signed for tools-service with the `risk:manage` scope; any other caller is refused with 403 `service_required` or `scope_required` | `decide_risk_review`, `services/platform-service/src/ops_platform/api/risk_routes.py` | A check on which service is calling, not a role rule: the person who decided is checked by `can()` for Approvals · decide and AI Risk · manage in `Decisions.decide` before anything is saved | 2026-12-21 | decided |
| E65 | The link that answers a waiting Wait for or Ask step is read, in the run's detail, by the person or API key that started the first run of its chain; where no person did, a key included, also by whoever may edit the workflow in its team (`workflows.edit`, read by `can()`). A chain whose first run is gone or in another team counts as started by no person | `reads_link`, `services/agents-service/src/ops_agents/api/routers/engine.py` | The link answers the step for whoever started the work, so no grid cell grants it to another person, as E50 for a chat write | 2026-12-27 | decided |
| E66 | The routes that close a version, keep a made file and list made files take only documents-service's token with `X-Acting-For`; any other caller is refused with 403 `scope_required` | `DOCUMENTS_ONLY`, `services/files-service/src/ops_files/written_export_routes.py` | A check on which service is calling, not a role rule: the named person is then checked as the item's maker and by `can()` on the `written` cells | 2026-12-27 | decided |
| E73 | A download of a written item is a signed-in person's: an API key, a workflow step, a schedule, a service or a call for nobody is refused with 403 `role_required`, and where files-service refuses the person the item (403, decided there by `can()` on the `written` cells) documents-service passes the refusal on under the same code | `exports_router` (`of`) and `Exports._read`, `services/documents-service/src/ops_documents/exports.py` | The job acts later as that person, so only a person can start one. Who may read the item stays with files-service's `can()` | 2026-12-28 | decided |
| E74 | A job that makes a file runs only when the token minted for the stored address names the same subject as the person who asked; otherwise the job ends refused with no file | `Exports._as_asker`, `services/documents-service/src/ops_documents/exports.py` | An identity check on the token, not a role rule: an address can come to name another account between the request and the job | 2026-12-28 | decided |
| E75 | A clean file's content route lets documents-service, with the `files:letters` scope and `X-Acting-For`, open the named person's own private pictures, and nothing else the header would not | `get_content`, `services/files-service/src/ops_files/app.py` | A download draws the pictures the person put in their own document. A check on which service is calling; every other rule of the route still applies | 2026-12-28 | decided |
| E76 | Saving the team's brand is allowed to whoever may manage the team (`team.manage`), and reading it to whoever may view their own documents (the `written` cells); no cell of its own is added | `WrittenBrands`, `services/files-service/src/ops_files/written_brand.py` | The brand is a setting of the team, so whoever manages the team sets it | 2026-12-27 | decided |
| E77 | A template added to a team (`documents.publish`) is offered at once, with no second person's review, unlike a first publish under E01 | `WrittenTemplates`, `services/files-service/src/ops_files/written_templates.py` | A template is a text a person reads and changes in a private document before anything is sent, and it runs nothing | 2026-12-27 | decided |
| E67 | kb-service takes `knowledge.answer.withheld` and `chat.answer.reported` only from a service token signed for agents-service, and takes nothing else from it; otherwise 403 `service_not_allowed` | `receive_event`, `services/kb-service/src/ops_kb/app.py`; the grant is `service_scopes_at` in `packages/ops_service_kit/src/ops_service_kit/settings.py` | A check on which service is calling, not a role rule. A sender list at the outbox would replace it once one exists | 2026-12-24 | decided |
| E68 | A knowledge search is refused with 403 `forbidden` when the call carries no granted base, or none of those granted exists any more. A base outside the grant is 404, and naming none is 422 | `KnowledgeSearch.run`, `services/tools-service/src/ops_tools/knowledge_tools.py` | A check on what the call was given, not a role rule: the bases come from the agent, the workflow step or the MCP address, and who may set those is decided by `can()` where they are saved | 2026-12-27 | decided |

## Access rules

The rules every access question is answered from. Code comments cite them by id (`D40`, `D59`); ids are kept, and a
retired id is not reused.

| # | Rule |
|---|---|
| D01 | People read the stored `approver` role as Reviewer. The stored and wire value is `approver` |
| D02 | Each team has one role model; built-in roles are data |
| D03 | A role comes from the verified token only (the `access` claim for the `X-Team-Id` team), never from a body, query or header the caller sets |
| D04 | A builder or admin of the owning team writes definitions; a reviewer, builder or admin decides; a viewer reads. Other callers get 403 `role_required` |
| D05 | Acting in a team the caller is not in (the `X-Team-Id` header) is refused with 403 `team_forbidden` naming that team; reading a record of another team answers 404 with no team named, as one that does not exist; another tenant's record is 404 |
| D06 | Every record belongs to one team ([identity and tenancy](identity-and-tenancy.md#the-team-is-the-workspace)); whoever the grid lets change it in that team changes it |
| D07 | A builder or admin pauses an agent, as for workflows |
| D08 | A builder or admin starts a run, test or live; an API key of the team starts live runs only |
| D09 | Whoever started a run cancels it, or a reviewer or admin of the run's team |
| D10 | Whoever holds the decide cell in the reviewing team (Reviewer, Builder and Admin by default) decides a review, with separation of duties and step-up |
| D11 | Every role in an agent's team may chat with it; every agent belongs to one team |
| D12 | The console shows Decide or Cancel from the server: `canDecide` and `canCancel` on each record, filled by `can()`. A Human Task also says `canAssign`, `canReassign` and `canReturn`, each by the check its route runs (the decide cell in the acting team and on the task; return only on a publish request); no setting adds to them |
| D13 | Whoever holds `access.view` in a team checks another person's access there; a workspace admin does so in every team. The check runs the same `can()`, so policies show as reasons |
| D14 | The checked person is not told; each check is audited with who checked whom |
| D15 | Policies start at the defaults in [Policies](#policies) and [Approvals](#approvals): access policies are open and an admin switches stricter rules on; approvals are safe by default (row E51) |
| D16 | Admins do everything in their team; a workspace admin does so in every team |
| D17 | A refusal outside the grid and policies is a defect unless the [Exceptions register](#exceptions-register) records it |
| D18 | Definitions are database records seeded from files; built-in workflows, roles and task types are edited through `can()` and are never locked |
| D19 | Security for a definition lives in the step that acts (`notDecidedBy`, the Approvals · decide cell), never in a lock on the definition |
| D20 | Superseded by row E62 (Approvals · decide). Was: `requesterMayDecide` is a team policy, per area, on by default (row E51); a team turns the two-person rule on (the value off) with `approvals.manage`, under the Security team's floor; an Admin of the team is never refused their own request |
| D21 | Separation of duties is part of `can()`, as `not_by` and `requested_by`; two-approver counting stays where approvals are counted |
| D22 | Admins see roles as a roles × permissions checkbox matrix and edit built-in roles' cells there |
| D23 | Chat user is a role that chats with the team's published agents and sees only its own threads |
| D24 | A control a person cannot use carries a ⓘ "why can't I" that names the missing cell or policy |
| D25 | Role tests go through invites and role changes, with `OPS_SEED_EVERYONE_ADMIN` off; the first seeded user is admin and builder for testing |
| D26 | An invite starts on Viewer |
| D27 | An invite lasts seven days, is single use and is made only by a team admin. Its link is shown once, for the admin to pass on; only its hash is kept, and the assistant's answer never holds it. Inviting the person again on the Access page makes a fresh link and ends the one before |
| D28 | Test threads need `agents.test`, are badged everywhere and are kept out of counts, budgets and memory |
| D29 | Anyone holding `connections.manage` creates shared connections |
| D30 | AI features are off by default. Each is a team setting turned on through `can()`: AI steps, task assist, check before sending, builder help, page images to the model |
| D31 | `redactPii` masks what people see; it defaults on and the model sees real values |
| D32 | Only a person enters credentials, in the console. Root signing keys stay in the deployment's environment |
| D33 | Every tool secret belongs to a team and no service reads one; model provider keys are in an account-level store in models-service that account admins edit |
| D34 | A team owns its secrets: its admins add, change and remove them and its builders read them (D59), unless `securityTeamAddsSecrets` is on |
| D35 | Knowledge is shared by the team: any builder changes or deletes its bases and sources |
| D36 | Chats are private by default (`chatThreadsOwnerOnly`); turned off, the team's admins read them |
| D37 | Only the person edits what agents remember about them |
| D38 | A Security-team rule is held by the Security team, a per-workspace setting; Admin in another team holds none of `SECURITY_TEAM_ACTIONS` |
| D39 | An assignment has a person, team or group subject, a role, a team or `*`, and an optional expiry; the permission version rises on every change, which applies on the next request (D62). A group's assignment never carries a privileged cell (D68) |
| D40 | A custom role may be narrower than any built-in role and may not hold secrets, egress or Security-team cells. It may hold `approvals.manage`, so a custom role can own a team's approval rules |
| D41 | A service passes `can()` with `area:action` scopes in its token; otherwise 403 `scope_required` |
| D42 | People may call service routes, each with the cell it needs, answering their team's records only |
| D43 | An approver or admin of the Security team decides a module security review for a security change, of the module's team otherwise; never the requester or saver |
| D44 | The module's team decides a tool access request in Human Tasks, with the same requester policy and step-up; the module's builders and admins revoke grants |
| D45 | A tools review run is owned by the deciding team; `created_by` is who asked, so the requester rule applies. A tool access run names the asker on its review step (`requestedBy`) instead: they may be in no deciding team |
| D46 | Publishes wait for review per team and area: always, major (default) or never; a security change is always reviewed by Security; an unreadable policy waits |
| D47 | A builder or admin of the agent's team makes a widget deployment; a person reaches it with a 15-minute session from the customer's SSO token or a team key, bound to deployment, origin and person |
| D48 | A widget session does not approve; the decision is made in Reviews |
| D49 | A team admin creates API keys; tokens live 15 minutes, sessions 8 hours; revocation reaches other services within 15 minutes |
| D50 | The thread's owner continues a spent chat budget; whoever holds `chat.manage` (Builder and Admin by default) raises it |
| D51 | Whoever holds `files.create` in the team changes document types; others see those pages read only |
| D52 | An admin of the Security team changes storage settings; every save is audited |
| D53 | A secret's team scope is enforced in the gateway: a call reads only its own team's secret (one team per secret, no scopes); a secret in use cannot be deleted |
| D54 | A platform admin or the command line provisions a workspace; `system` records need `manage`, `managed` records change freely and template fields come back on the next provisioning run |
| D55 | Teams are flat and created by a workspace admin; the Security team and the default team are settings |
| D56 | The extraction floor is a quality threshold with the engine's default, outside access |
| D57 | A password account steps up with password plus TOTP when enrolled; SSO and Google accounts step up at their IdP |
| D58 | A money approval needs two distinct approvers when the operation says so. A step-up under five minutes old is asked only where the operation or the workspace asks for one |
| D59 | Builder holds every cell in the team except people and access (members, roles, assignments) and the workspace's settings: connections, secrets, auth configs and testing a connection included; nor the team's own settings (`team.manage`: the default agent new chats start on). Admin holds every cell |
| D60 | Role permissions live in the database. A workspace admin edits any role's cells on Access › Roles, built-in or custom, each change audited; the code grid is seed data, with Reset to default per built-in role |
| D61 | An auth config's client secret is changed on its auth config only. The Secrets page lists it read only with a link to the config, and the secrets API refuses a rotate or delete of it (409 `credential_secret`) naming the config |
| D62 | A change to roles, cells, assignments or policies reaches the services on the person's next request: each service compares the token's `perm_version` with platform-service's current one and refuses an older token (401 `permissions_changed`), so the client renews it. The database is the one source; the token is a copy checked by version |
| D63 | Each workspace's Security team is held on its own record, edited by a workspace admin through `can()` on Settings › Workspace and read by every service from the token, or from platform-service for a review a service opened. The install setting names only a new workspace's team |
| D64 | The install sends its own mail (password resets, a `send_reply` that names no mailbox) with its own provider and password from the environment; a team reads and sends mail only through its mailbox records, each with its own secret. No setting names a mailbox or a team's secret |
| D65 | A model call uses the provider key of the account it names (`X-Tenant-Id`, which every calling service sends); a call that uses an account's key without naming one is refused, 400 `tenant_required` |
| D66 | A workspace's sign-in secrets are kept in the workspace, sealed under the install's secrets key: a Security team admin saves or deletes one through `can()` (`settings.manage`), each change audited, and a provider names it as `clientSecretRef`; no value is read back, and one a provider names is not deleted (409 `secret_in_use`) |
| D67 | A workspace admin creates a custom role from scratch or as a copy (less the cells D40 keeps from custom roles), renames, edits and deletes it on Access › Roles; a delete names the holders and moves them to another role. An admin of a team gives a person a custom role in that team on Access › People; a built-in role comes with the team role. Every change goes through `can()` and is audited (`role.create`, `role.rename`, `role.delete`, `role.grant`, `role.ungrant`) |
| D68 | A role is a stored set of cells, given to a person or a group in one team or in every team; `can()` asks whether any applying assignment holds the cell. A new workspace starts with five seeded roles (Admin, Builder, Reviewer, Viewer, Chat user); Security admin is Admin of the Security team and Owner is the one owner, both attached by rule. The privileged cells (`PRIVILEGED`) never come from a group (decided 2026-11-20) |

## Errors

| Status and code | When |
|---|---|
| 401 | No valid token or key |
| 403 `role_required` | The caller's roles lack the cell; `details` names `teamId`, `area`, `action`, `roles` and `grantedBy` |
| 403 `own_request` | The person who asked, saved or started what is decided, while no role they hold in the deciding team has Approvals · decide, or an earlier approver of a two-person decision |
| 403 `not_decided_by` | The step names this person in `notDecidedBy` |
| 403 `system_record` | A `system` record changed without `<area>.manage` (E05) |
| 403 `team_forbidden`, `team_required`, `scope_required` | The baseline (see above) |
| 403 `admin_required` | platform-service's older code for a missing `access` or `audit` cell |
| 404 | Another tenant's record |

Read routes: `GET /v1/roles`, `GET /v1/roles/{id}`, `GET /v1/me/permissions`, `GET /v1/people/{id}/permissions`,
`GET /v1/access/holders`, `GET /v1/policies`, `GET /v1/policies/{key}`; write: `PUT /v1/policies/{key}` and the member
routes (APIs).

## Reusable parts

Built by the Access page for any page that adds people to a team or reads their roles; listed in the UI
component registry.

| Part | Path | Use it for |
|---|---|---|
| `InviteDialog` | `apps/console/src/components/shared/invite-dialog.tsx` | Inviting people by email with one role; saves as one form and says the link is shown once. Pass `teams` only where the service invites to a picked team; platform-service invites to the team in `X-Team-Id` |
| `InviteLinksDialog` | `apps/console/src/components/shared/invite-links-dialog.tsx` | Showing the links of the invitations just made, once, each with a copy button; the service keeps only a hash |
| `MEMBER_ROLES`, `roleLabel` | `apps/console/src/components/access/roles.ts` | The roles with the name people read ("Reviewer" for the stored `approver`) and a one-line description; the invite, the role change and the role facet read it |
| `useTeamRole()` | `apps/console/src/hooks/me-queries.ts` | Offering an action to the roles that may take it (Invite, Export of the audit log, legal holds) |
| `SettingCard` `cell` | `apps/console/src/components/shared/setting/setting-card.tsx` | A setting someone may see but not change: pass the cell it needs (`{ area, action, everyTeam? }`); the card locks itself from `useCan` and shows `LockNote` in place of Save, but only once the check says no, so nothing flashes while it loads |
| `LockNote`, `useLockReason` | `apps/console/src/components/shared/locked-reason.tsx` | The one sentence a lock says: the refusal `GET /v1/me/why` gives for the cell, then who in the team can give roles. A page never writes a role's name into a lock |
| `NoAccess` | `apps/console/src/components/shared/query-states.tsx` | A page whose data the role may not read: the page checks the read cell first and asks for nothing it would be refused |

An empty review queue or the team switcher that offers "Invite a reviewer" opens `InviteDialog` and then
`InviteLinksDialog` with the result of `useInviteMembers()`; `MembersPanel` is the Access page's own list and is not
for reuse.

## Keeping this page true

| Check | Runs | Fails when |
|---|---|---|
| `scripts/roles_matrix.py --check` | `make python-verify` | The grid above differs from `ops_access` |
| `scripts/check_access_exceptions.py` | Every commit (`scripts/verify-staged.sh`) and `make python-verify` | A 403, a role-name comparison, a system lock or a policy default appears that `access-exceptions-allowlist.txt` does not list against a register row, or a listed one is gone and its line was not lowered. Also, against the lane files in `scripts/access-baselines/` (which may only fall): a compare on a role id constant (`ADMIN.id`, `ADMIN_ROLE`, in Python or a SQLAlchemy expression), a policy written onto a caller, a read of a caller's `.roles`, `.access` or `.grids` or a `roles_in` call outside `ops_access`, and a policy declared `decides="who"`. A policy with no declared kind, or a policy read under an unknown name, always fails |
| `scripts/tests/test_builtin_roles_match_checks.py` | `make python-verify` | A service's check answers a cell differently from the grid |
| Access check | Each architecture review, and each question about access | A change, question or diff conflicts with this page, or asks something [Access rules](#access-rules) answers |

A new rule adds a row to Access rules in the same change that acts on it; a new exception adds a register
row and an allowlist line, which a maintainer approves in review on the pull request.

`check_access_exceptions.py` also counts, per lane, the routes whose body and dependencies never reach `can()`,
`require_admin` or a named public, own-record or service-only reason (kind `route-undecided`, in
`scripts/access-baselines/*.txt`). Each lane's count may only fall; a count is raised only to measure routes a merge
brought in, with the reason on the baseline line. The approve own requests cell is `SELF_APPROVAL` in
`packages/ops_access/src/ops_access/catalogue.py`, the one name every caller reads.
