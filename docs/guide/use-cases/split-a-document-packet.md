# Split a document packet

Status: current.

<!-- new-page-reason: checked reading-settings.md (one document per read), answer-from-documents.md (knowledge bases) and the two SDK pages (verb lists); none covers one PDF that holds several documents -->

If one scanned PDF holds a whole loan packet (bank statements, pay stubs, a W-2) and you need each document read
with its own type, this guide shows you how to split the file, check where the cuts fell, and fix the ones that are
wrong. Splitting runs through the API, the SDKs and the CLI. The console has no screen for it yet.

A split finds each document in the file, names its type from the document types your team has, and lists its pages. It
then reads each document with that type, using only that document's pages. You see one row per document, with how sure
the split is that the document starts where it says. A document the split is unsure of waits for you instead of being
read on a guess.

## The plan

<!-- site: steps -->
1. **Start the split** on a file, with the document types it may name.
2. **Wait until it is done.** The split runs in the background, so the call answers at once and you read the result
   afterwards.
3. **Read the rows.** Each row is a document: its type, its pages, how sure the split is, and the state of its read.
4. **Fix a cut** that is wrong by saving the whole layout again. Only the documents you changed are read again.
5. **Open a document's read** to see its fields, the same read you get from [reading a file](../reading-settings.md).

## Before you start

| You need | Why |
|---|---|
| A file already in Files, and its id | A split works on a stored file |
| One document type per kind of document in the packet, such as `bank_statement`, `pay_stub` and `w2` | The split can only name your team's types |
| A role that may read documents, such as Builder | Starting a split needs `documents.run`; moving pages needs `documents.edit` |
| Permission to read the file | Every call checks it, as Files does |

## Split from the CLI or SDK

The example packet has seven pages: four of a bank statement, two of a pay stub and one W-2.

<!-- site: steps -->
1. **Start the split.** The call answers `202` with a split in state `queued`. Name the types the split may use, or
   leave them out to let it use any type your team has.
2. **Wait for `done`.** Read the split again until its state is `done` or `failed`. When it is `done`, each row shows a
   read state: `queued` or `done` for a document being read or read, `review` for one waiting for you, `failed` for
   one whose read did not finish.
3. **Read the rows.** The CLI prints the split's state, revision and page count, then one line per document.

```bash tab="CLI"
SPLIT=$(opsai documents split "$FILE" --types bank_statement,pay_stub,w2 --json | jq -r .id)
opsai documents split show "$SPLIT"
```

```python tab="Python"
import time

docs = ops.raw.documents
split = docs.documents_start_split({"fileId": file_id, "typeIds": ["bank_statement", "pay_stub", "w2"]})
while split["status"] in ("queued", "running"):
    time.sleep(2)
    split = docs.documents_get_split(split["id"])
for s in split["segments"]:
    print(s["typeId"], s["pages"], s["confidence"], s["readState"])
```

```ts tab="TypeScript"
const docs = ops.raw.documents;
let split: any = await docs.documents_start_split({ body: { fileId, typeIds: ['bank_statement', 'pay_stub', 'w2'] } });
while (['queued', 'running'].includes(split.status)) {
  await new Promise((r) => setTimeout(r, 2000));
  split = await docs.documents_get_split({ path: { split_id: split.id } });
}
for (const s of split.segments) console.log(s.typeId, s.pages, s.confidence, s.readState);
```

Expected: the split is `done` with three rows. Their pages are 1 to 4, 5 and 6, and 7, and their types are the bank
statement, the pay stub and the W-2. The CLI's first line reads like `split spl_… done revision 1 pages 7`, and each
row after it starts with the type id.

Asking again for the same file, with the same types, returns the split you already have. A split that failed starts
again under the same id.

## Read what the split decided

| Field of a row | What it tells you |
|---|---|
| `typeId` | The document type, or empty for pages that fit no type (the CLI prints `uncategorized`) |
| `pages` | Every page of the document, counted from 1 |
| `confidence` | `high` when the quote the split took from the document's first page is on that page word for word, `medium` when it is there once case, spacing and curly quotes are ignored, `low` when it is not found |
| `readState` | `queued`, `done` or `failed` for the read of that document; `review` for one waiting for you; `not_read` before any read |
| `extractionId` | The read shown for the document. Open it with `opsai documents extraction <id>` |

A `high` or `medium` document is read at once. A `low` one, and pages that fit no type, wait in `review` until a
person decides. A document you set yourself counts as `high`.

## Fix a cut

Save the whole layout again: every page in exactly one document, each with a type from your team or none. Name the
`revision` you read. If someone saved the split after you opened it, the call answers `409` and writes nothing, so open
the split again and redo your change on what is there now.

```bash tab="CLI"
opsai documents split move "$SPLIT" --revision 1 \
  --segments '[{"typeId":"bank_statement","pages":[1,2,3]},{"typeId":"pay_stub","pages":[4,5,6]},{"typeId":"w2","pages":[7]}]'
```

```python tab="Python"
split = docs.documents_move_pages(split["id"], {
    "revision": split["revision"],
    "segments": [
        {"typeId": "bank_statement", "pages": [1, 2, 3]},
        {"typeId": "pay_stub", "pages": [4, 5, 6]},
        {"typeId": "w2", "pages": [7]},
    ],
})
```

```ts tab="TypeScript"
split = await docs.documents_move_pages({
  path: { split_id: split.id },
  body: {
    revision: split.revision,
    segments: [
      { typeId: 'bank_statement', pages: [1, 2, 3] },
      { typeId: 'pay_stub', pages: [4, 5, 6] },
      { typeId: 'w2', pages: [7] },
    ],
  },
});
```

Expected: the answer is the split at revision 2 with three documents. A document whose type and pages did not change
keeps its read and is not read again. Each document you changed is read again, and keeps showing its earlier read until
the new one finishes. Pages read before with the same type version are looked up, not read twice.

To read one document yourself, such as a `low` one you checked or one whose read failed, send
`documents_read_segment` with the split and the document's id. A document with no type is refused (422, `no_type`);
give it a type with a move first.

## React when a split ends

When a split ends, done or failed, documents-service reports one event, `split.finished`, with the split's id as its
key.

| Field | Value |
|---|---|
| `splitId` | The split's id |
| `fileId` | The file that was split |
| `status` | `done` or `failed` |
| `documents` | How many documents were found (0 when it failed) |
| `errorCode` | Why it failed, empty when it is `done` |

<!-- site: sequence source caption="A split from the call to the event: the call answers at once and the event reports the end" -->
1. **You → Documents**: Start a split on a file
   - The answer is `202` and the split is `queued`.
2. **Documents → Agents**: Reports `split.finished` once the documents are found, or the split fails
   - The reads of the documents start after this, so a read can still be running.
3. **Agents → Workflow**: Wakes a **Wait for** step parked on that event

The event wakes a **Wait for** step that is parked on it. In the step, put `split.finished` in **Or an event** and the
split's id in **Event match**. The run goes on with the event's fields as the step's answer. Nothing else listens for
it: no handler is shipped, and a team's own workflow is never a handler, so the event does not start a workflow or an
agent. With no step waiting it is recorded as `unhandled`. No workflow step or agent tool starts a split. The API, the SDKs and the CLI do.

The event reports the end of the split, not of each read. To know a document's read is finished, read the split again
and check its `readState`.

## Who can do what

| You want to | Permission | Held by default by |
|---|---|---|
| Start a split | `documents.run` | Admin, Builder, Reviewer, Viewer |
| Show a split | `documents.view` | Admin, Builder, Reviewer, Viewer |
| Move pages, or read one document | `documents.edit` | Admin, Builder, Reviewer, Viewer |

A chat user holds none of these. Every call also checks that you may read the file, so a file kept for knowledge needs
`knowledge.view` as well, and without it the call is refused (403 or 404, as Files answers) for show, move and a read of
one document. [Who opens a file](../teams-and-access.md#who-opens-a-file) has the details.

## Limits

- A file over 200 pages fails with `too_many_pages` and says how many pages it has. Split a smaller part of the file.
- A team with no document types gets `no_types`. Add a type first ([Read documents into fields](../reading-settings.md)).
- If the split's answer leaves a page out or counts one twice, it is asked once more. If the second answer is also
  wrong the split fails with `partition_invalid` and says to try again or read the file whole. Ask again, or read
  the file as one document.
- A move needs a `done` split, and every page of the file in exactly one document. A page missing or repeated, or a type
  that is not your team's, is refused (422, `partition_invalid`).
- A move is refused (409) when the split changed after the `revision` you sent, and when the split is not done.
- A model that is busy, out of budget, or answers in a form that cannot be read fails the split with the reason in
  `error`. Ask again to start it again.

## Next

<!-- site: cards -->
- [Read documents into fields](../reading-settings.md): Set the reading tier and the checks each document type uses.
- [Answer from your documents](answer-from-documents.md): Put a manual into a knowledge base instead.
