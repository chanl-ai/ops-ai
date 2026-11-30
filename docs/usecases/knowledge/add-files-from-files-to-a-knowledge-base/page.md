# Add files from Files to a knowledge base

Status: draft for review.

In this example we will add a file that is already in Files and a file we have just uploaded to a branch-procedures knowledge base in one call, so both are read, indexed and kept. It assumes a signed-in builder in the team and a knowledge base with no documents in it.

| Use case | |
|---|---|
| Id | `uc-129` |
| Area | Knowledge |
| Runs | Python, TypeScript, CLI; console steps in `ui.mjs` |
| Run it | `make usecase-test UC=uc-129` |

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A builder adds a file already in Files and a new upload in one call, and both are read and indexed | sdk, cli | 1, 2 | 2 |
| S2 | The base keeps a documents source with both, and Files keeps both files referenced | sdk, cli | 3, 4 | 4 |
| S3 | In the console, Add documents uploads one file and picks the other from Files in one dialog | ui | | ui checks 1 to 3 |

## Who is in it

| Person | Role | Signs in as |
|---|---|---|
| The branch operations owner | Builder | the `builder` profile |

## Before you start

```python tab="Python" tab-group="language"
from ops_ai import OpsAI

ops = OpsAI(profile="builder")
```

```ts tab="TypeScript"
import assert from 'node:assert/strict';
import { OpsAI } from '@chanl-ai/ops-ai';

const ops = new OpsAI({ profile: 'builder' });
const text = (s: string) => new TextEncoder().encode(s) as Uint8Array<ArrayBuffer>;
```

```bash tab="CLI"
set -euo pipefail
export OPS_PROFILE=builder
WORK=$(mktemp -d)
```

## Steps

### 1. Put a file in Files

The team already has a product sheet in Files, uploaded for knowledge.

```python tab="Python" tab-group="language"
# The file is in Files first, as a team's uploads are, so the base can take it without a second upload.
sheet = ops.upload(
    "retail-product-sheet.md", b"# Retail product sheet\n\nThe everyday account has no monthly fee.", mime="text/markdown", purpose="knowledge_source"
)
sheet_id = sheet.get("id") or sheet.get("fileId")
assert sheet_id
```

```ts tab="TypeScript"
// The file is in Files first, as a team's uploads are, so the base can take it without a second upload.
const sheet = (await ops.files.upload('retail-product-sheet.md', text('# Retail product sheet\n\nThe everyday account has no monthly fee.'), {
  mime: 'text/markdown',
  purpose: 'knowledge_source',
})) as Record<string, any>;
const sheetId: string = sheet.id ?? sheet.fileId;
assert.ok(sheetId);
```

```bash tab="CLI"
# The file is in Files first, as a team's uploads are, so the base can take it without a second upload.
printf '# Retail product sheet\n\nThe everyday account has no monthly fee.\n' > "$WORK/retail-product-sheet.md"
SHEET=$(opsai files upload "$WORK/retail-product-sheet.md" --purpose knowledge_source --json | jq -er '.id // .fileId')
```

Expected: a file in Files with an id.

### 2. Add it and a new upload in one call

The owner makes a base, uploads a second file and adds both by their file ids.

```python tab="Python" tab-group="language"
# Both files go in one call, so a person adds a batch with one decision and one indexing run.
branch = ops.knowledge.add_base("Branch documents", owner="branch.ops@harborpine.example")
manual = ops.upload(
    "branch-operations-manual.md", b"# Branch operations\n\nTwo tellers open every night deposit bag.", mime="text/markdown", purpose="knowledge_source"
)
manual_id = manual.get("id") or manual.get("fileId")

added = ops.raw.kb.knowledge_bases_add_documents(branch["id"], {"fileIds": [sheet_id, manual_id]})
assert added["run"]["counts"]["upserted"] == 2
```

```ts tab="TypeScript"
// Both files go in one call, so a person adds a batch with one decision and one indexing run.
const branch = await ops.knowledge.addBase('Branch documents', { owner: 'branch.ops@harborpine.example' });
const manual = (await ops.files.upload('branch-operations-manual.md', text('# Branch operations\n\nTwo tellers open every night deposit bag.'), {
  mime: 'text/markdown',
  purpose: 'knowledge_source',
})) as Record<string, any>;
const manualId: string = manual.id ?? manual.fileId;

const added = (await ops.raw.kb.knowledge_bases_add_documents({
  path: { kb_id: branch.id },
  body: { fileIds: [sheetId, manualId] } as never,
})) as any;
assert.equal(added.run.counts.upserted, 2);
```

```bash tab="CLI"
# Both files go in one call, so a person adds a batch with one decision and one indexing run.
BRANCH=$(opsai kb create "Branch documents" --owner branch.ops@harborpine.example --json | jq -r .id)
printf '# Branch operations\n\nTwo tellers open every night deposit bag.\n' > "$WORK/branch-operations-manual.md"
MANUAL=$(opsai files upload "$WORK/branch-operations-manual.md" --purpose knowledge_source --json | jq -er '.id // .fileId')
ADDED=$(opsai kb add-file "$BRANCH" --file-id "$SHEET" --file-id "$MANUAL" --json)
echo "$ADDED" | jq -e '.run.counts.upserted == 2'
```

Expected: one call; two documents indexed.

### 3. The base keeps a documents source with both

```python tab="Python" tab-group="language"
# The base keeps a documents source, so the files are kept current and listed where the team looks for them.
source = ops.raw.kb.sources_get_source(added["sourceId"])
assert source["status"] == "active" and source["itemsIndexed"] == 2 and source["itemCount"] == 2
```

```ts tab="TypeScript"
// The base keeps a documents source, so the files are kept current and listed where the team looks for them.
const source = (await ops.raw.kb.sources_get_source({ path: { source_id: added.sourceId } })) as any;
assert.ok(source.status === 'active' && source.itemsIndexed === 2 && source.itemCount === 2);
```

```bash tab="CLI"
# The base keeps a documents source, so the files are kept current and listed where the team looks for them.
opsai kb source "$(echo "$ADDED" | jq -r .sourceId)" --json \
  | jq -e '.status == "active" and .itemsIndexed == 2 and .itemCount == 2'
```

Expected: an active source counting two items, not their pieces.

### 4. Files keeps both files

```python tab="Python" tab-group="language"
# Files lists the source as a reference, so nobody deletes a file from under the base by mistake.
for file_id in (sheet_id, manual_id):
    refs = ops.raw.files.files_get_file(file_id).get("references", [])
    assert any(r["type"] == "source" and r["id"] == added["sourceId"] for r in refs)
```

```ts tab="TypeScript"
// Files lists the source as a reference, so nobody deletes a file from under the base by mistake.
for (const fileId of [sheetId, manualId]) {
  const file = (await ops.raw.files.files_get_file({ path: { file_id: fileId } })) as any;
  assert.ok((file.references ?? []).some((r: any) => r.type === 'source' && r.id === added.sourceId));
}
```

```bash tab="CLI"
# Files lists the source as a reference, so nobody deletes a file from under the base by mistake.
for FILE in "$SHEET" "$MANUAL"; do
  opsai files show "$FILE" --json | jq -e --arg src "$(echo "$ADDED" | jq -r .sourceId)" 'any(.references[]?; .type == "source" and .id == $src)'
done
```

Expected: each file is referenced by the source, so Files will not delete it from under the base.

## Gaps

| Product fix | Step | Tab | What is missing | Where |
|---|---|---|---|---|
| The TypeScript upload keyed by its bytes alone (card: bugs-knowledge) | 1 | TypeScript | `files.upload` sends `Idempotency-Key: sdk-<digest of the bytes>`, so the same bytes under a new name are refused with 409 conflict on a deployed host for as long as the key is kept; the Python tab passes the same call | `sdk/typescript/src/client.ts:298` |

## What proves it

> [!IMPORTANT]
> Step 4 fails if a file the base was built from is not referenced by its source: Files would then let it be deleted
> from under the base. Step 2 fails if the console's upload does not reach the files service first, so no file id comes
> back to add.

## In the console

The console steps run in `ui.mjs`, since a browser cannot run the code above.

| # | Step | Expected |
|---|---|---|
| 1 | Knowledge, New knowledge base | No Documents tab; Sources offers Add documents |
| 2 | Add documents: upload a PDF, Pick from Files, choose the PDF already there, Add 2 documents | One call with both file ids; both indexed |
| 3 | Reload the base | The documents source is active with two indexed items |

![The Add documents dialog with an upload and a picked file, 1440 wide](https://opsai.chanl.ai/docs/usecases/knowledge/media/uc-129-add-documents-1440.png)
![The same dialog, 390 wide](https://opsai.chanl.ai/docs/usecases/knowledge/media/uc-129-add-documents-390.png)
![Uploading one file and picking another](https://opsai.chanl.ai/docs/usecases/knowledge/media/uc-129-add-documents.gif)

`OPS_USECASE_MEDIA=1 make usecase-test UC=uc-129 LAYER=ui` writes the pictures and the clip here. The script checks that the
clip is under 15 s and 2 MB.

## Details

| | |
|---|---|
| Services the run starts | knowledge, files and documents services; no model is called |
| Names it makes | `Branch documents`, `retail-product-sheet.md`, `branch-operations-manual.md` |
| Replaces | the old uc-129 page and kb-service script (moved as they were) |
