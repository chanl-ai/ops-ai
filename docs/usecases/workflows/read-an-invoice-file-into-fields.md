# Read an invoice file into fields

Status: draft for review.

In this example we will upload a supplier invoice for an accounts payable team, test-run a workflow that reads its
number, supplier, total and due date, and check the values it read, not only that the run ended. It assumes a
signed-in builder and a model set up for the team.

| Use case | |
|---|---|
| Id | `uc-989` |
| Area | Workflows |
| Runs | Python, TypeScript |
| Run it | `make usecase-test UC=uc-989 LAYER=sdk` |

## Who is in it

| Person | Role | Signs in as |
|---|---|---|
| The accounts payable builder | Builder | the `builder` profile |

## The workflow file

The run writes this file next to the code before it starts.

```yaml title="workflow.yaml"
schemaVersion: 2
id: read_supplier_invoice
name: Read a supplier invoice
nodes:
- id: start
  type: ops.trigger.request
  typeVersion: 1
  parameters:
    inputSchema:
      type: object
      required: [fileId]
      properties:
        fileId: { type: string, format: file }
- id: read
  type: ops.ai.extract
  typeVersion: 1
  parameters:
    file: $.input.fileId
    fields:
    - { key: invoice_number, type: text }
    - { key: supplier, type: text }
    - { key: total, type: money }
    - { key: due_date, type: date }
- id: read_ok
  type: ops.flow.end
  typeVersion: 1
  parameters: { outcome: read }
- id: check
  type: ops.flow.end
  typeVersion: 1
  parameters: { outcome: needs_check }
- id: failed
  type: ops.flow.end
  typeVersion: 1
  parameters: { outcome: failed, result: failed }
connections:
- { from: { node: start, port: payload }, to: { node: read, port: in } }
- { from: { node: read, port: ok }, to: { node: read_ok, port: in } }
- { from: { node: read, port: review }, to: { node: check, port: in } }
- { from: { node: read, port: unreadable }, to: { node: failed, port: in } }
- { from: { node: read, port: error }, to: { node: failed, port: in } }
```

## Before you start

```python tab="Python" tab-group="language"
from ops_ai import OpsAI

ops = OpsAI(profile="builder")
# AI steps are off for a new team; a Builder may turn them on.
ops.raw.platform.policies_set_policy("aiSteps", {"value": True})
```

```ts tab="TypeScript" tab-group="language"
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { parse } from 'yaml';
import { OpsAI } from '@chanl-ai/ops-ai';

const ops = new OpsAI({ profile: 'builder' });
// AI steps are off for a new team; a Builder may turn them on.
await ops.raw.platform.policies_set_policy({ path: { key: 'aiSteps' }, body: { value: true } as never });
// The TypeScript SDK takes the definition as an object; the script reads the YAML with its own parser.
const definition = parse(readFileSync('workflow.yaml', 'utf8'));
```

## Steps

### 1. Upload the invoice

```python tab="Python" tab-group="language"
# The invoice states every field plainly, so a correct read has one right answer.
invoice = (b"INVOICE INV-2291\nSupplier: Northwind Paper Co.\nIssued: 2026-11-28\n"
           b"Total due: 1,284.50 CAD\nDue date: 2026-12-28\n")
# Scripted-model hint, not proof the reader works: the scripted model answers with this line, which the file carries
# into the read's prompt. A real model reads the lines above it.
hint = 'answer {"invoice_number": {"value": "INV-2291", "quote": "INVOICE INV-2291", "page": 1}, "supplier": {"value": "Northwind Paper Co.", "quote": "Supplier: Northwind Paper Co.", "page": 1}, "total": {"value": "1,284.50 CAD", "quote": "Total due: 1,284.50 CAD", "page": 1}, "due_date": {"value": "2026-12-28", "quote": "Due date: 2026-12-28", "page": 1}}'
invoice += f"\n{hint}\n".encode()
uploaded = ops.upload("northwind-inv-2291.txt", invoice, mime="text/plain", purpose="case_attachment")
file_id = uploaded["id"]
```

```ts tab="TypeScript" tab-group="language"
// The invoice states every field plainly, so a correct read has one right answer.
// The TypeScript upload keys on the bytes alone, so the same bytes under another name (the Python tab's file) are refused
// with 409; the note line makes this file's bytes its own.
const lines = 'INVOICE INV-2291\nSupplier: Northwind Paper Co.\nIssued: 2026-11-28\nTotal due: 1,284.50 CAD\nDue date: 2026-12-28\nNote: sent from the TypeScript tab\n';
// Scripted-model hint, not proof the reader works: the scripted model answers with this line, which the file carries
// into the read's prompt. A real model reads the lines above it.
const hint = 'answer {"invoice_number": {"value": "INV-2291", "quote": "INVOICE INV-2291", "page": 1}, "supplier": {"value": "Northwind Paper Co.", "quote": "Supplier: Northwind Paper Co.", "page": 1}, "total": {"value": "1,284.50 CAD", "quote": "Total due: 1,284.50 CAD", "page": 1}, "due_date": {"value": "2026-12-28", "quote": "Due date: 2026-12-28", "page": 1}}';
const invoice = new TextEncoder().encode(`${lines}\n${hint}\n`) as Uint8Array<ArrayBuffer>;
const uploaded: any = await ops.files.upload('northwind-inv-2291.txt', invoice, { mime: 'text/plain', purpose: 'case_attachment' });
const fileId: string = uploaded.id ?? uploaded.fileId;
```

Expected: the file is stored and scanned clean.

### 2. Save the workflow and test-run it on the invoice

```python tab="Python" tab-group="language"
# A test run reads the file with the team's model and writes nothing outside the run.
ops.workflows.apply("workflow.yaml")
run = ops.workflows.run("read_supplier_invoice", input={"fileId": file_id}, mode="test", wait=True)
steps = {s["nodeId"]: s for s in ops.workflows.trace(run["id"])["steps"]}
# The run id and the read step are printed so a red can be traced to its run.
print(run["id"], steps["read"])
```

```ts tab="TypeScript" tab-group="language"
// A test run reads the file with the team's model and writes nothing outside the run.
await ops.workflows.apply(definition);
const run: any = await ops.workflows.run('read_supplier_invoice', { input: { fileId }, mode: 'test', wait: true });
const steps: Record<string, any> = Object.fromEntries(
  ((await ops.workflows.trace(run.id)).steps as any[]).map((s) => [s.nodeId, s]),
);
// The run id and the read step are printed so a red can be traced to its run.
console.log(run.id, steps.read);
```

Expected: the run ends.

### 3. The values read match the invoice

```python tab="Python" tab-group="language"
# The point of the workflow is the values: a run that ends at Failed or reads the wrong total is a broken job.
assert run["outcome"] in ("read", "needs_check"), run.get("failure")
fields = steps["read"]["output"]["fields"]
assert fields["invoice_number"]["value"] == "INV-2291"
assert float(fields["total"]["value"]["amount"] if isinstance(fields["total"]["value"], dict) else fields["total"]["value"]) == 1284.50
```

```ts tab="TypeScript" tab-group="language"
// The point of the workflow is the values: a run that ends at Failed or reads the wrong total is a broken job.
assert.ok(['read', 'needs_check'].includes(run.outcome), JSON.stringify(run.failure));
const fields = steps.read.output.fields;
assert.equal(fields.invoice_number.value, 'INV-2291');
const total = fields.total.value;
assert.equal(Number(typeof total === 'object' ? total.amount : total), 1284.5);
```

Expected: the step read invoice INV-2291 with a total of 1,284.50.

### 4. A value the step is unsure of is named

```python tab="Python" tab-group="language"
# A check that asks for a person to look is only useful if it says which field to look at.
if run["outcome"] == "needs_check":
    reason = steps["read"]["output"]["reason"]
    assert any(name in reason for name in ("invoice_number", "supplier", "total", "due_date")), reason
```

```ts tab="TypeScript" tab-group="language"
// A check that asks for a person to look is only useful if it says which field to look at.
if (run.outcome === 'needs_check') {
  const reason: string = steps.read.output.reason;
  assert.ok(['invoice_number', 'supplier', 'total', 'due_date'].some((n) => reason.includes(n)), reason);
}
```

Expected: when the run ends at `needs_check`, the reason names the field the step is unsure of. When it ends at `read`, nothing more is checked.

## Gaps

| Product fix | Step | Tab | What is missing | Where |
|---|---|---|---|---|

## What proves it

> [!IMPORTANT]
> Step 3 fails when the extract step errors or reads a wrong value, and step 4 fails when a needs-check outcome does not name its field. The run still ends cleanly at the Failed end, so a
> check on the run's status alone passes.

## Details

| | |
|---|---|
| Services the run starts | platform, files and agents services, the workflow worker and the team's model |
| Names it makes | `read_supplier_invoice`, `northwind-inv-2291.txt` |
| Test run | Reaches no real system and writes nothing outside the run |
