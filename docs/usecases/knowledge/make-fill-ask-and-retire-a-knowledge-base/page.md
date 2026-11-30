# Make, fill, ask and retire a knowledge base

Status: draft for review.

In this example we will make a knowledge base for branch procedures, add a file and a written page, ask it a question, and retire it, with nobody from engineering involved. It assumes a signed-in builder in the team and nothing else: the team has no knowledge bases yet.

| Use case | |
|---|---|
| Id | `uc-096` |
| Area | Knowledge |
| Runs | Python, TypeScript, CLI; console steps in `ui.mjs` |
| Run it | `make usecase-test UC=uc-096` |

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A builder makes a base, adds a file and a written page, and each is indexed | sdk, cli | 1-3 | 2 |
| S2 | A question finds the file's passage first, an agent can be given the base from a searched picker, and a retired base is gone | sdk, cli | 4-6 | 4 |
| S4 | In the console the agent page's knowledge picker finds the 118th of 120 bases by a server search, stores its id and shows its name after a reload | ui | | ui check 7 |
| S3 | In the console the same job shows a scan that fails with its reason, the Playground's passage with its section and the retire dialog that names the agent citing the base | ui | | ui checks 1 to 6 |

## Who is in it

| Person | Role | Signs in as |
|---|---|---|
| The branch operations owner | Builder | the `builder` profile |

## Before you start

```python tab="Python" tab-group="language"
from ops_ai import OpsAI
from ops_ai.errors import NotFound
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
WORK=$(mktemp -d)
```

## Steps

### 1. Make the base

```python tab="Python" tab-group="language"
# An empty base first, so every passage a later step finds came from this page.
branch = ops.knowledge.add_base("Branch procedures", owner="branch.ops@harborpine.example")
assert branch["name"] == "Branch procedures"
```

```ts tab="TypeScript"
// An empty base first, so every passage a later step finds came from this page.
const branch = await ops.knowledge.addBase('Branch procedures', { owner: 'branch.ops@harborpine.example' });
assert.equal(branch.name, 'Branch procedures');
```

```bash tab="CLI"
# An empty base first, so every passage a later step finds came from this page.
BRANCH=$(opsai kb create "Branch procedures" --owner branch.ops@harborpine.example --json | jq -r .id)
opsai kb show "$BRANCH" --json | jq -e '.name == "Branch procedures"'
```

Expected: a base with no documents.

### 2. Add a file and read that it indexed

```python tab="Python" tab-group="language"
# A file is read and indexed before the call returns, so the next step can ask about it at once.
manual = ops.upload(
    "branch-operations-manual.md",
    b"# Branch operations\n\n## ATM limits\n\nThe daily ATM withdrawal limit is 500 dollars.",
    mime="text/markdown",
    purpose="knowledge_source",
)
ops.raw.kb.knowledge_bases_add_documents(branch["id"], {"fileIds": [manual.get("id") or manual.get("fileId")]})

documents = ops.raw.kb.knowledge_bases_list_documents(branch["id"], page_size=50)["data"]
assert [(d["title"], d["status"]) for d in documents] == [(documents[0]["title"], "indexed")]
```

```ts tab="TypeScript"
// A file is read and indexed before the call returns, so the next step can ask about it at once.
const manual = (await ops.files.upload(
  'branch-operations-manual.md',
  new TextEncoder().encode('# Branch operations\n\n## ATM limits\n\nThe daily ATM withdrawal limit is 500 dollars.') as Uint8Array<ArrayBuffer>,
  { mime: 'text/markdown', purpose: 'knowledge_source' },
)) as Record<string, any>;
await ops.raw.kb.knowledge_bases_add_documents({ path: { kb_id: branch.id }, body: { fileIds: [manual.id ?? manual.fileId] } as never });

const listed = (await ops.raw.kb.knowledge_bases_list_documents({ path: { kb_id: branch.id }, query: { pageSize: 50 } })) as any;
assert.deepEqual(listed.data.map((d: any) => d.status), ['indexed']);
```

```bash tab="CLI"
# A file is read and indexed before the call returns, so the next step can ask about it at once.
printf '# Branch operations\n\n## ATM limits\n\nThe daily ATM withdrawal limit is 500 dollars.\n' > "$WORK/branch-operations-manual.md"
FILE=$(opsai files upload "$WORK/branch-operations-manual.md" --purpose knowledge_source --json | jq -er '.id // .fileId')
opsai kb add-file "$BRANCH" --file-id "$FILE" --json > /dev/null
opsai kb documents "$BRANCH" --json | jq -e 'map(.status) == ["indexed"]'
```

Expected: one document, indexed.

### 3. Write a page

```python tab="Python" tab-group="language"
# A written page is indexed at once, so a person can ask about it without waiting for a sync.
page = ops.knowledge.add_page(branch["id"], "Night deposit", "A night deposit bag is opened by two tellers before 9 am.")
assert page["status"] == "indexed"
```

```ts tab="TypeScript"
// A written page is indexed at once, so a person can ask about it without waiting for a sync.
const page = await ops.knowledge.addPage(branch.id, 'Night deposit', 'A night deposit bag is opened by two tellers before 9 am.');
assert.equal(page.status, 'indexed');
```

```bash tab="CLI"
# A written page is indexed at once, so a person can ask about it without waiting for a sync.
opsai kb add-text "$BRANCH" --title "Night deposit" --text "A night deposit bag is opened by two tellers before 9 am." --json \
  | jq -e '.status == "indexed"'
```

Expected: the page is indexed at once.

### 4. Ask a question

```python tab="Python" tab-group="language"
# The first passage must be the manual's, so an answer a person acts on comes from the file they added.
found = ops.knowledge.search({"kbIds": [branch["id"]], "question": "What is the daily ATM withdrawal limit?"})
assert "500 dollars" in found["passages"][0]["text"]
```

```ts tab="TypeScript"
// The first passage must be the manual's, so an answer a person acts on comes from the file they added.
const found = (await ops.knowledge.search({ kbIds: [branch.id], question: 'What is the daily ATM withdrawal limit?' })) as any;
assert.match(found.passages[0].text, /500 dollars/);
```

```bash tab="CLI"
# The first passage must be the manual's, so an answer a person acts on comes from the file they added.
opsai kb search "$BRANCH" "What is the daily ATM withdrawal limit?" --json | jq -e '.passages[0].text | contains("500 dollars")'
```

Expected: the first passage is from the manual and quotes the limit.

### 5. Attach it to an agent from the picker

```python tab="Python" tab-group="language"
# The picker asks the server for the typed name, so a base past the first hundred is still found.
desk = ops.agents.apply({"name": "Branch desk", "role": "Answers branch questions"})
hits = ops.agents.references("Branch procedures", for_agent=desk["id"], kind="knowledge")
found = [i for g in hits["groups"] for i in g["items"] if i["id"] == branch["id"]]
assert found and not found[0]["held"]

ops.agents.add_reference(desk["id"], "knowledge", branch["id"])
assert branch["id"] in ops.agents.get(desk["id"])["collections"]
```

```ts tab="TypeScript"
// The picker asks the server for the typed name, so a base past the first hundred is still found.
const desk: any = await ops.agents.apply({ name: 'Branch desk', role: 'Answers branch questions' });
const hits: any = await ops.agents.references('Branch procedures', desk.id, { kind: 'knowledge' });
const offered = hits.groups.flatMap((g: any) => g.items).filter((i: any) => i.id === branch.id);
assert.ok(offered.length === 1 && !offered[0].held);

await ops.agents.addReference(desk.id, 'knowledge', branch.id);
assert.ok(((await ops.agents.get(desk.id)) as any).collections.includes(branch.id));
```

```bash tab="CLI"
# The picker asks the server for the typed name, so a base past the first hundred is still found.
echo '{"name": "Branch desk", "role": "Answers branch questions"}' > "$WORK/branch-desk.json"
DESK=$(opsai agents apply "$WORK/branch-desk.json" --json | jq -r .id)
opsai agents references "$DESK" --kind knowledge --search "Branch procedures" --json \
  | jq -e --arg id "$BRANCH" 'any(.[]; .id == $id and .held == false)'
opsai agents add-reference "$DESK" knowledge "$BRANCH" --json > /dev/null
opsai agents export "$DESK" --json | jq -e --arg id "$BRANCH" '.collections | index($id) != null'
```

Expected: the base is offered to the agent, not yet held; after the grant the agent's draft lists it. In the console the same search finds the 118th of 120 bases (console check 7).

### 6. Retire the base

```python tab="Python" tab-group="language"
# Retiring a base removes it from every list, so nothing a team retired is still answered from.
ops.raw.kb.knowledge_bases_remove_knowledge_base(branch["id"])
with pytest.raises(NotFound):
    ops.raw.kb.knowledge_bases_get_knowledge_base(branch["id"])
```

```ts tab="TypeScript"
// Retiring a base removes it from every list, so nothing a team retired is still answered from.
await ops.raw.kb.knowledge_bases_remove_knowledge_base({ path: { kb_id: branch.id } });
await assert.rejects(ops.raw.kb.knowledge_bases_get_knowledge_base({ path: { kb_id: branch.id } }));
```

```bash tab="CLI"
# Retiring a base removes it from every list, so nothing a team retired is still answered from.
opsai kb delete "$BRANCH" --json | jq -e '.deleted == true'
if opsai kb show "$BRANCH" --json 2> /dev/null; then exit 1; fi
```

Expected: the base is gone.

## Gaps

| Product fix | Step | Tab | What is missing | Where |
|---|---|---|---|---|
| The TypeScript upload keyed by its bytes alone (card: bugs-knowledge) | 2 | TypeScript | `files.upload` sends `Idempotency-Key: sdk-<digest of the bytes>`, so the same bytes under a new name are refused with 409 conflict on a deployed host for as long as the key is kept; the Python tab passes the same call | `sdk/typescript/src/client.ts:298` |

A file with no text layer failing with its reason, a base shown as Degraded, and the retire dialog that names the agent citing the base and keeps Delete off until the name is typed need the agents service and a scanned file, so they are in `ui.mjs` only.

## What proves it

> [!IMPORTANT]
> Step 4 fails if the file's text is not what the search answers from: the first passage would be the written page or
> empty.

## In the console

The console steps run in `ui.mjs`, since a browser cannot run the code above.

| # | Step | Expected |
|---|---|---|
| 1 | Knowledge, New knowledge base: name, description, Start from Precise, Create | The person lands on the base's page |
| 2 | Sources, Add source, Files: upload the manual and a scanned PDF; Create and sync | One file indexes and one fails |
| 3 | Documents tab, then the list | The manual is Indexed; the scan says "no text layer"; the list shows 1 document and the base Degraded |
| 4 | Documents, Add page | The page shows as Indexed |
| 5 | Playground: "What is the daily ATM withdrawal limit?" | A passage of the manual with its section, version and page |
| 6a | Settings: piece size 500, pieces returned 3, a no-answer message; Save, reload; then a question nothing answers | Settings first show Precise's 5 pieces and 0.65 keyword floor; Stale after and Offer as an MCP tool are not shown, since nothing reads them yet; every change is kept; the Playground says the base's own no-answer message |
| 6 | Delete a base an agent cites | The dialog names the agent and keeps Delete off until the name is typed; the base leaves the list |

![The Documents tab with an indexed file and a failed scan, 1440 wide](https://opsai.chanl.ai/docs/usecases/knowledge/media/uc-096-documents-1440.png)
![The same tab, 390 wide](https://opsai.chanl.ai/docs/usecases/knowledge/media/uc-096-documents-390.png)
![The Playground answering from the manual, 1440 wide](https://opsai.chanl.ai/docs/usecases/knowledge/media/uc-096-playground-1440.png)
![The same screen, 390 wide](https://opsai.chanl.ai/docs/usecases/knowledge/media/uc-096-playground-390.png)
![Writing a page and asking the Playground a question](https://opsai.chanl.ai/docs/usecases/knowledge/media/uc-096-base-end-to-end.gif)

`OPS_USECASE_MEDIA=1 make usecase-test UC=uc-096 LAYER=ui` writes the pictures and the clip here. The script checks that the
clip is under 15 s and 2 MB.

## Details

| | |
|---|---|
| Services the run starts | knowledge, files, documents and agents services on the scripted model; no provider is called |
| Names it makes | `Branch procedures`, `branch-operations-manual.md`, `Night deposit`, `Branch desk` |
| Replaces | the old uc-096 page and console script (moved as they were), and uc-113, whose knowledge picker check is step 5 and ui check 7 (its tools picker half is uc-agents-1) |
