# Upgrading to 1.0.0

Status: current. The Python snippets on this page run in the SDK's own tests.

Your reconciliation script used to read 200 agents in one call and compare them with another system. After the upgrade it
reads 50, reports no error, and the comparison quietly drops three quarters of the rows. Version 1.0.0 of both SDKs and
the opsai command line follows API changes with no old-name fallback, and three patterns cover almost every caller. The
full list, route by route, is in the [SDK 1.0.0 changelog](changelog.md).

## Move your code over

<!-- site: steps -->
1. **Upgrade the package.** Install the 1.0.0 `ops-ai` Python package or `@chanl-ai/ops-ai` for TypeScript, as the SDK pages show.
2. **Page through every list.** Use the nouns, such as `ops.agents.list()`, or follow `pagination.hasNext` yourself.
3. **Send only declared fields.** A request body with a field the route does not name is refused.
4. **Branch on the error class or `code`.** Every refusal now has one format.

If you skip the list step, nothing fails. The script keeps running on the first 50 rows, so check it against a count in the console.

## Lists answer a page of at most 50 rows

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

## A body with a field the API does not name is refused

Request bodies are typed and closed. A field that is not declared answers 400 `validation_failed` where it used to be
ignored. Send the declared fields only; the nouns do.

```python
# before: the extra field was dropped by the API
ops.raw.agents.batches_start_batch(workflow_id, {"fileId": file_id, "note": "nightly"})

# after
ops.workflows.start_batch(workflow_id, file_id, mode="test")
```

## Errors have one format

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
