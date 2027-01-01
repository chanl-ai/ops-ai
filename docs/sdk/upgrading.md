# Upgrading

Status: current. The Python snippets under Upgrade to 1.0.0 run in the SDK's own tests.

Each release section lists the version you upgrade from, the required actions, the upgrade steps and deprecations.
What each release adds is in the [changelog](changelog.md).

## Upgrade a release

<!-- site: steps -->
1. **Back up.** Follow [Back up and restore](../deploy/backup-and-restore.md).
2. **Upgrade the install.** Follow [Upgrade to a new release](../deploy/upgrade.md): the script, or your DBA's scripts.
3. **Install the same SDK version.** Python `ops-ai` or TypeScript `@chanl-ai/ops-ai`.
4. **Make the required actions** for each release between yours and the new one.

## Upgrade to 2.0.0

Upgrade from 1.0.0 or later. This is the next major version and is not released yet. The steps apply when you move the SDKs to it.

A script that builds `OpsAI()` and counts on `OPS_API_KEY` in the environment, or on the sign-in `opsai login` saved, stops with `MissingCredential`. In 1.x the client filled in the address and the credential from `OPS_*` variables and the saved sign-in whenever you left them out, so a script could act as a person or a key you did not mean. From 2.0.0 both SDKs use only what you pass, and read the saved sign-in only when you ask for it. The full guides are [Python](python.md#connect-to-your-install) and [TypeScript](typescript.md#connect-to-your-install).

**Required actions**

- SDK callers: pass the credential and the address to the client, or ask for the saved sign-in with `OpsAI.from_login()` in Python or `OpsAI.fromLogin()` in TypeScript. `OpsAI()` and `new OpsAI()` raise `MissingCredential`.
- SDK callers that kept the key in the environment: read it yourself and pass it. No SDK reads `OPS_BASE_URL`, `OPS_API_KEY`, `OPS_TOKEN`, `OPS_TEAM` or `OPS_PROFILE` to build a client. `OPS_CONFIG` still says where the sign-in file is.
- SDK callers whose address holds a user name or a password, as in `https://name:password@...`: both clients and `opsai` now refuse it, as they do an address that cannot be read. Take the login out of the address and pass the key as `api_key=` in Python, `apiKey` in TypeScript or `OPS_API_KEY` for `opsai`.
- SDK callers that named a profile: use `OpsAI.from_login("name")` or `OpsAI.fromLogin('name')`. The `profile` argument is gone from both constructors.
- Scripts that read the output of `opsai agents list`, `opsai workflows types` or `opsai people me`: add `--json`. Without it the three print short lines for people; with it the JSON is the same as before.
- TypeScript callers that give a client a person's token and an API key: calls now act as the person, as they already do in Python.
- SDK callers that read a channel's counts: use `traffic24h`, `errors24h` and `activity7d`, the names the API sends. Use `traffic24h` and `errors24h` on the places an agent or a workflow is live too (`GET /v1/agents/{agent_id}/live`, `GET /v1/workflows/{workflow_id}/live`). The generated types no longer name `traffic24H`, `errors24H` and `activity7D`.
- Local dev stacks whose saved profile holds only an address and a team, with no key or token: `from_login` and `fromLogin` raise `MissingCredential`. Add `"anonymous": true` to that profile in the sign-in file. An anonymous profile works only when every address it reaches is `127.0.0.1`, `localhost` or `::1`.
- Code that called a route needing no credential (sign-in) through a client built with empty strings: use `OpsAI.anonymous(base_url)` in Python or `OpsAI.anonymous(baseUrl)` in TypeScript. It sends no credential and no team.
- API callers that search a knowledge base (`POST /v1/knowledge-bases/search` and `POST /v1/knowledge-bases/{id}/query`): leave `settings`, `overrides`, `runtime` and `runAsId` out of the request. They never had an effect; a request that gives one a value is now refused with a 400, `unsupported_field`.
- People whose assistant searches knowledge through an MCP link: make the link again and choose its knowledge bases. A link made before 2.0.0 names none, so its searches find nothing.
- Admins of teams where people approve their own requests: tick **Approve own requests** for their role on the Roles page. The upgrade clears it from every role but Admin. It replaces the two-person switch, and saving the old `requesterMayDecide` policy is refused with a 409, `policy_retired`.
- API callers that read AI Risk projects: accept a null `residual`, which an unrated project has, in `GET /v1/risk/portfolio` and `GET /v1/risk/projects/{id}/hub`.
- People who hand out tasks in the console: Tasks and Reviews offer **Assign to me** only. To give a task to someone else, send `assignee` through the API.

**Upgrade steps**: [the steps above](#upgrade-a-release).

**Deprecations**: none. The old forms are removed.

<!-- site: before-after caption="Building a client with no credential before 2.0.0 and from it, when a script acts as whoever the environment names" -->
- **Before 2.0.0**: `OpsAI()` found a key, an address and a team on its own.
  - It read `OPS_BASE_URL`, `OPS_API_KEY`, `OPS_TEAM` and, in Python, `OPS_TOKEN`, then the saved sign-in
  - A script on a machine where someone had run `opsai login` acted as that person
- **From 2.0.0**: `OpsAI()` raises `MissingCredential`.
  - The client uses the key, token and address you pass
  - It reads the saved sign-in only through `from_login` or `fromLogin`

The `opsai` command line is unchanged. It still reads `OPS_API_KEY`, `OPS_TOKEN`, `OPS_BASE_URL`, `OPS_TEAM` and `OPS_PROFILE`, falls back to the saved sign-in, and passes what it finds to the client as arguments.

### Pass the credential and the address

Python:

```python
# 1.x: the key and address came from OPS_API_KEY and OPS_BASE_URL, or from the saved sign-in
ops = OpsAI()

# 2.0: read them yourself and pass them
ops = OpsAI(api_key=os.environ["OPS_API_KEY"], base_url=os.environ["OPS_BASE_URL"])

# 2.0: or ask for the sign-in that `opsai login` saved
ops = OpsAI.from_login()
```

TypeScript:

```ts
// 1.x: the key and address came from OPS_API_KEY and OPS_BASE_URL, or from the saved sign-in
let ops = new OpsAI();

// 2.0: read them yourself and pass them
ops = new OpsAI({ apiKey: process.env.OPS_API_KEY, baseUrl: process.env.OPS_BASE_URL });

// 2.0: or ask for the sign-in that `opsai login` saved (Node only)
ops = OpsAI.fromLogin();
```

### Name a saved sign-in with from_login

`profile` is no longer an argument. The name goes to `from_login` or `fromLogin`, which also take a `base_url` or `team` that wins over the saved one.

Python:

```python
# 1.x
ops = OpsAI(profile="reviewer")

# 2.0
ops = OpsAI.from_login("reviewer")
```

TypeScript:

```ts
// 1.x
let ops = new OpsAI({ profile: 'reviewer' });

// 2.0
ops = OpsAI.fromLogin('reviewer', { team: 'team_lending' });
```

### Handle MissingCredential

A client with no credential raises `MissingCredential` when it is made, before any call. A client with a credential and no address raises `ValueError` in Python and `TypeError` in TypeScript. In TypeScript a `fetch` option counts as a credential, because a caller that brings its own `fetch` carries the credential there.

Python:

```python
# 1.x: a script with no key and no saved sign-in failed on its first call, with a 401
ops = OpsAI(base_url="https://ops.example.com")

# 2.0: it fails here, and the error says what to pass
from ops_ai import MissingCredential

try:
    ops = OpsAI(base_url="https://ops.example.com")
except MissingCredential as missing:
    print(missing)
```

TypeScript:

```ts
// 1.x: a script with no key and no saved sign-in failed on its first call, with a 401
let ops = new OpsAI({ baseUrl: 'https://ops.example.com' });

// 2.0: it fails here, and the error says what to pass
try {
  ops = new OpsAI({ baseUrl: 'https://ops.example.com' });
} catch (error) {
  if (error instanceof MissingCredential) console.error(error.message);
  else throw error;
}
```

### A person's token goes ahead of a key in TypeScript

When a TypeScript client holds a person's token and an API key, 1.x sent the key, so calls acted as the key and could not make a change that belongs to a person, such as editing a workflow. From 2.0.0 it sends the token and not the key, as the Python client always has. If you relied on the key, build the client with the key alone.

TypeScript:

```ts
// 1.x: the key was sent, so calls acted as the key
let ops = new OpsAI({ apiKey, accessToken, baseUrl });

// 2.0: the token is sent, so calls act as the person; to act as the key, leave the token out
ops = new OpsAI({ apiKey, baseUrl });
```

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
