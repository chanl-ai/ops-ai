# Read a filled-in form without asking the model

Status: draft for review.

In this example we will upload a member's enrolment form that a person filled in on screen, read it into the eight fields member services wants, and check that every value came from the form itself, with the form field named as its source, and that the model was not asked. It assumes a signed-in builder and a team that can read files.

| Use case | |
|---|---|
| Id | `uc-1002` |
| Area | Files and documents |
| Runs | Python, TypeScript; the API and console steps in their own scripts |
| Run it | `make usecase-test UC=uc-1002` |

## Who is in it

| Person | Role | Signs in as |
|---|---|---|
| The member services builder | Builder | the `builder` profile |

## Before you start

The form is the enrolment sample kept with the reader's tests. Its answers (Marisol Okonkwo-Reyes, policy PL-90385217) were typed into the form's fields; the page's own text holds only the labels, so a read of the text alone finds none of them. A team that sets nothing sees personal data masked, and a masked phone number and email would hide whether each value came from the form, so the team shows personal data in full for this example. A Builder may change that setting for the team.

```python tab="Python" tab-group="language"
from pathlib import Path

from ops_ai import OpsAI

ops = OpsAI.from_login("builder")
docs = ops.raw.documents
# Masking is on until the team turns it off; this read is about where each value came from, so the values must show.
ops.raw.platform.policies_set_policy("aiStepsMaskPersonalData", {"value": False})
# The sample is found from the folder the code runs in, the way a person picks a file from their own folder.
SAMPLE = "packages/ops_ingest/tests/fixtures/form.pdf"
form = next(p / SAMPLE for p in [Path.cwd(), *Path.cwd().parents] if (p / SAMPLE).exists()).read_bytes()
```

```ts tab="TypeScript" tab-group="language"
import assert from 'node:assert/strict';
import { existsSync, readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { OpsAI } from '@chanl-ai/ops-ai';

const ops = OpsAI.fromLogin('builder');
const docs = ops.raw.documents;
// Masking is on until the team turns it off; this read is about where each value came from, so the values must show.
await ops.raw.platform.policies_set_policy({ path: { key: 'aiStepsMaskPersonalData' }, body: { value: false } as never });
// The sample is found from the folder the code runs in, the way a person picks a file from their own folder.
const SAMPLE = 'packages/ops_ingest/tests/fixtures/form.pdf';
let root = process.cwd();
while (!existsSync(join(root, SAMPLE)) && dirname(root) !== root) root = dirname(root);
const form = new Uint8Array(readFileSync(join(root, SAMPLE))) as Uint8Array<ArrayBuffer>;
```

## Steps

### 1. Upload the form

```python tab="Python" tab-group="language"
# Files keeps one copy per team and scans it before anything reads it.
uploaded = ops.upload("harborpine-enrolment-form.pdf", form, mime="application/pdf", purpose="case_attachment")
file_id = uploaded["id"]
```

```ts tab="TypeScript" tab-group="language"
// Files keeps one copy per team and scans it before anything reads it.
const uploaded: any = await ops.files.upload('harborpine-enrolment-form.pdf', form, { mime: 'application/pdf', purpose: 'case_attachment' });
const fileId: string = uploaded.id ?? uploaded.fileId;
```

Expected: the file is stored and scanned clean.

### 2. Read it into the member's fields

```python tab="Python" tab-group="language"
# Each field is named the way the form names it, and the two that are not plain text say so.
KINDS = {"date_of_birth": "date", "received_date": "date", "consent": "boolean"}
KEYS = ["form_id", "full_name", "date_of_birth", "policy_number", "phone", "email", "received_date", "consent"]
fields = [{"key": k, "type": KINDS.get(k, "text")} for k in KEYS]
started = docs.documents_extract({"fileId": file_id, "fields": fields, "ocr": False})
# The stored read is what the console opens, so the checks below look at that.
read = docs.documents_get_extraction(started["id"])
print(read["id"], read["status"], read["path"])
```

```ts tab="TypeScript" tab-group="language"
// Each field is named the way the form names it, and the two that are not plain text say so.
const kinds: Record<string, string> = { date_of_birth: 'date', received_date: 'date', consent: 'boolean' };
const keys = ['form_id', 'full_name', 'date_of_birth', 'policy_number', 'phone', 'email', 'received_date', 'consent'];
const fields = keys.map((key) => ({ key, type: kinds[key] ?? 'text' }));
const started: any = await docs.documents_extract({ body: { fileId, fields, ocr: false } });
// The stored read is what the console opens, so the checks below look at that.
const read: any = await docs.documents_get_extraction({ path: { extraction_id: started.id } });
console.log(read.id, read.status, read.path);
```

Expected: the read is done.

### 3. Every value is the one typed into the form

```python tab="Python" tab-group="language"
# A read that went to the model would see only the labels on the page, so the typed answers would be missing.
typed = {"form_id": "WX-4471-B", "full_name": "Marisol Okonkwo-Reyes", "date_of_birth": "1987-03-14",
         "policy_number": "PL-90385217", "phone": "+1 415 555 0142", "email": "m.okonkwo@example.org",
         "received_date": "2026-02-19", "consent": True}
assert read["path"] == "form", read["path"]
assert {k: v["value"] for k, v in read["fields"].items()} == typed
assert {v["status"] for v in read["fields"].values()} == {"found"}
```

```ts tab="TypeScript" tab-group="language"
// A read that went to the model would see only the labels on the page, so the typed answers would be missing.
const typed = { form_id: 'WX-4471-B', full_name: 'Marisol Okonkwo-Reyes', date_of_birth: '1987-03-14', policy_number: 'PL-90385217', phone: '+1 415 555 0142', email: 'm.okonkwo@example.org', received_date: '2026-02-19', consent: true };
assert.equal(read.path, 'form');
assert.deepEqual(Object.fromEntries(Object.entries(read.fields).map(([k, v]: [string, any]) => [k, v.value])), typed);
assert.equal(Object.values(read.fields).every((f: any) => f.status === 'found'), true);
```

Expected: the read took the form's path, so the model was asked nothing, and all eight values are found.

### 4. Each value names the form field it came from

```python tab="Python" tab-group="language"
# The console shows where a value came from; for a form it is the form field's name, where a model's read has a quote.
policy = read["fields"]["policy_number"]["citation"]
assert (policy["kind"], policy["name"], policy["page"]) == ("form_field", "policy_number", 1)
assert {v["citation"]["kind"] for v in read["fields"].values()} == {"form_field"}
```

```ts tab="TypeScript" tab-group="language"
// The console shows where a value came from; for a form it is the form field's name, where a model's read has a quote.
const policy = read.fields.policy_number.citation;
assert.deepEqual([policy.kind, policy.name, policy.page], ['form_field', 'policy_number', 1]);
assert.equal(Object.values(read.fields).every((f: any) => f.citation.kind === 'form_field'), true);
```

Expected: every field's citation is a form field, and the policy number's names its field and page.

## Gaps

| Product fix | Step | Tab | What is missing | Where |
|---|---|---|---|---|

## What proves it

> [!IMPORTANT]
> Step 3 fails when the form's typed answers are not read: a read of the page text alone finds the labels and none of the values, and takes the model's path. Step 4 fails when a value does not name the form field it came from. A read that only ends `done` passes neither.

## In the console

The console steps run in their own script, since a browser cannot run the code above; it turns the same setting off for the team first. The API steps, including a form that names only some of the fields, are in the script for that layer.

| # | Step | Expected |
|---|---|---|
| 1 | Files, open the form, Preview | Each field of the read is listed with its value |
| 2 | Select the policy number, at 1440 and at 390 wide | The row says Form field and policy_number, and shows no quote |

## Details

| | |
|---|---|
| Services the run starts | platform, files and documents services and the team's model |
| Names it makes | `harborpine-enrolment-form.pdf` |
| Setting it changes | the team's `aiStepsMaskPersonalData`, turned off |
