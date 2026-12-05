# Upgrading

Status: current. The Python snippets on this page run in the SDK's own tests.

Each release section lists the version you upgrade from, the required actions, the upgrade steps and deprecations.
What each release adds is in the [changelog](changelog.md).

## Upgrade a release

<!-- site: steps -->
1. **Back up.** Follow [Back up and restore](../deploy/backup-and-restore.md).
2. **Upgrade the install.** Follow [Upgrade to a new release](../deploy/upgrade.md): the script, or your DBA's scripts.
3. **Install the same SDK version.** Python `ops-ai` or TypeScript `@chanl-ai/ops-ai`.
4. **Make the required actions** for each release between yours and the new one.

## Upgrade to 1.3.0

Upgrade from 1.0.0 or later.

**Required actions**

- Install owners: set `OPS_SESSION_TOKEN_KEY` in the settings file before you start the new images. The agents service and its worker refuse to start without it, and the error names it. Run `generate_keys.py` to make a new set of keys, copy only the `OPS_SESSION_TOKEN_KEY` line into your settings file, and keep every key you already have ([New keys in a release](../deploy/upgrade.md#new-keys-in-a-release)).
- Install owners: export model-call and budget history first if you need it. The upgrade deletes it, and the model gateway records model calls and budgets from this release on ([Upgrading to the agents v2 release](../deploy/upgrade.md#upgrading-to-the-agents-v2-release)).
- API callers: read a conversation's messages and settings with every field present. An empty field is `null` and is no longer left out.

**Optional**

- Install owners: add `agents_v2` to `OPS_FLAGS` if a workflow's agent step should run its agent's own loop, so that a plan review pauses the step. Without the flag, workflow agent steps run as before.

**Upgrade steps**: [the steps above](#upgrade-a-release).

**Deprecations**: none.

## Upgrade to 1.2.2

Upgrade from 1.0.0 or later.

**Required actions**

- Admins: make the model connections and aliases again in Models, because the upgrade deletes all of them. Provider keys stay. Calls that name an alias go to the install's shared alias of the same name where there is one. Check each agent's model.
- Team admins: give the Team settings permission to a custom role that changes the team's default agent. Builders lose it, and every Admin role gets it.
- DBAs: run `upgrade-roles.sql` as a superuser first. Two steps create roles, and the schema job needs a superuser unless those roles exist.
- API callers: send both `inputPerMillion` and `outputPerMillion` on an alias version, or neither. With neither, the model catalog's price applies, and a model it does not price is refused with 422 `price_required`.
- Service token holders: add the `tools:view` scope for the sign-in check, fence and abandon routes. Without it they are refused with 403 `scope_required`.

**Upgrade steps**: [the steps above](#upgrade-a-release).

**Deprecations**: none.

## Upgrade to 1.2.1

Upgrade from 1.0.0 or later.

**Required actions**

- People who start workflows: approve a review step from Human Tasks. A review step in a workflow you started waits for your Approve click.

**Upgrade steps**: [the steps above](#upgrade-a-release).

**Deprecations**: none.

## Upgrade to 1.2.0

Upgrade from 1.0.0 or later.

**Required actions**

- API callers: use the field names a schedule's kind lists. A field the kind does not have is refused with an error naming the field.
- API callers: use a web address for a model connection, and a key name no other connection uses. A key another connection signs in with is refused with 409 `key_ref_in_use`.
- Admins: from 1.2.0 only the workspace owner makes or re-points model aliases. Move to 1.2.2 to give this back to account admins.

**Upgrade steps**: [the steps above](#upgrade-a-release).

**Deprecations**: none.

## Upgrade to 1.1.1

Upgrade from 1.0.0 or later.

**Required actions**

- API key creators: pick Read to look things up, or Write to also start runs and change records.
- Script owners: read values named as an SSN, an account, a card or a tax ID from the source system. They are masked on run pages, in results downloads and in logs. People who may decide a Human Task still see the real values there.

**Upgrade steps**: [the steps above](#upgrade-a-release).

**Deprecations**: none.

## Upgrade to 1.1.0

Upgrade from 1.0.0 or later.

**Required actions**

- Team admins: turn on the two-person rule under Approvals, Advanced to require someone else to decide. People now decide their own requests where their role lets them.
- Team admins: set an app to Everyone uses the team's login for scheduled work, or have a person start the run. A run no person started cannot call an app set to Each person signs in, and the team login is no longer a backup. `person_or_team` and `teamBackup: true` are refused.
- Admins of workspaces that sign in through a company provider: send a new invite to each member the members list marks as having no linked sign-in and no password.
- API callers: follow `pagination.hasNext` on `GET /v1/teams`, `GET /v1/templates` and `GET /v1/me/memories`.
- API callers: send `ids` to `GET /v1/team-names` and `emails` to `GET /v1/people-names`, 1 to 1000 values each.
- API callers: give the role the `workflows.view` permission to read runs, run events and workflows. A Chat user or a Security admin is refused with 403 `forbidden`. API keys are unchanged.
- API callers: send the `version` and `digest` you read when you save an agent, skill or workflow. On a 409 `stale_base`, read again and repeat. Python `agents.update(id, fields)` does this for you.
- API callers: save the workflow's working copy, then publish naming its `baseVersion` and `baseDigest`. The route that made a version from the editor's copy is removed.
- API callers: send run inputs of the declared type. A number typed as text is read as the number.
- API callers: read a tool discovery's operations a page at a time from its operations route.
- API callers: send an `ownerTeam` from `ownerTeams`, or leave it out. Any other value is refused with 400 `unknown_owner_team`.

**Upgrade steps**: [the steps above](#upgrade-a-release).

**Deprecations**: none.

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
rows = ops.raw.agents.agents_list(page_size=200)["data"]

# after: the noun follows every page at 50 rows a page
rows = list(ops.agents.list(search="support"))

# after, with a generated call: follow hasNext yourself
rows, page = [], 1
while True:
    answer = ops.raw.agents.agents_list(page=page, page_size=50, search="support")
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
