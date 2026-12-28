# Try a document type before you save it

Status: current.

In this example we will change what a loan offer letter is read with, see on two real letters which values the change would move and what the try costs, and find the saved version and the stored values as they were. It assumes a signed-in builder in a team with no type for offer letters yet.

| Use case | |
|---|---|
| Id | `uc-1403` |
| Area | Files and documents |
| Runs | Python, TypeScript; the console steps in their own script |
| Run it | `make usecase-test UC=uc-1403` |

## Who is in it

| Person | Role | Signs in as |
|---|---|---|
| The lending operations lead | Builder | the `builder` profile |

## Before you start

Two offer letters from Harbor & Pine Bank. Each is addressed to a person and offers the loan to their company, so a reader asked for the borrower can take the wrong one.

```text title="alder-street-offer.txt"
Harbor & Pine Bank, Small Business Lending
14 December 2026

Dear Marisol Quintero,

We are pleased to offer Alder Street Bakery LLC an equipment loan.
Loan amount: $480,000.00
Term: 84 months
```

```text title="northline-offer.txt"
Harbor & Pine Bank, Small Business Lending
16 December 2026

Dear Devon Hartley,

We are pleased to offer Northline Cycles LLC a line of credit.
Loan amount: $75,000.00
Term: 12 months
```

A try shows the values it reads, so it does not run in a team that hides personal data. A team that sets nothing hides it; a Builder may change that for the team. The team's model answers from fixed rules written for these two letters, so this page proves what the product does around the model, not how accurate the model is.

```python tab="Python" tab-group="language"
import time
from pathlib import Path

from ops_ai import OpsAI

ops = OpsAI.from_login("builder")
docs = ops.raw.documents
# A try would show the values it reads, so the team has to show personal data first.
ops.raw.platform.policies_set_policy("aiStepsMaskPersonalData", {"value": False})
```

```ts tab="TypeScript" tab-group="language"
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { OpsAI } from '@chanl-ai/ops-ai';

const ops = OpsAI.fromLogin('builder');
const docs = ops.raw.documents;
// A try would show the values it reads, so the team has to show personal data first.
await ops.raw.platform.policies_set_policy({ path: { key: 'aiStepsMaskPersonalData' }, body: { value: false } as never });
```

## Steps

### 1. Save the type and read the first letter with it

```python tab="Python" tab-group="language"
# The first version says nothing about who the borrower is, and the letter opens with a person's name.
fields = [{"key": "borrower", "label": "Borrower", "type": "text"}, {"key": "amount", "label": "Loan amount", "type": "money"}]
docs.document_types_create({"id": "offer_letter", "name": "Offer letter", "fields": fields})
letters = {n: ops.upload(n, Path(n).read_bytes(), mime="text/plain", purpose="case_attachment")["id"]
           for n in ("alder-street-offer.txt", "northline-offer.txt")}
bakery, cycles = letters.values()
stored = docs.documents_extract({"fileId": bakery, "documentTypeId": "offer_letter"})
assert stored["fields"]["borrower"]["value"] == "Marisol Quintero", stored["fields"]
```

```ts tab="TypeScript" tab-group="language"
// The first version says nothing about who the borrower is, and the letter opens with a person's name.
const fields = [{ key: 'borrower', label: 'Borrower', type: 'text' }, { key: 'amount', label: 'Loan amount', type: 'money' }] as never;
await docs.document_types_create({ body: { id: 'offer_letter', name: 'Offer letter', fields } });
const upload = async (name: string) => ((await ops.files.upload(name, new Uint8Array(readFileSync(name)) as Uint8Array<ArrayBuffer>, { mime: 'text/plain', purpose: 'case_attachment' })) as any).id as string;
const bakery = await upload('alder-street-offer.txt');
const cycles = await upload('northline-offer.txt');
const stored: any = await docs.documents_extract({ body: { fileId: bakery, documentTypeId: 'offer_letter' } });
assert.equal(stored.fields.borrower.value, 'Marisol Quintero');
```

Expected: the read names the person the letter is addressed to, which is the mistake to fix.

### 2. Find the files the type has read, and what a try would cost

```python tab="Python" tab-group="language"
# Files the type has read are worth trying first: they hold values to compare with.
assert [f["fileId"] for f in docs.document_types_read_files("offer_letter")["files"]] == [bakery]
# The cost is asked for on its own, so nothing runs before a person has seen it.
cost = docs.document_types_try_estimate("offer_letter", files=2)
assert (cost["calls"], cost["maxCalls"]) == (4, 16) and cost["estimatedCost"], cost
```

```ts tab="TypeScript" tab-group="language"
// Files the type has read are worth trying first: they hold values to compare with.
const readBefore: any = await docs.document_types_read_files({ path: { type_id: 'offer_letter' } });
assert.deepEqual(readBefore.files.map((f: any) => f.fileId), [bakery]);
// The cost is asked for on its own, so nothing runs before a person has seen it.
const cost: any = await docs.document_types_try_estimate({ path: { type_id: 'offer_letter' }, query: { files: 2 } });
assert.deepEqual([cost.calls, cost.maxCalls], [4, 16]);
assert.ok(cost.estimatedCost);
```

Expected: the first letter is listed. Two readers read each file, so two files take four model calls, and up to 16 when the readers differ or a value is read again, with their price.

### 3. Try new instructions on both letters

```python tab="Python" tab-group="language"
# The changed version goes with the request and is not saved; the reads finish in the background, so ask until they are done.
told = {"fields": fields, "instructions": "The borrower is the company the loan is for, not the person the letter is addressed to."}
tried = docs.document_types_start_try("offer_letter", {"version": told, "fileIds": [bakery, cycles]})
for _ in range(60):
    if tried["status"] == "done":
        break
    time.sleep(1)
    tried = docs.document_types_get_try("offer_letter", tried["id"])
counts = tried["counts"]
assert (counts["changedValues"], counts["changedFiles"], counts["firstReads"], counts["notRead"]) == (1, 1, 1, 0), tried
```

```ts tab="TypeScript" tab-group="language"
// The changed version goes with the request and is not saved; the reads finish in the background, so ask until they are done.
const told = { fields, instructions: 'The borrower is the company the loan is for, not the person the letter is addressed to.' };
let tried: any = await docs.document_types_start_try({ path: { type_id: 'offer_letter' }, body: { version: told, fileIds: [bakery, cycles] } });
for (let i = 0; i < 60 && tried.status !== 'done'; i++) {
  await new Promise((r) => setTimeout(r, 1000));
  tried = await docs.document_types_get_try({ path: { type_id: 'offer_letter', try_id: tried.id } });
}
const { changedValues, changedFiles, firstReads, notRead } = tried.counts;
assert.deepEqual([changedValues, changedFiles, firstReads, notRead], [1, 1, 1, 0]);
```

Expected: one value changes in one letter, and the other letter is read for the first time.

### 4. See the old value beside the new one

```python tab="Python" tab-group="language"
# A letter the type never read has nothing to compare with, so its count of changes is empty, not zero.
first, second = tried["files"]
borrower = first["records"][0]["fields"]["borrower"]
assert (borrower["stored"], borrower["value"], borrower["changed"]) == ("Marisol Quintero", "Alder Street Bakery LLC", True), borrower
assert first["records"][0]["fields"]["amount"]["changed"] is False
assert second["changedValues"] is None
assert second["records"][0]["fields"]["borrower"]["value"] == "Northline Cycles LLC"
```

```ts tab="TypeScript" tab-group="language"
// A letter the type never read has nothing to compare with, so its count of changes is empty, not zero.
const [first, second] = tried.files;
const { borrower, amount } = first.records[0].fields;
assert.deepEqual([borrower.stored, borrower.value, borrower.changed], ['Marisol Quintero', 'Alder Street Bakery LLC', true]);
assert.equal(amount.changed, false);
assert.equal(second.changedValues, null);
assert.equal(second.records[0].fields.borrower.value, 'Northline Cycles LLC');
```

Expected: the borrower moves from the person to the company, the loan amount stays, and the second letter shows its values alone.

### 5. Nothing was saved

```python tab="Python" tab-group="language"
# Trying is safe only if the type and the letters' own values are what they were before it.
assert docs.document_types_get("offer_letter")["latestVersion"] == 1
assert docs.documents_get_extraction(stored["id"])["fields"]["borrower"]["value"] == "Marisol Quintero"
assert [f["fileId"] for f in docs.document_types_read_files("offer_letter")["files"]] == [bakery]
```

```ts tab="TypeScript" tab-group="language"
// Trying is safe only if the type and the letters' own values are what they were before it.
const after: any = await docs.document_types_get({ path: { type_id: 'offer_letter' } });
assert.equal(after.latestVersion, 1);
const kept: any = await docs.documents_get_extraction({ path: { extraction_id: stored.id } });
assert.equal(kept.fields.borrower.value, 'Marisol Quintero');
const readAfter: any = await docs.document_types_read_files({ path: { type_id: 'offer_letter' } });
assert.deepEqual(readAfter.files.map((f: any) => f.fileId), [bakery]);
```

Expected: the type is still at version 1, the first letter keeps its stored value, and the second letter does not count as read.

## What proves it

> [!IMPORTANT]
> Step 3 fails when a try reads with the saved version in place of the one sent, because the borrower is then the same person twice and no value changes. Step 5 fails when a try saves a version or a read.

## In the console

The console steps run in their own script, on the same two letters.

| # | Step | Expected |
|---|---|---|
| 1 | Data, Document types, Offer letter, Edit | Try is off until something on the page changes |
| 2 | Write the instructions, press Try, open Add file | The letter the type has read comes first and says so |
| 3 | Add both letters | The cost is shown, and nothing has run yet |
| 4 | Run | One value changes in 1 of 2 files; the first letter shows Marisol Quintero under Now and Alder Street Bakery LLC under With your changes |
| 5 | Press the second letter | Its values show with no Now column |
| 6 | Close, change the page and press Try, at 390 wide | The result is still there and says the page changed after it; the type is still at version 1 |

## Details

| | |
|---|---|
| Services the run starts | platform, files and documents services and the team's model, which answers the offer letters from fixed rules |
| Names it makes | the type `offer_letter`; `alder-street-offer.txt`, `northline-offer.txt` |
| Setting it changes | the team's `aiStepsMaskPersonalData`, turned off |
