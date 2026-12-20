# A built-in Risk user role

Status: proposed design, third version (2026-12-19). It applies the decisions of 2026-12-02, 2026-12-13, 2026-12-15 and 2026-12-18 listed below, and the review of the second version. Nothing here is built. It is written against `develop` and against the open pull request #650. The build starts after that pull request merges and after the central access release (`docs/plans/ops-ai/access/central-access.md` in the platform hub). It ships as its own pull request on the access lane, because new access checks wait for the access rebuild (R-ACCESS-5).

## The problem

A bank's second line (the risk function that checks what the business builds) needs to read every team's AI projects, record its own assessment of each, read the audit log and take the evidence away. Today only an Admin holds `access.manage`, the cell every risk route asks for. An Admin can also change the agents, workflows, members and roles being assessed, and a risk officer who can change what they assess is not independent.

## Today

| What | Where | Effect |
|---|---|---|
| Every risk route asks for `access.manage` in the acting team | `services/platform-service/src/ops_platform/api/risk_routes.py:80` (`:121` on #650) | Only Admin holds it; every other role gets 403 `admin_required` |
| The risk routes have their own API key branch | `risk_routes.py:53` | A key gets 401 `person_sign_in_required` from the route, not from the shared door |
| The area has no cell of its own | `docs/architecture/roles-and-permissions.md:462` | A risk officer has to be an Admin |
| A person acts only in the teams the token lists: their memberships, plus every team for a workspace admin | `services/platform-service/src/ops_platform/store/identity.py:217-222` (`acting_teams`); `store/me.py:88-96` and `:112` (`_workspace_admin`, the switcher); `packages/ops_identity/src/ops_identity/resolve.py:71` (`_pick_team`) | A grant in every team (`*`) gives a non-admin no way to pick another team: 403 `team_forbidden` |
| An every-team (`*`) assignment counts in whichever team the request acts in | `packages/ops_access/src/ops_access/check.py:128` (`roles_in`) | Harmless today, because a non-admin can act only in member teams |
| A knowledge base is changed by any Builder or Admin of the team | `services/kb-service/src/ops_kb/service.py:330` (`require_builder`, no owner passed), `:1008` (`_may_change`) | `knowledge.create` and `knowledge.edit` reach every base and source in the team |
| The portfolio, hub and inventory read the acting team's rows only | `risk_routes.py:80` | Isolation per request: one team picked in the switcher, that team's rows |
| Any membership role carries the member reads and writes | `catalogue.py:109` (`_READS`), `:134` (`_MEMBER`), `:325` (`MEMBER_ROLE_TO_BUILTIN`) | A person given Viewer to get a sign-in also reads agents and uploads files |
| The audit log needs `audit.view` | `catalogue.py:156-166` (a Builder holds every area not in `_NOT_BUILDERS`) | Admin and Builder only |
| Built-in roles refused an in-place edit | `catalogue.py:277` (`FIXED_ROLES`) | Admin, Security admin and Owner only; Builder, Reviewer and Viewer are editable |
| Sign-in group rules give one membership role per team, the highest-ranked one | `store/signin.py:1107`, ranking from `SIGNIN_ROLES` at `:75` | A rule never makes an every-team assignment |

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

Proposed with this version and not yet recorded as decisions: the build lands after the central access release; a sign-in group rule never grants Risk (Risk across every team comes from a group assignment made on the roles page); the Sources tab hides upload for the Risk user; only the Risk user is added to the fixed roles here.

## The role

Risk user (`risk_user`): reads every project in the team and its evidence, asks questions and records assessments. It holds no member reads: it sees the AI Risk section and what that section needs.

| Area | Cells | Why |
|---|---|---|
| risk | view, run, edit, decide | The four decided cells |
| reviews | view | The queue. The role holds no `reviews.decide`, so it cannot approve a paused workflow run or a Security review, which would change what it assesses (decided 2026-12-18). `risk.decide` is held for the risk review kind, which has no route yet |
| knowledge | view | An Ask and a hub read the project's knowledge base as the person |
| audit | view | Evidence is gated on the area plus `audit.view` |

The role holds no knowledge write cell. `knowledge.create` and `knowledge.edit` are team-wide (any base, any source), so a Risk user holding them could change the knowledge base of an agent it assesses. A new project's knowledge base is made by platform-service with its own service token (a `knowledge:create` scope added to platform-service's token), for the person, after `risk.edit` is checked. The base records the person as its creator, so the hub and the audit say who made it.

Admin holds every cell, as for every area. The role holds no create, edit, publish, delete, run, decide or manage cell on agents, workflows, skills, tools, knowledge, members, access or settings, and no cell from `_MEMBER` (files, documents, chat, cases). The role is fixed: it joins `FIXED_ROLES`, editing its cells in place is refused, and a team copies it to change them. Builder, Reviewer and Viewer stay editable; fixing them is a separate change. A person gets the role in one of two ways. As a membership role in a team (stored value `risk_user`, added to `MEMBER_ROLE_TO_BUILTIN` and the invite roles), that membership carries no member reads. As an assignment on the roles page, to the person or to a company group, in one team or in every team; it holds no privileged cell, so a group assignment is accepted.

Sign-in group rules do not offer `risk_user`: a rule gives one membership per team and never an every-team assignment, and `risk_user` stays out of `SIGNIN_ROLES`. A rule naming it is refused with 400. Risk across every team for a company group is an assignment of the role to that group in every team, made on the roles page. A person whose sign-in rule gives a Viewer membership in a team and whose group holds Risk keeps both.

The risk cells are never offered on an API key. They join the list of cells that never go on a key (central access design, cells never on a key; the `KEY_NEVER` list is on an unmerged branch of the access release, so the build adds them there once it merges).

## Acting in other teams

A grant in every team lets the person pick any team in the switcher; each request then acts in that one team and reads only its rows.

One function decides who may act in every team: `may_act_in_every_team(p, access)` in `ops_access`, true when the person's every-team roles hold `access.manage` (a workspace admin, as `is_workspace_admin` at `store/roles.py:782` decides today) or `risk.view` (`access.may(p, "risk", "view", team=ANY_TEAM, from_any_team=True)`). Both callers use it: `acting_teams` (`store/identity.py:217-222`, the token's `team_ids`) through `RoleStore`, and `me.py` (`:88-96`, the switcher) on the rows it already read, in place of `_workspace_admin` at `:112` for the team list. `is_workspace_admin` and the `workspaceAdmin` flag stay as they are for everything else. A copy of the Risk user with another name passes, a copy that lost `risk.view` does not, and Admin passes as today.

A team picked this way is not a member team, and there the person's every-team assignments count only for the cells the role needs. In `Access.scope`, when the request acts in a team the person holds no membership in (`p.roles` has no entry for it) and `may_act_in_every_team` is true only through `risk.view`, the grids are cut to the reach set: `risk.view`, `risk.run`, `risk.edit`, `risk.decide`, `reviews.view`, `knowledge.view` and `audit.view`. A Risk user who also holds Builder in every team can build in member teams, as today, and only read and assess in other teams. A workspace admin is not cut. A decision read with `from_any_team` in a team other than the acting one is unchanged.

| Blast radius | What changes |
|---|---|
| The token's `team_ids` | A person holding `risk.view` in every team lists every active team, as a workspace admin does; the token grows with the number of teams |
| `ops_access` `scope` | The reach-set cut applies only when acting in a non-member team reached through `risk.view`. Nobody reaches a non-member team that way today, so every current check answers the same; F12 holds that |
| Every service | They pick `X-Team-Id` from the token and decide through `can()`, so the cut holds in each without a change in the service |
| kb-service | No change. Platform-service calls it with a service token for the project base |
| platform-service | A `knowledge:create` scope on its service token; the risk routes move to the shared door's rules |
| The team switcher | Lists every team for that person |
| `GET /v1/me/permissions` | Reports the Risk cells in each team the person may pick, and only the reach set in a non-member team |
| Other roles in every team | An every-team Reviewer or Builder without `risk.view` still cannot pick another team; extending that to any role is a separate decision |

## Routes

The twelve routes on `develop` and the eight pull request #650 adds (delete, inventory list and entry, provider options, evidence, assessment submit and read, hand-set level). Each route declares one rule in the central access design's form: people only (API keys are refused by the shared door), then the cell below. The AI Risk flag is checked first. A refusal is 403 `role_required` naming the missing cell (`risk.view`, `risk.run` or `risk.edit`), not `admin_required`. The route's own key branch at `risk_routes.py:53` is deleted, as the central access design's appendix lists.

| Route | Rule |
|---|---|
| `GET /v1/risk/portfolio`, `/subject-options`, `/owner-options`, `/inventory`, `/inventory/{id}`, `/provider-options`, `/business-lines`, `/corpus`, `/projects/{id}/hub`, `/projects/{id}/assessment`, `/assessments/{id}/draft` | people only, `risk.view` |
| `GET /v1/risk/projects/{id}/evidence` | people only, `risk.view` and `audit.view` |
| `POST /v1/risk/projects/{id}/answers`, `POST /v1/risk/answers` | people only, `risk.run`, plus `knowledge.view` as today |
| `POST /v1/risk/projects`, `POST /v1/risk/projects/{id}/assessments` | people only, `risk.edit` |
| `DELETE /v1/risk/projects/{id}`, `POST /v1/risk/business-lines`, `POST /v1/risk/corpus`, `PUT /v1/risk/projects/{id}/risk-level` | people only, `team.manage`, unchanged |

A project is addressed in the acting team: a project of another team answers 404, as today.

## Settings

The role adds no setting. Its cells are the only setting, and a team changes them by copying the role (`access.manage`, in every team). The AI Risk on or off switch, the corpus and the business lines stay on `team.manage`.

## Migration

One migration, on PostgreSQL and SQL Server (`deploy/database/golden/mssql` is regenerated): the `risk` area's cells go to Admin's stored grid (as `0016_builtin_grid_admin_every_cell` did), the Risk user role is added, and every custom role that holds `access.manage` gets `risk.view`, `risk.run` and `risk.edit`, so nobody who reaches the area today loses it. Builder and Viewer gain nothing: `risk` joins both exclusion lists (`catalogue.py:109`, `:156`). The roles page changes with it (row 462, the seeded role count in D68, the grid) and `scripts/tests/test_builtin_roles_match_checks.py`.

## Console

The AI Risk row and the area's pages show for a person holding `risk.view` (`apps/console/src/lib/nav.ts:132-133`, `RiskAreaGate`), and so do the inventory pages from pull request #650. A person without `risk.edit` sees no new project or assess button; a person without `team.manage` sees no delete or set-level button. The project hub's Sources tab (#650 `project-hub-page.tsx:105`, `kb-sources-tab.tsx:225`) hides upload for a person without `knowledge.create`, so a Risk user reads sources and adds none. A Risk-only person sees no Build or Data rows. The Risk-only shell has no mock yet; it is still to be drawn before the console part is built.

## Proposed behaviour

1. A person with the Risk user role assigned in every team (to their company group, on the roles page) and a membership in team A picks team B in the switcher and reads B's portfolio, hubs, inventory and corpus.
2. The same person is refused every change outside risk: 403 on editing an agent, a member's role, a role, a knowledge base or source, deleting a project, adding a business line or creating the corpus.
3. A hand-set level stands: the person cannot change it; an assessment they record keeps it and stores the computed level beside it.
4. Builder and Viewer get 403 on every risk route and hold no risk cell.
5. Risk in one team reaches that team only (403 `team_forbidden` elsewhere).
6. Evidence downloads need `risk.view` and `audit.view`; one audit entry is written.
7. Editing the Risk user's cells in place is refused; a copy saves.
8. A custom role that held `access.manage` still opens the area after the migration; Admin holds every risk cell.
9. A copy of the Risk user with another name, given in every team, picks any team; a copy without `risk.view` does not.
10. The Risk user cannot approve a paused workflow run or a Security review (403).
11. Across every built-in role, the migration changes nothing except Admin gaining the risk cells and the Risk user being added.
12. A person whose sign-in rule gives Viewer in a team and whose group holds Risk keeps both; a sign-in rule naming `risk_user` is refused.
13. A Risk user who also holds Builder in every team edits an agent in a member team (200) and is refused in a team reached only through Risk (403).
14. A role holding only `risk.view` reads (200) and is refused on answers and on assessment submit (403 naming `risk.run` and `risk.edit`).

## Tests, by failure mode

Each is seen red once before the build, and committed alone first.

| # | Failure | Test (layer) | Revert to see it red |
|---|---|---|---|
| F1 | An every-team Risk holder cannot reach a team they are not a member of, or reaches it with more than the reach set | Risk in every team through a group assignment, Viewer membership in A; mint the token; read B's portfolio, hub, inventory and corpus: 200 and B in `team_ids`. Repeat with a copy of the role under another name (200) and a copy without `risk.view` (B absent, 403 `team_forbidden`). Add Builder in every team: editing an agent in B is 403, in A is 200 (api) | `acting_teams` back to admins only; or drop the reach-set cut in `scope` |
| F2 | The role changes what it assesses | The same person creates or edits an agent, changes a member role, edits a role, edits another team knowledge base and adds a source to it, deletes a project, adds a business line, creates the corpus, approves a paused workflow run, decides a Security review; 403 each (api) | Add `agents.edit`, `knowledge.edit` or `reviews.decide` to the role |
| F3 | A Risk user undoes a hand-set level | An admin sets high with a reason; the Risk-only person PUTs a level: 403; submits an assessment: level stays high, computed level recorded beside it (api) | Gate the level route on `risk.edit` |
| F4 | Builder or Viewer gain the area | Both read the portfolio: 403 `role_required` naming `risk.view`; their grids hold no risk cell (api) | Remove `risk` from `_NOT_BUILDERS` |
| F5 | The migration drops today's access | A custom `access.manage` role still reads the portfolio; Admin holds every risk cell; on PostgreSQL and SQL Server (api) | Skip the custom-role step |
| F6 | A one-team grant or a foreign id crosses teams | Risk in A only: B answers 403 `team_forbidden`; a B project id while acting in A answers 404 (api) | Read the team from the record |
| F7 | Evidence without audit access | A copy of Risk without `audit.view` downloads evidence: 403; Risk itself: 200 and one audit entry (api) | Drop `audit.require_view` |
| F8 | The built-in role is edited in place | Editing Risk user cells is refused; a copy saves (api) | Remove Risk user from `FIXED_ROLES` |
| F9 | The whole path through real services | A Risk-only person signs in, switches to B, opens the portfolio and a hub, makes a new project, submits an assessment, downloads evidence; sees new project and assess, no delete or set-level button, and no upload on the Sources tab; at 1440 and 390 (ui, a new use case beside uc-1001 and uc-1005) | Nav back to `access.manage` |
| F10 | The migration changes a role it should not | For each built-in role (Admin, Builder, Reviewer, Viewer, Chat user, Security admin, Owner), compare its grid and `GET /v1/me/permissions` for a person holding it before and after the migration: only Admin gains the risk cells; the Risk user is new, holds exactly the cells in the table above and no `reviews.decide` (api, on PostgreSQL and SQL Server) | Give Builder `risk.view` in the migration |
| F11 | A Viewer sign-in rule hides Risk, or a rule grants it | A sign-in rule gives Viewer in a team and the person's group holds Risk there: membership `viewer`, risk cells 200. A sign-in rule naming `risk_user` is refused 400 (api) | Put `risk_user` into `SIGNIN_ROLES` |
| F12 | A cell short of the route still passes | A copy of the role holding only `risk.view`: reads 200; answers 403 naming `risk.run`; assessment submit 403 naming `risk.edit` (api) | Check `risk.view` on every route |

Twelve tests. The change is large (budget 15): it touches the shared check in `ops_access`, the catalogue, a migration on two databases, twenty routes, platform-service's service token, the token's team list and the console. Each test covers a failure no other test reaches; F12 is the only one that sees a route asking for the wrong one of the four cells.

## Not in this card

| What | Why not |
|---|---|
| Accepting a risk review: a risk kind in the Reviews queue and the console Reviews page, decided with `risk.decide` | The cell ships in the role now with no route behind it, so a copy of the role can hold it; the kind, its route and the page are their own piece of work |
| One list of every team's projects | Needs a named `isolation.tenant_wide` reason (`ops_store` `isolation.py:222`), an exceptions register row, SQL Server, and a choice between every-team only and a union of teams. A risk officer works team by team meanwhile |
| An every-team grant of a role that does not hold `risk.view` letting a person pick any team | A separate decision; only a role holding `risk.view` in every team changes here |
| Fixing Builder, Reviewer and Viewer as built-in roles | Only the Risk user joins `FIXED_ROLES` here |
| Evidence upload by a Risk user | The Sources tab hides upload; a files cell for the role is its own decision |
| A hand-set level by the Risk user | Stays with `team.manage` |
| A project's named owner getting access from being named | Today the owner gets none; this card does not change it |
| A risk officer limited to one business line | A scope inside a team; the grid scopes are `all` and `own` only |
| An audit entry for each read by a risk officer | A separate setting for the audit log |
