# A builder edits an operation's input, access and approval policy

Status: current. Id: `uc-090`. Service: `console`. Layers: ui.

In one run, signed in as the seeded people: a builder changes what an agent may send to an operation, its
access and its step-up, sees which secrets it reads, and every change is staged as major or minor by what it changes
for the agent; a change that only makes a tool ask more (a second approver) applies at once. The design is [tool lifecycle](../../architecture/tool-lifecycle.md).

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL :5477 | `make db-up` |
| platform-service's dev seed | James Richardson (builder) on Operations, Nadia Petrov (approver) and Sam Adeyemi (admin) on Security; password `northfield-demo` |
| A published module with a read and a write | set up through the API: Sam lists `rates.bank.test`, James creates the module with `get_rate` (header `X-Partner-Token: {{RATES_KEY_…}}`) and `place_fx_hold`, Nadia approves its review |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | James opens Tools | the module's row says "1 secret not set", linking to Data > Secrets |
| 2 | He opens `get_rate` | the Secrets section names the key as not set, linking to `/data/secrets?tab=secrets` |
| 3 | He adds an integer field with the default "ten" and stages | 422; "the default must be of type integer" shows on that field |
| 4 | He makes it an optional string `tier` with allowed values `retail, wholesale`, no default, and stages | staged as a minor schema change; the allowed values reach tools-service (a default would be major: it is sent for the agent on reads) |
| 5 | He adds a required field `branch` and stages, then opens Publish version | staged as major ("branch added (required)"); the dialog asks "Publish a major version?" |
| 6 | He turns on the write's step-up, and makes the read a write | both staged; the access change is major; nobody has answered for the new write, so its requiresApproval reads not set (null), not false |
| 7 | Sam sets the secret; James reopens the read and the list | the sheet says Set; the list no longer warns |
| 8 | On the write, with its step-up still staged, he sets Approvals per call to Two different people and saves, then back to One person | first: applies at once, the tool asks a reviewer, no staged change for the approvers or the approval mode, toast "Saved place_fx_hold_…" with "Applies now. Agents ask before it runs on their next call." and no "Publish a version"; then (the workspace has several people, so Security's step applies): a staged change on field approvers with 1 staged, toast "Staged changes to place_fx_hold_…" with "Security reviews this before it applies." |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| ui | `console/scripts/test-uc-090-ui.mjs` | passing |

## Non-vacuous check

Steps 3 to 6 read tools-service's answer to the console's PATCH, so a sheet that only redraws its own state fails
them; step 1 and 7 read the list tools-service serves. Step 8 reads the toast and the PATCH answer together, so a toast fixed to one wording fails one of its two saves.
