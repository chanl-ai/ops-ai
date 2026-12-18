# A built-in Risk role

Status: proposed design. Nothing here is built. The roles page ([roles and permissions](../../architecture/roles-and-permissions.md)) changes with the build, not before.

## The problem

A bank's second line (the risk function that checks what the business builds) needs to see every team's AI projects, record its own assessment of each, and take the evidence away. Today it can only do that as an Admin, and an Admin can also change the agents, workflows, members and roles it is supposed to be judging. A risk officer who can edit what they assess is not independent, and a bank's examiner will say so.

## Today

| What | Where | Effect |
|---|---|---|
| Every risk route asks for `access.manage` in the acting team | `services/platform-service/src/ops_platform/api/risk_routes.py:80` | Only Admin holds it. Builder, Reviewer and Viewer get 403 `admin_required` |
| The area has no cell of its own | `docs/architecture/roles-and-permissions.md:462` | A risk officer has to be made an Admin, which also grants every change cell in the team |
| The portfolio reads one team | `risk_routes.py:121` | A risk officer in `*` can act in any team, one at a time; there is no list across teams |
| The audit log needs `audit.view` | `catalogue.py:156-166` (a Builder holds every area not in `_NOT_BUILDERS`, audit included), roles page grid | Held by Admin and Builder only; a Viewer or Reviewer cannot read it |
| A project's named owner gets no access from being named | roles page row 462 | The owner of a project cannot open its risk record unless they are an Admin |
| A custom role holding `access.manage` reaches the area | same gate | The change below must keep that working |

## How others do it

| Product | What it ships | What we take |
|---|---|---|
| IBM watsonx.governance | Role templates for model owner, model risk management and model validation ([reference](https://www.ibm.com/docs/en/SSLSRPV_latest/svc-watsonxgov/wxgov_reference.html)) | A risk role is a template with its own cells, separate from the owner's and the builder's |
| ServiceNow AI Control Tower | Six roles, among them AI steward, AI asset owner and risk and compliance user ([roles](https://www.servicenow.com/docs/r/intelligent-experiences/aict-exploring.html)) | The risk user reads and assesses; the asset owner is a different role |

Both are cited from the AI Risk rival review of 2026-12-18. That review did not record whether either lets the risk role change the assets it assesses; the independence rule below is ours.

## Decisions

| # | Question | Recommendation | What it costs |
|---|---|---|---|
| 1 | Where do the rights live? | A new area, `risk`, with its own cells, and a seeded role **Risk** that holds them. Not a reuse of `audit` or `access` cells | Several places change together (the areas list, the two exclusion lists, the seeded role, a migration, the roles page and its generated grid); a reused cell would hand risk rights to every Builder |
| 2 | What may the role change? | Only risk records: `risk.edit`. It holds no create, edit, publish, delete, run, decide or manage cell on agents, workflows, skills, tools, knowledge, members or access | A risk officer cannot fix a typo in an agent; they tell its owner. This is what makes the assessment independent |
| 3 | How does it see every team? | Given as a grant in every team (`*`), the way a workspace admin is, on top of a Viewer membership. A group from the identity provider may carry it (it holds no privileged cell) | The person needs one membership to sign in, then one grant. No change to the membership role column |
| 4 | One list across teams? | Yes, in a second slice: `GET /v1/risk/portfolio?scope=workspace` returns every team's projects joined with the team name, for a person holding `risk.view` in `*`. The first slice already works one team at a time through the team switcher | One more read in the store; the per-team portfolio stays as it is. The console joins nothing |
| 5 | Existing workspaces | A migration adds the Risk role, gives Admin the new cells (as `0016_builtin_grid_admin_every_cell` did) and gives every custom role that holds `access.manage` the three project cells, so nobody who reaches the area today loses it | One migration; Builder and Viewer gain nothing |
| 6 | Refusal code | Keep 403 `admin_required` | A new code would be a contract change for the SDK and the console |

## The role

Risk (`risk`): "Reads every project and its evidence and records risk assessments; changes nothing else." Editable and resettable like the other seeded roles.

| Area | Cells | Why |
|---|---|---|
| risk | view, edit | Read the portfolio, a project's hub, the inventory and Ask; record an assessment and set a level with a reason |
| audit | view | Read and export the audit log; the account's own audit entries already need `audit.view` in `*` (roles page row 469) |
| activity | view | The tool-call log, held by Reviewer for the same reason |
| every area Viewer reads | view | The agents, workflows, knowledge and evals a project points at, so an assessment can be checked against the real thing |

The remaining cells of the new area (create, publish, delete, run, decide, manage) belong to Admin only. `risk.create` makes a project; `risk.decide` is held back for sign-off when stored assessments land.

| Route | Cell now | Cell after |
|---|---|---|
| `GET /v1/risk/portfolio`, project hub, owner options, assessment draft, corpus read | `access.manage` | `risk.view` |
| `POST /v1/risk/projects/{id}/answers`, `POST /v1/risk/answers` (an Ask is a read, asked as the person) | `access.manage` | `risk.view`, plus `knowledge.view` as today |
| `POST /v1/risk/projects` | `access.manage` | `risk.create`, plus `knowledge.create` as today |
| Corpus create, business lines | `access.manage`, then `team.manage` | `risk.view`, then `team.manage` as today |

API keys stay refused (401 `person_sign_in_required`). A project is addressed by its id and its team is read from the record, so `risk.edit` is checked in the project's team and a `*` grant reaches every one.

## Proposed behaviour

1. A person holding only Risk in `*` opens `/risk` in any team and sees that team's portfolio, hub and inventory, and records an assessment.
2. The same person is refused every change outside risk: 403 on creating or editing an agent, a workflow, a member or a role.
3. Risk held in one team reaches that team only; another team answers 403 `team_forbidden`.
4. A Builder or Viewer is refused the area as today, because `risk` is left out of `_READS` and `_NOT_BUILDERS` (`catalogue.py:109`, `:156`).
5. An Admin is unchanged: the every-cell grid includes the new cells.
6. A custom role with `access.manage` before the migration still opens the area after it.
7. A group given Risk in `*` is accepted (`POST /v1/roles/{id}/holders`, not refused as privileged).
8. The Roles page lists six seeded roles; the new workspace seed has Risk with the cells above; `make python-verify` passes with the regenerated grid.
9. Second slice: a person with `risk.view` in `*` gets one portfolio of every team's projects, each row naming its team; a person holding it in one team gets that team's rows only.
10. The console shows the AI Risk row to anyone holding `risk.view`, at 1440 and 390 wide.

## Tests, by failure mode

| # | Failure | Test (layer) | Revert to see it red |
|---|---|---|---|
| 1 | A Risk-only person cannot read another team's portfolio | Read a second team's portfolio as a `*` grant of Risk; expect 200 (api) | Gate back to `access.manage` |
| 2 | The role can change what it assesses | Create and edit an agent, change a member's role as the same person; expect 403 each (api) | Add `agents.edit` to the role |
| 3 | Builder or Viewer gain the area when `risk` joins the areas list | Builder and Viewer grids hold no `risk` cell; a Builder reading the portfolio gets 403 (catalogue, api) | Remove `risk` from `_NOT_BUILDERS` |
| 4 | A custom `access.manage` role loses the area | Migrate a database holding one; it still reads the portfolio (migration) | Skip the custom-role step |
| 5 | A one-team grant reaches another team | Read a second team's portfolio on a one-team grant; expect 403 `team_forbidden` (api) | Store the grant as `*` |
| 6 | An identity-provider group cannot carry the role | Assign Risk to a group; expect 200 (api) | Add a risk cell to `PRIVILEGED` |
| 7 | Evidence is unreachable | A Risk-only person reads the audit log in `*`; an API key is refused (api) | Drop `audit.view` from the role |
| 8 | The cross-team list leaks or double-counts | Two teams, three projects: a `*` holder sees three rows with team names, a one-team holder sees its own (api, second slice) | Return the acting team only |
| 9 | The console hides the area from the role | Sign in as the Risk-only person, open `/risk` at 1440 and 390 (ui) | Offer the row on `access.manage` |

Nine tests, over the budget of five for a small change and inside the ten for a medium one, because the change touches the catalogue, a migration, twelve routes and the console. Tests 1 to 7 belong to the first slice, 8 to the second, 9 to both.

## Not in this card

| What | Why not |
|---|---|
| Stored assessments, levels set by answers | Open pull request; the role holds `risk.edit` now and the routes check it as they land |
| Audit export and the evidence bundle | The export is in an open pull request and the bundle is not started; the role holds the cells that will gate them |
| `risk.decide` sign-off | Needs stored assessments to decide on |
| A risk officer limited to one business line | A scope inside a team; the grid scopes are `all` and `own` only |
| An audit entry for each read by a risk officer | A separate setting for the audit log, not for the role |
