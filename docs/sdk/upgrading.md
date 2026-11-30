# Upgrading

Status: current. The Python snippets on this page run in the SDK's own tests.

If you run Ops AI, or call its API, SDKs or command line from your own code, this page lists what to do for each
release from 1.0.0 to 1.2.2. Most releases need nothing from you. The ones that do are marked in the tables, with who
is affected and what to change. What each release adds is in the [changelog](changelog.md).

## Upgrade a release

<!-- site: steps -->
1. **Back up.** Follow [Back up and restore](../deploy/backup-and-restore.md).
2. **Read each section from your version to the one you move to.** Below, the newest release comes first.
3. **Upgrade the install.** [Upgrade to a new release](../deploy/upgrade.md) has the script, the DBA path and the rollback.
4. **Upgrade your code.** Install the same version of the Python or TypeScript SDK, then make the changes your sections list.

## Upgrade to 1.2.2

Before you upgrade, write down each account's model connections and aliases. The upgrade deletes all of them, and you make them again afterwards.

| Who | What changes | What to do |
|---|---|---|
| Admins of every account | The upgrade deletes every model connection and every alias. Provider keys stay. Calls that name an alias go to the install's shared alias of the same name where there is one | Make the connections and aliases again in Models, and check each agent's model |
| Admins of every account | Account admins, not only the workspace owner, make and re-point their account's own aliases | Nothing |
| Team admins | Only Admin, or a custom role given the Team settings permission, changes a team's default agent. Builders lose it, and every Admin role gets the permission | Give the permission to a custom role that needs it |
| DBAs | An upgrade from 1.1 or older now completes with scripts run by a login that owns the tables but is not a superuser. Two steps create roles, so `upgrade-roles.sql` still needs a superuser, and the schema job needs one unless those roles exist | Run `upgrade-roles.sql` as a superuser first |
| Code that makes aliases | A version's `inputPerMillion` and `outputPerMillion` go together or not at all. With neither, the model catalog's price applies. A model the catalog does not price is refused with 422 `price_required`, where an unpriced alias used to let every budget pass | Send both prices or neither |
| Scripts that use a service token | The tools service's sign-in check, fence and abandon routes are refused with 403 `scope_required` without the `tools:view` scope | Add the scope to the token |

## Upgrade to 1.2.1

| Who | What changes | What to do |
|---|---|---|
| People who start workflows | A review step in a workflow you started waits in Human Tasks for your Approve click. | Approve from Human Tasks, or plan for the wait in scheduled work |

## Upgrade to 1.2.0

| Who | What changes | What to do |
|---|---|---|
| Code that saves a schedule | A schedule with a field its kind does not have, such as `at` for `time`, is refused with an error that names the field and the ones allowed. Before, it saved with the default time | Use the field names the kind lists |
| Code that connects models | A connection whose address is not a web address is refused. Adding one with `secrets` for a key another connection already signs in with is refused with 409 `key_ref_in_use` | Use a web address and a key name no other connection uses |
| Admins | In 1.2.0 only the workspace owner makes or re-points model aliases. 1.2.2 returns this to account admins | Move to 1.2.2 if your account admins need it |

## Upgrade to 1.1.1

| Who | What changes | What to do |
|---|---|---|
| People who create API keys | The form offers Read and Write, the two scopes a key is checked against. Read looks things up. Write also starts runs and changes records | Pick the scope the key needs |
| Scripts that read run pages or result downloads | Values named as an SSN, an account, a card or a tax ID, such as an SSN's last four, are masked there and in logs. In Human Tasks, people who may decide a task still see the real values | Read the real values from the source system |

## Upgrade to 1.1.0

| Who | What changes | What to do |
|---|---|---|
| Team admins | People decide their own requests where their role lets them, and an admin always may | To require someone else, turn on the two-person rule under Approvals, Advanced |
| Team admins | An app set to Each person signs in cannot be called by a run no person started, such as a schedule. The team login is no longer a backup | Set the app to Everyone uses the team's login, or have a person start the run |
| Workspaces that sign in through a company provider | The members list marks a member who has no linked sign-in and no password | Send that member a new invite |
| Code that calls list routes | `GET /v1/teams`, `GET /v1/templates` and `GET /v1/me/memories` answer a page, where they answered one array | Follow `pagination.hasNext`, or ask with `ids` or `search` |
| Code that looks up names | `GET /v1/team-names` needs `ids` and `GET /v1/people-names` needs `emails`, each with 1 to 1000 values. Before, they answered every team or person | Ask for the ones your page shows |
| Code that reads runs and workflows | Reading runs, run events and workflows needs the `workflows.view` permission where a request acts for a person. A Chat user or a Security admin gets 403 `forbidden`. API keys are unchanged | Give the role the `workflows.view` permission |
| Code that saves agents, skills or workflows | A save names the copy it was made on. Another save in between is refused with 409 `stale_base`. Python `agents.update(id, fields)` reads first and sends it for you | Send the `version` and `digest` you read, and on a 409 read again and repeat |
| Code that saves a workflow from the editor's copy | The route that made a version from the editor's copy is gone. The editor saves a working copy, and a publish makes the next version | Save the working copy, then publish naming its `baseVersion` and `baseDigest` |
| Code that starts runs | A run's input is held to its trigger's schema, whichever way it starts. A value of the wrong type or a missing required field is refused, and a number typed as text is read as the number | Send values of the declared type |
| Code that discovers tools | `POST /v1/tool-modules/discover` no longer answers the operations | Read them a page at a time from the discovery's operations route |
| Code that creates skills | An `ownerTeam` that is not a team you may create skills in is refused with 400 `unknown_owner_team` | Send a team id from `ownerTeams`, or leave it out |

## Upgrade to 1.0.0

A script that read 200 agents in one call now gets 50 and no error, so a comparison with another system quietly drops
three quarters of the rows. Version 1.0.0 of both SDKs and the opsai command line follows API changes with no old-name
fallback, and four patterns cover almost every caller. The full list, route by route, is in the
[changelog](changelog.md#sdk-and-api-changes-in-100).

### Move your code over

<!-- site: steps -->
1. **Upgrade the package.** Install the 1.0.0 `ops-ai` Python package or `@chanl-ai/ops-ai` for TypeScript, as the SDK pages show.
2. **Page through every list.** Use the nouns, such as `ops.agents.list()`, or follow `pagination.hasNext` yourself.
3. **Send only declared fields.** A request body with a field the route does not name is refused.
4. **Branch on the error class or `code`.** Every refusal now has one format.

If you skip the list step, nothing fails. The script keeps running on the first 50 rows, so check it against a count in the console.

### Lists return pages of 50

Every list route answers `{data, pagination, facets}`, where `facets` counts rows per filter value. The default page is 20 rows and the largest is 50, and a larger
`pageSize` is answered at 50.

<!-- site: before-after caption="Reading a list of 120 agents before 1.0.0 and after, when a caller that does not page loses rows silently" -->
- **Before 1.0.0**: One call with `pageSize` 200 returned every row.
  - A caller that asked for 100 or 200 rows got them
  - No paging code was needed
- **From 1.0.0**: The same call answers 50 rows and no error.
  - Rows 51 to 120 are never seen
  - Follow `pagination.hasNext`, or use the nouns, which follow every page for you (`ops.agents.list()`, `ops.apps.list()`)

Python:

```python
# before: a page of up to 200 rows. The API now answers 50, so rows past the first 50 are never seen
rows = ops.raw.agents.agents_list_agents(page_size=200)["data"]

# after: the noun follows every page at 50 rows a page
rows = list(ops.agents.list(search="support"))

# after, with a generated call: follow hasNext yourself
rows, page = [], 1
while True:
    answer = ops.raw.agents.agents_list_agents(page=page, page_size=50, search="support")
    rows += answer["data"]
    if not answer["pagination"]["hasNext"]:
        break
    page += 1
```

TypeScript:

```ts
// after: the noun is an async iterator over every page
const rows = [];
for await (const agent of ops.agents.list({ search: 'support' })) rows.push(agent);
```

A list that pages by cursor (`GET /v1/tools/options`) answers `nextCursor`; `ops.agents.tool_options()` follows it.

### Request bodies are closed

Request bodies are typed and closed. If you send a field the route does not declare, the request is refused with 400 `validation_failed`, where before the field was
ignored. Send only the declared fields. The SDK nouns already do this for you.

```python
# before: the extra field was dropped by the API
ops.raw.agents.batches_start_batch(workflow_id, {"fileId": file_id, "note": "nightly"})

# after
ops.workflows.start_batch(workflow_id, file_id, mode="test")
```

### Errors have one format

Every refusal answers `{success: false, error: {code, message, status, requestId, kind, retryable, details}}` with a
status that matches the code. The SDK turns it into one class per status (`BadRequest`, `NotFound`, `Conflict`, ...). Branch on the class or on `code`. A 500 that used to stand for a missing team or an unscanned file is now a 400 or 409 with its own code.

```python
# before: a 500 when the page was built from an uploaded file that had not been scanned yet
# after
from ops_ai import Conflict

try:
    ops.knowledge.add_page(kb_id, "Title", "text")
except Conflict as refused:
    if refused.code == "file_not_ready":
        print("the file is still being scanned; send the page again shortly")
    else:
        raise
```
