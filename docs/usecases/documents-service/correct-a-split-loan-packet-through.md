# Correct a split loan packet through the SDK

Status: draft for review.

In this example we will split the closing file for a mortgage at Harborline Community Bank into its documents, move one page from a bank statement into the statement before it, and check that only the document that gained the page was read again. It assumes a signed-in builder in a team with no document types yet.

| Use case | |
|---|---|
| Id | `uc-1004` |
| Area | Files and documents |
| Runs | Python, TypeScript; no console steps, as no console screen moves a page of a split |
| Run it | `make usecase-test UC=uc-1004 LAYER=sdk` |

## Who is in it

| Person | Role | Signs in as |
|---|---|---|
| The loan operations lead | Builder | the `builder` profile |

The run gives each person a profile on a stack it starts for itself, so the code below is the code you run against
your own deployment once your profile points at it.

## Before you start

The packet is the closing file for Renata Vasquez and Owen Achebe's loan (HCB-2026-04417): 21 pages in one PDF that hold fourteen documents, among them six one-page bank statements. The run puts it in the folder the code runs in as `loan-packet.pdf`, the way a person picks a file from their own folder. The team's model answers the split and each read from fixed rules written for this packet, so this page proves what the product does around the model, not how accurate the model is.

```python tab="Python" tab-group="language"
import time
import uuid
from pathlib import Path

from ops_ai import OpsAI

ops = OpsAI.from_login("builder")
docs = ops.raw.documents
# The closing file for Renata Vasquez and Owen Achebe's loan, kept in the folder the code runs in.
packet = Path("loan-packet.pdf").read_bytes()
```

```ts tab="TypeScript" tab-group="language"
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { OpsAI } from '@chanl-ai/ops-ai';

const ops = OpsAI.fromLogin('builder');
const docs = ops.raw.documents;
// The closing file for Renata Vasquez and Owen Achebe's loan, kept in the folder the code runs in.
const packet = new Uint8Array(readFileSync('loan-packet.pdf')) as Uint8Array<ArrayBuffer>;
```

## Steps

### 1. Give the team a type for each kind of document in the packet

```python tab="Python" tab-group="language"
# A split can only name types the team has, so each kind of document in the packet gets a type first.
KINDS = ["promissory_note", "deed_of_trust", "guarantee", "closing_disclosure",
         "bank_statement", "pay_stub", "w2_form", "appraisal"]
for kind in KINDS:
    docs.document_types_create({"id": kind, "name": kind, "fields": [{"key": f"{kind}_ref", "type": "text"}]})
```

```ts tab="TypeScript" tab-group="language"
// A split can only name types the team has, so each kind of document in the packet gets a type first.
const kinds = ['promissory_note', 'deed_of_trust', 'guarantee', 'closing_disclosure', 'bank_statement', 'pay_stub', 'w2_form', 'appraisal'];
for (const kind of kinds) {
  await docs.document_types_create({ body: { id: kind, name: kind, fields: [{ key: `${kind}_ref`, type: 'text' }] } });
}
```

Expected: eight document types exist, each holding a single text field.

### 2. Upload the packet and start the split

```python tab="Python" tab-group="language"
# Files keeps one copy of the same bytes and a split belongs to its file, so a note after the PDF's end marker, which
# readers ignore, makes this upload its own and not the file whose split an earlier run moved pages in.
own = packet + f"\n% {uuid.uuid4().hex}\n".encode()
uploaded = ops.upload("harborline-loan-packet.pdf", own, mime="application/pdf", purpose="case_attachment")
split = docs.documents_start_split({"fileId": uploaded["id"]})
```

```ts tab="TypeScript" tab-group="language"
// Files keeps one copy of the same bytes and a split belongs to its file, so a note after the PDF's end marker, which
// readers ignore, makes this upload its own and not the file whose split an earlier run moved pages in.
const own = new Uint8Array([...packet, ...new TextEncoder().encode(`\n% ${crypto.randomUUID()}\n`)]);
const uploaded: any = await ops.files.upload('harborline-loan-packet.pdf', own, { mime: 'application/pdf', purpose: 'case_attachment' });
let split: any = await docs.documents_start_split({ body: { fileId: uploaded.id ?? uploaded.fileId } });
```

Expected: the call answers at once with a split that is not finished.

### 3. Read the split once the packet is cut into its documents

```python tab="Python" tab-group="language"
# The split finishes in the background, so ask again until it is done and every typed document has been read.
def reads_of(found):
    return {s["pages"][0]: s["extractionId"] for s in found["segments"] if s["typeId"]}


def settled(split_id, page=None, old=None):
    for _ in range(90):
        found = docs.documents_get_split(split_id)
        reads = reads_of(found)
        ready = found["status"] == "done" and reads and all(reads.values())
        # After a move the old read stays on the document until the new one finishes, so wait for its id to change.
        if ready and (page is None or reads.get(page) not in (None, old)):
            return found
        time.sleep(1)
    raise TimeoutError(split_id)


def cut(found):
    segments = sorted(found["segments"], key=lambda s: s["pages"][0])
    return [(s["typeId"], s["pages"][0], s["pages"][-1]) for s in segments]


LAYOUT = [("promissory_note", 1, 2), ("deed_of_trust", 3, 5), ("guarantee", 6, 7), ("closing_disclosure", 8, 10),
          ("bank_statement", 11, 11), ("bank_statement", 12, 12), ("bank_statement", 13, 13),
          ("bank_statement", 14, 14), ("bank_statement", 15, 15), ("bank_statement", 16, 16),
          ("pay_stub", 17, 17), ("pay_stub", 18, 18), ("w2_form", 19, 19), ("appraisal", 20, 21)]
split = settled(split["id"])
before = reads_of(split)
assert cut(split) == LAYOUT, cut(split)
```

```ts tab="TypeScript" tab-group="language"
// The split finishes in the background, so ask again until it is done and every typed document has been read.
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));
const readsOf = (found: any) => new Map<number, string>(found.segments.filter((s: any) => s.typeId).map((s: any) => [s.pages[0], s.extractionId]));
const cut = (found: any) => [...found.segments].sort((a: any, b: any) => a.pages[0] - b.pages[0]).map((s: any) => [s.typeId, s.pages[0], s.pages.at(-1)]);

async function settled(splitId: string, page?: number, old?: string): Promise<any> {
  for (let i = 0; i < 90; i++) {
    const found: any = await docs.documents_get_split({ path: { split_id: splitId } });
    const reads = readsOf(found);
    const ready = found.status === 'done' && reads.size > 0 && [...reads.values()].every(Boolean);
    // After a move the old read stays on the document until the new one finishes, so wait for its id to change.
    if (ready && (page === undefined || (reads.get(page) !== undefined && reads.get(page) !== old))) return found;
    await sleep(1000);
  }
  throw new Error(`split ${splitId} did not settle`);
}

const LAYOUT = [['promissory_note', 1, 2], ['deed_of_trust', 3, 5], ['guarantee', 6, 7], ['closing_disclosure', 8, 10],
  ['bank_statement', 11, 11], ['bank_statement', 12, 12], ['bank_statement', 13, 13], ['bank_statement', 14, 14],
  ['bank_statement', 15, 15], ['bank_statement', 16, 16], ['pay_stub', 17, 17], ['pay_stub', 18, 18],
  ['w2_form', 19, 19], ['appraisal', 20, 21]];
split = await settled(split.id);
const before = readsOf(split);
assert.deepEqual(cut(split), LAYOUT);
```

Expected: the split is done, and its fourteen documents hold the pages and type of each, with every document read.

### 4. Move page 12 into the bank statement before it

```python tab="Python" tab-group="language"
# A move sends the whole layout with the revision just read, so a colleague's save in between is refused, not overwritten.
moved = LAYOUT[:4] + [("bank_statement", 11, 12)] + LAYOUT[6:]
segments = [{"typeId": kind, "pages": list(range(first, last + 1))} for kind, first, last in moved]
docs.documents_move_pages(split["id"], {"revision": split["revision"], "segments": segments})
```

```ts tab="TypeScript" tab-group="language"
// A move sends the whole layout with the revision just read, so a colleague's save in between is refused, not overwritten.
const moved = [...LAYOUT.slice(0, 4), ['bank_statement', 11, 12], ...LAYOUT.slice(6)];
const pagesOf = (first: any, last: any) => Array.from({ length: last - first + 1 }, (_, i) => first + i);
const segments = moved.map(([typeId, first, last]) => ({ typeId, pages: pagesOf(first, last) }));
await docs.documents_move_pages({ path: { split_id: split.id }, body: { revision: split.revision, segments } });
```

Expected: the move is accepted, and the packet now holds thirteen documents.

### 5. Only the document that gained the page is read again

```python tab="Python" tab-group="language"
# The statement that gained page 12 is the only document whose pages changed, so it is the only one to be read again.
after = settled(split["id"], 11, before[11])
now = reads_of(after)
changed = sorted(page for page, read in now.items() if before.get(page) != read)
assert cut(after) == moved, cut(after)
assert changed == [11], changed
assert docs.documents_get_extraction(now[11])["status"] == "done"
```

```ts tab="TypeScript" tab-group="language"
// The statement that gained page 12 is the only document whose pages changed, so it is the only one to be read again.
const after = await settled(split.id, 11, before.get(11));
const now = readsOf(after);
const changed = [...now.keys()].filter((page) => before.get(page) !== now.get(page));
assert.deepEqual(cut(after), moved);
assert.deepEqual(changed, [11]);
const read: any = await docs.documents_get_extraction({ path: { extraction_id: now.get(11) } });
assert.equal(read.status, 'done');
```

Expected: the packet is cut as sent, the statement of pages 11 and 12 holds a new finished read, and the other twelve documents keep the reads they had.

## Gaps

| Product fix | Step | Tab | What is missing | Where |
|---|---|---|---|---|

## What proves it

> [!IMPORTANT]
> Step 3 fails when the packet is not cut into its fourteen documents with the pages and type of each: a split that only ends `done` passes neither. Step 5 fails when the saved layout is not the one sent, or when any document other than the one that gained page 12 holds a different read than before: a move that read everything again, or nothing, fails it.

## In the console

No console screen moves a page between the documents of a split today, so this page has no console steps. They are written when the page strip that does it ships.

## Details

| | |
|---|---|
| Services the run starts | platform, files and documents services and the team's model, which answers the loan packet from fixed rules |
| Names it makes | `harborline-loan-packet.pdf` |
