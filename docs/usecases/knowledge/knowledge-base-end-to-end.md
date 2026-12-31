# Make, fill, ask and retire a knowledge base

Status: draft for review.

In this example we will make a knowledge base for branch procedures, add a file and a written page, ask it a question, and retire it, with nobody from engineering involved. It assumes a signed-in builder in the team and nothing else: the team has no knowledge bases yet.

| Use case | |
|---|---|
| Id | `uc-096` |
| Area | Knowledge |
| Runs | Python, TypeScript, CLI; console steps in their own script |
| Run it | `make usecase-test UC=uc-096` |

## Who is in it

| Person | Role | Signs in as |
|---|---|---|
| The branch operations owner | Builder | the `builder` profile |

## Before you start

```python tab="Python" tab-group="language"
import time

from ops_ai import OpsAI
from ops_ai.errors import NotFound
import pytest

ops = OpsAI.from_login("builder")
```

```ts tab="TypeScript"
import assert from 'node:assert/strict';
import { OpsAI } from '@chanl-ai/ops-ai';

const ops = OpsAI.fromLogin('builder');
```

```bash tab="CLI"
set -euo pipefail
export OPS_PROFILE=builder
WORK=$(mktemp -d)
```

## Steps

### 1. Make the base

```python tab="Python" tab-group="language"
branch = ops.knowledge.add_base("Branch procedures", owner="branch.ops@harborpine.example")
assert branch["name"] == "Branch procedures"
```

```ts tab="TypeScript"
const branch = await ops.knowledge.addBase('Branch procedures', { owner: 'branch.ops@harborpine.example' });
assert.equal(branch.name, 'Branch procedures');
```

```bash tab="CLI"
BRANCH=$(opsai kb create "Branch procedures" --owner branch.ops@harborpine.example --json | jq -r .id)
opsai kb show "$BRANCH" --json | jq -e '.name == "Branch procedures"'
```

Expected: a base with no documents.

### 2. Add a file and read that it indexed

```python tab="Python" tab-group="language"
manual = ops.upload(
    "branch-operations-manual.md",
    b"# Branch operations\n\n## ATM limits\n\nThe daily ATM withdrawal limit is 500 dollars.",
    mime="text/markdown",
    purpose="knowledge_source",
)
run = ops.raw.kb.knowledge_bases_add_documents(branch["id"], {"fileIds": [manual.get("id") or manual.get("fileId")]})["run"]
while run["status"] in ("queued", "running"):
    time.sleep(1)
    run = ops.raw.kb.sources_get_run(run["id"])

documents = ops.raw.kb.knowledge_bases_list_documents(branch["id"], page_size=50)["data"]
assert [(d["title"], d["status"]) for d in documents] == [(documents[0]["title"], "indexed")]
```

```ts tab="TypeScript"
const manual = (await ops.files.upload(
  'branch-operations-manual.md',
  new TextEncoder().encode('# Branch operations\n\n## ATM limits\n\nThe daily ATM withdrawal limit is 500 dollars.') as Uint8Array<ArrayBuffer>,
  { mime: 'text/markdown', purpose: 'knowledge_source' },
)) as Record<string, any>;
let run = ((await ops.raw.kb.knowledge_bases_add_documents({ path: { kb_id: branch.id }, body: { fileIds: [manual.id ?? manual.fileId] } as never })) as any).run;
while (['queued', 'running'].includes(run.status)) {
  await new Promise((done) => setTimeout(done, 1000));
  run = (await ops.raw.kb.sources_get_run({ path: { run_id: run.id } })) as any;
}

const listed = (await ops.raw.kb.knowledge_bases_list_documents({ path: { kb_id: branch.id }, query: { pageSize: 50 } })) as any;
assert.deepEqual(listed.data.map((d: any) => d.status), ['indexed']);
```

```bash tab="CLI"
printf '# Branch operations\n\n## ATM limits\n\nThe daily ATM withdrawal limit is 500 dollars.\n' > "$WORK/branch-operations-manual.md"
FILE=$(opsai files upload "$WORK/branch-operations-manual.md" --purpose knowledge_source --json | jq -er '.id // .fileId')
opsai kb add-file "$BRANCH" --file-id "$FILE" --wait --json > /dev/null
opsai kb documents "$BRANCH" --json | jq -e 'map(.status) == ["indexed"]'
```

Expected: one document, indexed.

### 3. Write a page

```python tab="Python" tab-group="language"
page = ops.knowledge.add_page(branch["id"], "Night deposit", "A night deposit bag is opened by two tellers before 9 am.")
assert page["status"] == "indexed"
```

```ts tab="TypeScript"
const page = await ops.knowledge.addPage(branch.id, 'Night deposit', 'A night deposit bag is opened by two tellers before 9 am.');
assert.equal(page.status, 'indexed');
```

```bash tab="CLI"
opsai kb add-text "$BRANCH" --title "Night deposit" --text "A night deposit bag is opened by two tellers before 9 am." --json \
  | jq -e '.status == "indexed"'
```

Expected: the page is indexed at once.

### 4. Ask a question

```python tab="Python" tab-group="language"
found = ops.knowledge.search({"kbIds": [branch["id"]], "question": "What is the daily ATM withdrawal limit?"})
assert "500 dollars" in found["passages"][0]["text"]
```

```ts tab="TypeScript"
const found = (await ops.knowledge.search({ kbIds: [branch.id], question: 'What is the daily ATM withdrawal limit?' })) as any;
assert.match(found.passages[0].text, /500 dollars/);
```

```bash tab="CLI"
opsai kb search "$BRANCH" "What is the daily ATM withdrawal limit?" --json | jq -e '.passages[0].text | contains("500 dollars")'
```

Expected: the first passage is from the manual and quotes the limit.

### 5. Retire the base

```python tab="Python" tab-group="language"
ops.raw.kb.knowledge_bases_remove(branch["id"])
with pytest.raises(NotFound):
    ops.raw.kb.knowledge_bases_get(branch["id"])
```

```ts tab="TypeScript"
await ops.raw.kb.knowledge_bases_remove({ path: { kb_id: branch.id } });
await assert.rejects(ops.raw.kb.knowledge_bases_get({ path: { kb_id: branch.id } }));
```

```bash tab="CLI"
opsai kb delete "$BRANCH" --json | jq -e '.deleted == true'
if opsai kb show "$BRANCH" --json 2> /dev/null; then exit 1; fi
```

Expected: the base is gone.

## What stays outside this page

A scanned file with no words in it (indexed with a note where OCR looked at it, failed with its reason where nobody could), the base health that follows (Healthy or Degraded), and the retire dialog that names the agent
citing the base and keeps Delete off until the name is typed, need the agents service and a scanned file. They stay in the
console script.

## What proves it

> [!IMPORTANT]
> Step 4 fails if the file's text is not what the search answers from: the first passage would be the written page or
> empty.

## In the console

The console steps run in their own script, since a browser cannot run the code above.

| # | Step | Expected |
|---|---|---|
| 1 | Knowledge, New knowledge base: name, description, Start from Fewer, safer answers, Create | The person lands on the base's page |
| 1b | Open an agent's Knowledge tab and Add knowledge, close it, make a second base from Knowledge, then go back and open Add knowledge again | The second base is in the list, with no reload |
| 2 | Sources, Add source, Files: upload the manual and a blank scanned PDF; Create and sync | Both files finish: the manual indexes, and the scan indexes with a note where OCR is installed or fails where it is not |
| 3 | Documents tab, then the list | The manual is Indexed; the scan says "No text was found" in its picture (OCR installed) or that it has no text that could be read (no OCR); the list shows 2 documents, and the base is Healthy with OCR and Degraded without |
| 3b | Open the base and click its Overview tab, then its source from the Sources panel there | Passages gives a count with no per-document figure; the source page's Used by row names the base with the same health |
| 3c | On the source page open Settings: press Enter with nothing changed, change the name and press Add rule and Add mapping, press Discard, make the name one character and press Enter, then give it a valid new name and press Enter | Only the last Enter saves, once; the add buttons, the unchanged page and the invalid name send nothing |
| 4 | Documents, Add page | The page shows as Indexed |
| 5 | Playground: "What is the daily ATM withdrawal limit?" | A passage of the manual with its section, version and page |
| 6a | Settings: Passage size 500, Passages returned 3, a no-answer message; Save, reload; then a question nothing answers | Settings first show the Fewer, safer answers values, 5 passages and a 0.65 keyword floor; Stale after and Offer as an MCP tool are not shown, since nothing reads them yet; every change is kept; the Playground says the base's own no-answer message |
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
| Services the run starts | knowledge, files and documents services; no model is called |
| Console script | `docs/usecases/console/scripts/test-uc-096-ui.mjs` |
