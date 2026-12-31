# Split a document packet

Status: current.

<!-- new-page-reason: checked reading-settings.md (one document per read), answer-from-documents.md (knowledge bases) and the two SDK pages (verb lists); none covers one PDF that holds several documents -->

If one scanned PDF holds a whole loan packet (bank statements, pay stubs, a W-2) and you need each document read
with its own type, this guide shows you how to split the file, check where the cuts fell, and fix the ones that are
wrong. Splitting runs through the API, the SDKs and the CLI. The console has no screen for it yet.

A split asks a model where each document starts, names each document's type from the document types your team has, and
lists its pages. It then reads each document with that type, using only that document's pages. You see one row per
document, along with how confident the split is that the document starts on the page it names. If the split is unsure
about a document, that document waits for you instead of being read on a guess.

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
| A file in **Data Gateway › Files**, and its id from the file's page | A split works on a stored file |
| One document type per kind of document in the packet, such as `bank_statement`, `pay_stub` and `w2` | The split can only name your team's types |
| A role with `documents.run` and `documents.edit`, such as Builder | Starting a split needs `documents.run`, and saving a layout needs `documents.edit` |
| Permission to read the file | Every call checks it, as Files does |

## Split from the CLI or SDK

The samples use `$FILE`, `file_id` and `fileId` for your file's id, and `ops` for the client from the
[Python](../../sdk/python.md) or [TypeScript](../../sdk/typescript.md) SDK page. The example packet has seven pages:
four of a bank statement, two of a pay stub and one W-2.

The start call answers `202` with a split in state `queued`. Name the types the split may use, or leave them out to let
it use any type your team has. Then read the split again until its state is `done` or `failed`.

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
if split["status"] == "failed":
    raise RuntimeError(split["error"]["code"])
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
if (split.status === 'failed') throw new Error(split.error.code);
for (const s of split.segments) console.log(s.typeId, s.pages, s.confidence, s.readState);
```

The CLI's `show` command reads the split once, so run it again until its first line says `done` or `failed`.

Expected: when the split finishes, it is `done` and has three rows: the bank statement on pages 1 to 4, the pay stub on
pages 5 and 6, and the W-2 on page 7. The CLI's first line reads like `split spl_… done revision 1 pages 7`, and each row
after it starts with the type id.

Asking again for the same file, with the same types, returns the split you already have. A split that failed starts
again under the same id.

## Read what the split decided

| Field of a split | What it tells you |
|---|---|
| `status` | `queued`, `running`, `done` or `failed` |
| `current` | False once the file has a newer version. The split can still be read, and no longer changed |
| `revision` | 1 once the split is done, then 1 higher each time you save a layout |
| `pageCount` | The pages in the file, once they are counted |
| `error` | The `code` and `message` of a failed split, empty otherwise |
| `segments` | One row per document |

| Field of a row | What it tells you |
|---|---|
| `id` | The document's id inside this split |
| `typeId` | The document type, or empty for pages that fit no type (the CLI prints `uncategorized`) |
| `pages` | Every page of the document, counted from 1 |
| `confidence` | `high` when the quote the split took from the document's first page is on that page word for word, `medium` when it is there once case, spacing and curly quotes are ignored, `low` when it is not found |
| `readState` | `queued`, `done` or `failed` for the read of that document; `review` for one waiting for you; `not_read` before any read |
| `extractionId` | The read shown for the document. Open it with `opsai documents extraction <id>` |

A `high` or `medium` document is read at once. A `low` one, and pages that fit no type, wait in `review` until a
person decides. A document whose cut you saved yourself counts as `high`.

## Fix a cut

To correct a cut, save the whole layout again. Every page must sit in exactly one document, and each document has one
of your team's types, or `null` for none. Send the `revision` you read. If someone else saved the split after you
opened it, the call answers `409` and writes nothing, so open the split again and repeat your change on the current
layout.

Suppose the split ended the bank statement a page early and put page 4 with the pay stub. This call puts page 4 back in
the bank statement:

```bash tab="CLI"
opsai documents split move "$SPLIT" --revision 1 \
  --segments '[{"typeId":"bank_statement","pages":[1,2,3,4]},{"typeId":"pay_stub","pages":[5,6]},{"typeId":"w2","pages":[7]}]'
```

```python tab="Python"
split = docs.documents_move_pages(split["id"], {
    "revision": split["revision"],
    "segments": [
        {"typeId": "bank_statement", "pages": [1, 2, 3, 4]},
        {"typeId": "pay_stub", "pages": [5, 6]},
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
      { typeId: 'bank_statement', pages: [1, 2, 3, 4] },
      { typeId: 'pay_stub', pages: [5, 6] },
      { typeId: 'w2', pages: [7] },
    ],
  },
});
```

Expected: the answer is the split at revision 2 with three documents. The W-2 keeps its read, because its type and
pages did not change. The bank statement and the pay stub are read again, and each keeps showing its earlier read until
the new one finishes. Pages already read with the same type version are looked up, so they are not read a second time.

## Read one document

To read one document yourself, such as a `low` one you checked or one whose read failed, call `documents_read_segment`
with the split's id and the document's `id`. The CLI has no command for it. A document with no type is refused (422,
`no_type`), so save a layout that gives it a type first.

```python tab="Python"
split = docs.documents_read_segment(split["id"], split["segments"][0]["id"])
```

```ts tab="TypeScript"
split = await docs.documents_read_segment({ path: { split_id: split.id, segment_id: split.segments[0].id } });
```

## Find a split from its file

If you have the file's id and not the split's, list the file's splits. The newest comes first. When the file gets a
newer version, its earlier splits stay in the list with `current` set to false.

```bash tab="CLI"
opsai documents splits --file "$FILE"
```

```python tab="Python"
for s in docs.documents_file_splits(file_id=file_id)["data"]:
    print(s["id"], s["status"], s["current"])
```

```ts tab="TypeScript"
const splits: any = await docs.documents_file_splits({ query: { fileId } });
for (const s of splits.data) console.log(s.id, s.status, s.current);
```

## Compare the documents

Documents in one packet often state the same thing, such as an employer or an income. This call lists the fields that
two or more documents hold under the same key with values that do not agree, and gives each value with its document and
page.

```bash tab="CLI"
opsai documents differences "$SPLIT"
```

```python tab="Python"
for d in docs.documents_split_differences(split["id"])["differences"]:
    print(d["label"], [(v["typeId"], v["page"], v["value"]) for v in d["values"]])
```

```ts tab="TypeScript"
const found: any = await docs.documents_split_differences({ path: { split_id: split.id } });
for (const d of found.differences) console.log(d.label, d.values.map((v: any) => [v.typeId, v.page, v.value]));
```

Amounts, rates and dates are compared by value, so `$6,400.00` and `6400` agree. Text is compared without case and
extra spaces. Empty fields and the rows of a list are left out, and `documentsRead` says how many finished reads were
compared. A value a person typed has no page. If your team sees personal data masked, a field with a masked value names
its documents and pages and no value.

## React when a split ends

When a split ends, whether it is done or failed, Ops AI reports one event, `split.finished`, with the split's id as its
key.

| Field | Value |
|---|---|
| `splitId` | The split's id |
| `fileId` | The file that was split |
| `status` | `done` or `failed` |
| `documents` | How many documents were found (0 when it failed) |
| `errorCode` | Why it failed, empty when it is `done` |

The event wakes a **Wait for** step that is waiting on it. In that step, enter `split.finished` in **Or an event** and
the split's id in **Event match**, and the run continues with the event's fields as the step's answer. Nothing else
listens for this event. No handler ships with it, and a team's own workflow cannot act as one, so the event does not
start a workflow or an agent. If no step is waiting, the event is recorded as `unhandled`. Only the API, the SDKs and the
CLI can start a split. No workflow step or agent tool can.

The event reports the end of the split, not of each read, and it is reported before the reads start. To know a
document's read is finished, read the split again and check its `readState`. Asking again for a failed split reuses its
id, and an event whose key is already recorded keeps its first payload, so a step woken by the event for a retry
receives the earlier failed result. After a retry, read the split itself.

## Who can do what

Admin, Builder, Reviewer and Viewer hold all three permissions. `documents.run` starts a split, `documents.view` shows
it, and `documents.edit` saves a layout or reads one document. A Chat user holds none of them.

Every call also checks that you may read the file. A file kept for knowledge needs `knowledge.view` as well, and without
it showing a split, saving a layout and reading one document are refused with 403 and `role_required`. [Who opens a
file](../teams-and-access.md#who-opens-a-file) has the details.

## Limits

- A file over 200 pages fails with `too_many_pages` and says how many pages it has. Split a smaller part of the file.
- Starting a split on a team with no document types is refused (400, `validation_failed`). Add a type first
  ([Read documents into fields](../reading-settings.md)).
- If the model's answer leaves a page out or counts one twice, the split asks once more. If the second answer is also
  wrong, the split fails with `partition_invalid` and suggests trying again or reading the file whole.
- Saving a layout needs a `done` split and every page of the file in exactly one document. A page missing or repeated,
  or a type that is not your team's, is refused (422, `partition_invalid`). A split of an earlier version of the file
  is refused (409, `conflict`): split the file again. A split that is not `done`, or that changed
  after the `revision` you sent, is refused (409).
- If the model is busy, out of budget, or answers in a form that cannot be read, the split fails and puts the reason in
  `error`. Ask again to start it again.

## Next

<!-- site: cards -->
- [Read documents into fields](../reading-settings.md): Set the reading tier and the checks each document type uses.
- [Answer from your documents](answer-from-documents.md): Put a manual into a knowledge base instead.
