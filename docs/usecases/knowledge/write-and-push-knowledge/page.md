# Push knowledge from another system

Status: draft for review.

In this example we will make a knowledge base for an insurer's claims handbook, write a page into it, have the policy system push its product sheets into it, and search it, so every passage names the page and version it came from. It assumes a signed-in builder in the team and nothing else: the knowledge base starts empty.

| Use case | |
|---|---|
| Id | `uc-676` |
| Area | Knowledge |
| Runs | Python, TypeScript, CLI; console steps in `ui.mjs`; the HTTP route in `api.py` |
| Run it | `make usecase-test UC=uc-676` |

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A builder writes a page into a base and an agent's search returns its section with its version | sdk, cli, api | 2 | 2 |
| S2 | Another system pushes items by name: the same item again changes nothing, new content is its next version | sdk, cli, api | 3, 4 | 3 |
| S3 | A source fed from Files refuses a pushed item | sdk, cli, api | 5 | 5 |
| S4 | A pushed PDF is read like an upload and a pushed web page keeps its address, so its citation links to the page | api | | api checks 6, 17 |
| S5 | A builder adds a typed text source in the console's Add source and the agents' search cites it | ui | | ui checks 11 to 13 |

## Who is in it

| Person | Role | Signs in as |
|---|---|---|
| The claims knowledge owner | Builder | the `builder` profile |

The run gives each person a profile on a stack it starts for itself, so the code below is the code you run against
your own deployment once your profile points at it.

## Before you start

```python tab="Python" tab-group="language"
from ops_ai import OpsAI
from ops_ai.errors import BadRequest
import pytest

ops = OpsAI(profile="builder")
```

```ts tab="TypeScript"
import assert from 'node:assert/strict';
import { OpsAI } from '@chanl-ai/ops-ai';

const ops = new OpsAI({ profile: 'builder' });
```

```bash tab="CLI"
set -euo pipefail
export OPS_PROFILE=builder
```

## Steps

### 1. Create a knowledge base

The knowledge owner makes an empty base for the handbook.

```python tab="Python" tab-group="language"
# An empty base first, so every passage a later step finds came from this page.
handbook = ops.knowledge.add_base("Claims handbook", owner="claims.lead@insurer.example")
assert handbook["name"] == "Claims handbook"
```

```ts tab="TypeScript"
// An empty base first, so every passage a later step finds came from this page.
const handbook = await ops.knowledge.addBase('Claims handbook', { owner: 'claims.lead@insurer.example' });
assert.equal(handbook.name, 'Claims handbook');
```

```bash tab="CLI"
# An empty base first, so every passage a later step finds came from this page.
HANDBOOK=$(opsai kb create "Claims handbook" --owner claims.lead@insurer.example --json | jq -r .id)
```

Expected: a knowledge base with no sources and no pages.

### 2. Write a page and search it

The owner writes the water damage rule as a page. A search for its words finds it.

```python tab="Python" tab-group="language"
# A written page is indexed at once, so a person can search it without waiting for a sync.
page = ops.knowledge.add_page(handbook["id"], "Water damage", "Report a burst pipe within 14 days.")
assert page["status"] == "indexed"

found = ops.knowledge.search({"kbIds": [handbook["id"]], "question": "burst pipe report days"})
assert found["passages"][0]["title"] == "Water damage"
assert found["passages"][0]["version"] == "v1"
```

```ts tab="TypeScript"
// A written page is indexed at once, so a person can search it without waiting for a sync.
const page = await ops.knowledge.addPage(handbook.id, 'Water damage', 'Report a burst pipe within 14 days.');
assert.equal(page.status, 'indexed');

const found = await ops.knowledge.search({ kbIds: [handbook.id], question: 'burst pipe report days' });
assert.equal(found.passages[0].title, 'Water damage');
assert.equal(found.passages[0].version, 'v1');
```

```bash tab="CLI"
# A written page is indexed at once, so a person can search it without waiting for a sync.
opsai kb add-text "$HANDBOOK" --title "Water damage" --text "Report a burst pipe within 14 days." --json \
  | jq -e '.status == "indexed"'
opsai kb search "$HANDBOOK" "burst pipe report days" --json \
  | jq -e '.passages[0].title == "Water damage" and .passages[0].version == "v1"'
```

Expected: the page is created and indexed at once; the first passage is the page, at version 1.

### 3. The policy system pushes the same item twice

A push source takes items by name. Sending an item it already holds changes nothing, so the other system can resend
on every run without making duplicates.

```python tab="Python" tab-group="language"
# The other system resends on every run, so an item it already sent must start no second sync.
feed = ops.knowledge.add_source("Policy system", [handbook["id"]])
sheet = {"title": "Home cover", "text": "Home cover pays for sudden leaks, not gradual seepage."}

assert ops.knowledge.push(feed["id"], "home-cover.md", **sheet)["outcome"] == "created"
assert ops.knowledge.push(feed["id"], "home-cover.md", **sheet)["outcome"] == "unchanged"
```

```ts tab="TypeScript"
// The other system resends on every run, so an item it already sent must start no second sync.
const feed = await ops.knowledge.addSource('Policy system', [handbook.id]);
const sheet = { title: 'Home cover', text: 'Home cover pays for sudden leaks, not gradual seepage.' };

assert.equal((await ops.knowledge.push(feed.id, 'home-cover.md', sheet)).outcome, 'created');
assert.equal((await ops.knowledge.push(feed.id, 'home-cover.md', sheet)).outcome, 'unchanged');
```

```bash tab="CLI"
# The other system resends on every run, so an item it already sent must start no second sync.
FEED=$(opsai kb add-source "Policy system" --kb "$HANDBOOK" --json | jq -r .id)
SHEET="Home cover pays for sudden leaks, not gradual seepage."

opsai kb push "$FEED" --name home-cover.md --title "Home cover" --text "$SHEET" --json | jq -e '.outcome == "created"'
opsai kb push "$FEED" --name home-cover.md --title "Home cover" --text "$SHEET" --json | jq -e '.outcome == "unchanged"'
```

Expected: `created`, then `unchanged`; no second sync runs.

### 4. New content under the same name is the next version

```python tab="Python" tab-group="language"
# The same name with new content is the next version, so search never returns the old text.
sheet["text"] = "Home cover pays for sudden leaks and for tracing the leak."
assert ops.knowledge.push(feed["id"], "home-cover.md", **sheet)["outcome"] == "updated"

found = ops.knowledge.search({"kbIds": [handbook["id"]], "question": "home cover tracing the leak"})
assert "tracing the leak" in found["passages"][0]["text"]
assert found["passages"][0]["version"] == "v2"
```

```ts tab="TypeScript"
// The same name with new content is the next version, so search never returns the old text.
sheet.text = 'Home cover pays for sudden leaks and for tracing the leak.';
assert.equal((await ops.knowledge.push(feed.id, 'home-cover.md', sheet)).outcome, 'updated');

const again = await ops.knowledge.search({ kbIds: [handbook.id], question: 'home cover tracing the leak' });
assert.match(again.passages[0].text, /tracing the leak/);
assert.equal(again.passages[0].version, 'v2');
```

```bash tab="CLI"
# The same name with new content is the next version, so search never returns the old text.
SHEET="Home cover pays for sudden leaks and for tracing the leak."
opsai kb push "$FEED" --name home-cover.md --title "Home cover" --text "$SHEET" --json | jq -e '.outcome == "updated"'
opsai kb search "$HANDBOOK" "home cover tracing the leak" --json \
  | jq -e '(.passages[0].text | contains("tracing the leak")) and .passages[0].version == "v2"'
```

Expected: `updated`; the passage quotes the new text, at version 2, and the old text is no longer returned.

### 5. A source fed from Files refuses a pushed item

A file source is filled by uploads, so a pushed item is refused instead of mixing two ways in.

```python tab="Python" tab-group="language"
# A file source is filled by uploads, so a pushed item is refused rather than mixing two ways in.
uploads = ops.knowledge.add_source("Uploads", [handbook["id"]], type="file")

with pytest.raises(BadRequest) as refused:
    ops.knowledge.push(uploads["id"], "stray.md", title="Stray", text="Should not land.")
assert refused.value.code == "source_not_written"
```

```ts tab="TypeScript"
// A file source is filled by uploads, so a pushed item is refused rather than mixing two ways in.
const uploads = await ops.knowledge.addSource('Uploads', [handbook.id], { type: 'file' });

await assert.rejects(ops.knowledge.push(uploads.id, 'stray.md', { title: 'Stray', text: 'Should not land.' }), {
  code: 'source_not_written',
});
```

```bash tab="CLI"
# A file source is filled by uploads, so a pushed item is refused rather than mixing two ways in.
UPLOADS=$(opsai kb add-source Uploads --kb "$HANDBOOK" --type file --json | jq -r .id)

if refused=$(opsai kb push "$UPLOADS" --name stray.md --title Stray --text "Should not land." 2>&1); then exit 1; fi
grep -q '^source_not_written:' <<<"$refused"
```

Expected: refused with `source_not_written`; the base still holds two items.

## Gaps

None open.

## What proves it

> [!IMPORTANT]
> Step 3 fails if pushing an item the base already holds starts a sync: the second push answers `updated` and the
> run count moves. It was seen failing that way with the unchanged check removed from the route.

## In the console

The console steps run in `ui.mjs`, since a browser cannot run the code above.

| # | Step | Expected |
|---|---|---|
| 1 | Knowledge, Claims handbook, Add source, Typed text | Step 2 shows a title and a text field; Review shows no schedule |
| 2 | Create and sync | The source is created and the page is written into it, indexed |
| 3 | Sources tab | The typed source is listed with one item |
| 4 | Search the base for the typed text | The passage holds it |

![The Add source dialog on a typed page, 1440 wide](https://opsai.chanl.ai/docs/usecases/knowledge/media/uc-676-add-typed-text-1440.png)
![The same dialog, 390 wide](https://opsai.chanl.ai/docs/usecases/knowledge/media/uc-676-add-typed-text-390.png)
![The Sources tab after the sync, 1440 wide](https://opsai.chanl.ai/docs/usecases/knowledge/media/uc-676-base-after-sync-1440.png)
![The same tab, 390 wide](https://opsai.chanl.ai/docs/usecases/knowledge/media/uc-676-base-after-sync-390.png)
![Adding a typed page and syncing it](https://opsai.chanl.ai/docs/usecases/knowledge/media/uc-676-typed-text.gif)

The pictures and the clip are made by the console script: `OPS_USECASE_MEDIA=1 make usecase-test UC=uc-676 LAYER=ui`
writes them here, and a normal run keeps them in the evidence folder. The script checks that the clip is under 15 s
and 2 MB.

## Details

| | |
|---|---|
| Services the run starts | knowledge, files and documents services; no model is called (search uses the scripted embedding) |
| Names it makes | `Claims handbook`, `Policy system`, `Uploads` |
| Replaces | the old uc-676 sdk and cli scripts (deleted: the page's tabs run the same calls) and the kb-service story page `typed-text-and-pushed-items.md` (its steps 1 to 7 and 17 are `api.py`; 8 to 10 and 14 to 16 are steps 1 to 4 of this page; 11 to 13 are `ui.mjs`) |
