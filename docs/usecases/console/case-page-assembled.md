# A case page says what it is about, what it waits on and what is next

Status: current. Id: `uc-256`. Service: `console`. Layers: ui.

A case is opened by a workflow and then waits on people. Its page reads one assembled call (`GET /v1/cases/{id}`) and shows the case's header, what is left on it, its fields in the case type's order,
the action its Human Task carries, its linked records and its activity. The page joins nothing in the browser.

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL :5477 and the demo seed | `make db-up`; the use-case stack seeds itself |
| tools-service with the demo bank | started by the script: without the waive tool the workflow may not go live |
| files-service | started by the script: an email's text is kept in Files |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | James saves and publishes a fee-dispute workflow (open a `complaint` case, ask a person to approve waiving the fee, then call the waive tool) and starts a run for each of two customers. He saves a second one that an email starts, and sends it a test email from each of two customers | All four runs wait on their Human Task, each with a case of its own |
| 2 | Priya, who runs Operations, opens the case | The header shows the subject, status, priority, owner, team and one timer; What's left names who the case waits on; About lists the fields in the complaint type's order with the amount as the server formatted it; one case request feeds the page and no reviews, runs or files list is read |
| 3 | She reads what it waits on and what is drafted | What's left lists the task, linking to it; Drafted actions lists the waive call as waiting on its task |
| 4 | She reads the rail and the activity | Linked records list the run; Details names the workflow; the activity reads in sentences with names |
| 5 | She follows All runs on the case of each customer | Activity lists the run of that case alone, and names the case above the list |
| 6 | She follows All emails on each case an email opened, then the email itself on one of them | Activity lists the email of that case alone, and names the case |
| 7 | She clears the kind, chooses a status, then Show all. She does the same from a workflow's link that sets a kind and a status | The list keeps to the case while its kind and status change; Show all lists everything the team did, with no filter left, both times |
| 8 | She approves the task where its link opens it and returns to the case | Nothing is left on the case; the drafted action reads Approved |
| 9 | Nadia, who is in another team, opens the address of All runs | She gets the not-found answer the API gives; nothing on the page names the case or its customer |
| 10 | Priya closes one case, then follows the customer's name or All cases for this customer on three cases, and resets the list | Cases lists that customer's cases alone, the closed one too, and names the customer beside the filters; Reset shows every customer's open cases |
| 11 | She opens the page at 400px | Nothing scrolls sideways |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| ui | `console/scripts/test-uc-256-ui.mjs` | passing |
