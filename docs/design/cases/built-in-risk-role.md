# A built-in Risk user role

Status: proposed design, second version (2026-12-18). It replaces the first draft and applies the decisions of 2026-12-02, 2026-12-13, 2026-12-15 and 2026-12-18 listed below. Nothing here is built. It is written against `develop` and against the open pull request #650, because the build starts after that pull request merges and ships as its own pull request.

## The problem

A bank's second line (the risk function that checks what the business builds) needs to read every team's AI projects, record its own assessment of each, read the audit log and take the evidence away. Today only an Admin holds `access.manage`, the cell every risk route asks for. An Admin can also change the agents, workflows, members and roles being assessed, and a risk officer who can change what they assess is not independent.

## Today

| What | Where | Effect |
|---|---|---|
| Every risk route asks for `access.manage` in the acting team | `services/platform-service/src/ops_platform/api/risk_routes.py:80` | Only Admin holds it; every other role gets 403 `admin_required` |
| The area has no cell of its own | `docs/architecture/roles-and-permissions.md:462` | A risk officer has to be an Admin |
| A person acts only in the teams the token lists: their memberships, plus every team for a workspace admin | `services/platform-service/src/ops_platform/store/identity.py:217-224`; `packages/ops_identity/src/ops_identity/resolve.py` `_pick_team` | A grant in every team (`*`) gives a non-admin no way to pick another team: 403 `team_forbidden` |
| The portfolio, hub and inventory read the acting team's rows only | `risk_routes.py:121` | Isolation per request: one team picked in the switcher, that team's rows |
| Any membership role carries the member reads and writes | `catalogue.py:109` (`_READS`), `:134` (`_MEMBER`), `:325` (`MEMBER_ROLE_TO_BUILTIN`) | A person given Viewer to get a sign-in also reads agents and uploads files |
| The audit log needs `audit.view` | `catalogue.py:156-166` (a Builder holds every area not in `_NOT_BUILDERS`) | Admin and Builder only |

## Decided

| Date | Decision |
|---|---|
| 2026-12-02, 12-13 | The cells are `risk.view` (every read), `risk.run` (the question box on a hub, the asks in a draft), `risk.edit` (new project, record an assessment, rewrite and regenerate) and `risk.decide` (accept). AI Risk settings stay on `team.manage` |
| 2026-12-15 | Built-in roles are fixed; a team copies one to change it |
| 2026-12-18 | The Risk user is a fixed built-in role. Only Admin and the Risk user hold the risk cells by default; Viewer and Builder hold none, because every member reading and editing assessments was closed as a defect while the data was sample |
| 2026-12-18 | A hand-set risk level stays with `team.manage`, so with Admin |
| 2026-12-18 | The role ships after pull request #650 as its own pull request |
| 2026-12-18 | A risk officer acts in other teams through the team switcher; isolation per request holds. Company sign-in groups may grant Risk across every team |
| 2026-12-18 | The Risk user holds no `reviews.decide`: with it a risk officer could approve paused workflow runs and Security reviews, which changes what it assesses. A risk review is decided with `risk.decide` |
| 2026-12-18 | Whether a person may pick any team is decided by holding `risk.view` in every team, not by the role's name |
| 2026-12-18 | Someone given Risk keeps it even when another rule in the same team gives a Viewer membership; the risk cells add to what the person already holds |
| 2026-12-18 | `risk.decide` ships in the role with no route behind it. Accepting a risk review (a risk kind in the Reviews queue and the console Reviews page) is its own piece of work |

## The role

Risk user (`risk_user`): reads every project in the team and its evidence, asks questions and records assessments. It holds no member reads: it sees the AI Risk section and what that section needs.

| Area | Cells | Why |
|---|---|---|
| risk | view, run, edit, decide | The four decided cells |
| reviews | view | The queue. The role holds no `reviews.decide`, so it cannot approve a paused workflow run or a Security review, which would change what it assesses (decided 2026-12-18). `risk.decide` is held for the risk review kind, which has no route yet |
| knowledge | view, create, edit | A project's knowledge base is made and read as the person; an Ask needs `knowledge.view` |
| audit | view | Evidence is gated on the area plus `audit.view` |

Admin holds every cell, as for every area. The role holds no create, edit, publish, delete, run, decide or manage cell on agents, workflows, skills, tools, members, access or settings, and no cell from `_MEMBER` (files, documents, chat, cases). The role is fixed: editing its cells in place is refused, and a team copies it to change them. A person gets the role in one of two ways. As a membership role in a team (stored value `risk_user`, added to `MEMBER_ROLE_TO_BUILTIN` and the invite roles), that membership carries no member reads. As an assignment, to the person or to a group, in one team or in every team; it holds no privileged cell, so a group assignment is accepted.

Sign-in group rules pick the highest membership role any matching rule gives in a team (`store/signin.py:1095`, `SIGNIN_ROLES`). `risk_user` stays out of that ranking: a rule that gives it applies the Risk user as an assignment in that team, beside the membership the other rules give, and the membership is `risk_user` only when no other rule matches. So a person whose groups give both Viewer and Risk holds Viewer and keeps Risk.

## Acting in other teams

A grant in every team lets the person pick any team in the switcher; each request then acts in that one team and reads only its rows. Today the token's team list adds every active team for a workspace admin only. The change: `acting_teams` (`store/identity.py:217`) also adds every active team when the person holds `risk.view` through a role assigned in every team, whether the person or a group holds it. The check is on the cell, not the role's name, and is written the way a workspace admin is recognised (`is_workspace_admin`, `store/roles.py:782`: `access.may(p, "access", "manage", team=ANY_TEAM, from_any_team=True)`), as a sibling `access.may(p, "risk", "view", team=ANY_TEAM, from_any_team=True)`. A copy of the Risk user with another name passes, a copy that lost `risk.view` does not, and Admin passes as it does today.

| Blast radius | What changes |
|---|---|
| The token's `team_ids` | A person holding `risk.view` in every team lists every active team, as a workspace admin does; the token grows with the number of teams |
| Every service | They pick `X-Team-Id` from the token, so that person is accepted in any team and refused nothing the grid allows; no service changes |
| The team switcher | Lists every team for that person |
| `GET /v1/me/permissions` | Reports the Risk cells in each team the person may pick |
| Other roles in every team | Unchanged unless they hold `risk.view`. An every-team Reviewer or Builder still cannot pick another team; extending that to any role is a separate decision |

## Routes

The twelve routes on `develop` and the eight pull request #650 adds (delete, inventory list and entry, provider options, evidence, assessment submit and read, hand-set level). After the change none of them asks for `access.manage`. The flag is checked first, then the cell; API keys stay refused (401 `person_sign_in_required`); the refusal code stays `admin_required`.

| Route | Cell |
|---|---|
| `GET /v1/risk/portfolio`, `/subject-options`, `/owner-options`, `/inventory`, `/inventory/{id}`, `/provider-options`, `/business-lines`, `/corpus`, `/projects/{id}/hub`, `/projects/{id}/assessment`, `/assessments/{id}/draft` | `risk.view` |
| `GET /v1/risk/projects/{id}/evidence` | `risk.view` and `audit.view` (the area plus `audit.require_view` today) |
| `POST /v1/risk/projects/{id}/answers`, `POST /v1/risk/answers` | `risk.run`, plus `knowledge.view` as today |
| `POST /v1/risk/projects` (needs `knowledge.create` too), `POST /v1/risk/projects/{id}/assessments` | `risk.edit` |
| `DELETE /v1/risk/projects/{id}`, `POST /v1/risk/business-lines`, `POST /v1/risk/corpus`, `PUT /v1/risk/projects/{id}/risk-level` | `team.manage`, unchanged |

A project is addressed in the acting team: a project of another team answers 404, as today.

## Settings

The role adds no setting. Its cells are the only setting, and a team changes them by copying the role (`access.manage`, in every team). The AI Risk on or off switch, the corpus and the business lines stay on `team.manage`.

## Migration

One migration, on PostgreSQL and SQL Server (`deploy/database/golden/mssql` is regenerated): the `risk` area's cells go to Admin's stored grid (as `0016_builtin_grid_admin_every_cell` did), the Risk user role is added, and every custom role that holds `access.manage` gets `risk.view`, `risk.run` and `risk.edit`, so nobody who reaches the area today loses it. Builder and Viewer gain nothing: `risk` joins both exclusion lists (`catalogue.py:109`, `:156`). The roles page changes with it (row 462, the seeded role count in D68, the grid) and `scripts/tests/test_builtin_roles_match_checks.py`.

## Console

The AI Risk row and the area's pages show for a person holding `risk.view` (`apps/console/src/lib/nav.ts:132-133`, `RiskAreaGate`), and so do the inventory pages from pull request #650. A person without `risk.edit` or `team.manage` sees no create, assess, delete or set-level button. A Risk-only person sees the Risk-only shell drawn in the reviewed mock and no Build or Data rows.

## Proposed behaviour

1. A person with the Risk user role in every team (through a sign-in group) and a membership in team A picks team B in the switcher and reads B's portfolio, hubs, inventory and corpus.
2. The same person is refused every change outside risk: 403 on editing an agent, a member's role, a role, deleting a project, adding a business line or creating the corpus.
3. A hand-set level stands: the person cannot change it; an assessment they record keeps it and stores the computed level beside it.
4. Builder and Viewer get 403 on every risk route and hold no risk cell.
5. Risk in one team reaches that team only (403 `team_forbidden` elsewhere).
6. Evidence downloads need `risk.view` and `audit.view`; one audit entry is written.
7. Editing the Risk user's cells in place is refused; a copy saves.
8. A custom role that held `access.manage` still opens the area after the migration; Admin holds every risk cell.
9. A copy of the Risk user with another name, given in every team, picks any team; a copy without `risk.view` does not.
10. The Risk user cannot approve a paused workflow run or a Security review (403).
11. Across every built-in role, the migration changes nothing except Admin gaining the risk cells and the Risk user being added.
12. A person whose sign-in groups give both a Viewer rule and a Risk rule in one team holds Viewer and keeps Risk.

## Tests, by failure mode

Each is seen red once before the build, and committed alone first.

| # | Failure | Test (layer) | Revert to see it red |
|---|---|---|---|
| F1 | An every-team Risk holder cannot reach a team they are not a member of | Risk in every team through a group, Viewer membership in A; mint the token; read B's portfolio, hub, inventory and corpus; expect 200 and B in `team_ids`. Repeat with a copy of the role under another name (200) and a copy without `risk.view` (B absent, 403 `team_forbidden`) (api) | `acting_teams` back to admins only, or the check on the role's name |
| F2 | The role changes what it assesses | The same person creates or edits an agent, changes a member role, edits a role, deletes a project, adds a business line, creates the corpus, approves a paused workflow run, decides a Security review; expect 403 each (api) | Add `agents.edit` or `reviews.decide` to the role |
| F3 | A Risk user undoes a hand-set level | An admin sets high with a reason; the Risk-only person PUTs a level: 403; submits an assessment: level stays high, computed level recorded beside it (api) | Gate the level route on `risk.edit` |
| F4 | Builder or Viewer gain the area | Both read the portfolio: 403; their grids hold no risk cell (api) | Remove `risk` from `_NOT_BUILDERS` |
| F5 | The migration drops today's access | A custom `access.manage` role still reads the portfolio; Admin holds every risk cell; on PostgreSQL and SQL Server (api) | Skip the custom-role step |
| F6 | A one-team grant or a foreign id crosses teams | Risk in A only: B answers 403 `team_forbidden`; a B project id while acting in A answers 404 (api) | Read the team from the record |
| F7 | Evidence without audit access | A copy of Risk without `audit.view` downloads evidence: 403; Risk itself: 200 and one audit entry (api) | Drop `audit.require_view` |
| F8 | The built-in role is edited in place | Editing Risk user cells is refused; a copy saves (api) | Remove Risk user from `FIXED_ROLES` |
| F9 | The whole path through real services | A Risk-only person signs in, switches to B, opens the portfolio and a hub, submits an assessment, downloads evidence, sees no create, delete or set-level button, at 1440 and 390 (ui, a new use case beside uc-1001 and uc-1003) | Nav back to `access.manage` |
| F10 | The migration changes a role it should not | For each built-in role (Admin, Builder, Reviewer, Viewer, Chat user, Security admin, Owner), compare its grid and `GET /v1/me/permissions` for a person holding it before and after the migration: only Admin gains the risk cells; the Risk user is new, holds exactly the cells in the table above and no `reviews.decide` (api, on PostgreSQL and SQL Server) | Give Builder `risk.view` in the migration |

| F11 | A Viewer sign-in rule hides Risk | Two group rules in one team, Viewer and Risk, for one person: membership `viewer` and a Risk assignment in that team; the risk cells answer 200 (api) | Put `risk_user` into the sign-in rank list |

Eleven tests, one over the budget of ten for a medium change. F11 is a separate failure from F1 to F10: it is about which rule wins when two apply, which no other test reaches. The change touches the catalogue, a migration on two databases, twenty routes, the token and the console.

## Not in this card

| What | Why not |
|---|---|
| Accepting a risk review: a risk kind in the Reviews queue and the console Reviews page, decided with `risk.decide` | The cell ships in the role now with no route behind it, so a copy of the role can hold it; the kind, its route and the page are their own piece of work |
| One list of every team's projects | Needs a named `isolation.tenant_wide` reason (`ops_store` `isolation.py:222`), an exceptions register row, SQL Server, and a choice between every-team only and a union of teams. A risk officer works team by team meanwhile |
| An every-team grant of a role that does not hold `risk.view` letting a person pick any team | A separate decision; only a role holding `risk.view` in every team changes here |
| A hand-set level by the Risk user | Stays with `team.manage` |
| A project's named owner getting access from being named | Today the owner gets none; this card does not change it |
| A risk officer limited to one business line | A scope inside a team; the grid scopes are `all` and `own` only |
| An audit entry for each read by a risk officer | A separate setting for the audit log |
