# A reviewer decides a Human Task beside a fixed decision panel

Status: current. Id: `uc-460`. Service: `console` with `agents-service`. Layers: api, ui.

Human Tasks is one page: the queue grouped by case on the left, the open task's evidence beside a decision panel whose
header and Decide stay in view. The service orders and names the cases (`GET /reviews?group=case`) and says which
task is next (`GET /reviews/{review_id}/place?group=case`). Every view as a table, with bulk decisions and export, is
All tasks (`/reviews/all`).

## Preconditions

| Needs | How |
|---|---|
| The demo stack with a worker | `withUiStack(..., { platform: true, demo: true })`, `stack.startWorker` |
| James (builder) and Maya (approver), password `northfield-demo` | The platform seed |
| Three disputes waiting: Marcus Bell's and Jordan Whitfield's on one case, Priya Natarajan's on its own with options (customers of the fake bank) | The script saves the demo's card dispute twice (one copy offers options) and adds Jordan's run to Marcus's case |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 0 | List open Human Tasks grouped by case | Marcus, Jordan, Priya: by deadline alone Priya would sit between the other two |
| 1 | Maya opens Human Tasks | The queue in that order under case titles, a task open beside it |
| 2 | Scroll the decision panel | Approve stays at the same place, inside the window |
| 3 | Approve Marcus's task | Confirm it's you when the task asks; the run moves on; Jordan's task (same case) opens |
| 4 | Open Priya's task, choose Decline, give a reason, decide | Each option shown as a choice; Decide changes to the chosen option's name; the run moves on |
| 5 | Open More on Jordan's task; open a write approval that is already hers | More offers Assign to me and Open case, and no Reassign; the write approval has nothing for the menu, so none is drawn |
| 6 | Open `/reviews/{id}`, then a decided task's `?review=` | Redirected to the queue; the decided task reads "Decided by …" |
| 7 | Open All tasks | The table with its views |
| 8 | Open the sidebar on Human Tasks, then open Cases | The sidebar stays open: it starts folded and keeps her own choice |
| 9 | Throughout | No page error; no sideways scroll at 375 px |
| 10 | ui: Maya searches the list for Jordan, then for nobody | Only Jordan's task is listed, asked of the server; then No task matches |
| 11 | ui: Rohan, a viewer, opens Jordan's task | The task shows with no More menu and no page error |
| 12 | ui: Maya opens Jordan's workflow task, then a publish request; she chooses Return, cancels, chooses it again, gives a reason and returns it | No Return on the workflow task; on the publish request Approve and Reject sit in the pinned bar, Return opens the reason box with Return and Cancel, Cancel leaves it pending, and the second try returns it |
| 13 | ui: at 390 px Maya opens Jordan's task from its row, tabs through it and closes it | Focus stays inside the task; closing it puts focus back on the row |
| 14 | api: James opens a write approval through the tasks API; Maya reads it | The step in words (`actionLabel`), `approvalsNeeded`, `viewerApproved` false; `canDecide` and `canAssign` true, `canReassign` and `canReturn` false |
| 15 | api: Rohan, a viewer, reads it and tries to assign it | Every right false; the assign route refuses him (403) |
| 16 | api: Maya assigns it to herself | The task and its list row offer Reassign, not Assign |
| 17 | api: Maya searches | The server finds it by its words and lists nothing for a search that matches nothing |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `console/scripts/test-uc-460-api.py` | passing |
| ui | `console/scripts/test-uc-460-ui.mjs` | passing |
