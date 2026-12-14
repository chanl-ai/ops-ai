# Start a run from a form

Status: draft. In this example, a person on the operations desk starts a card dispute workflow and a levy notice workflow from the Workflows list. Choosing one opens its form, the labels come from the schema's titles, the card type is a choice and the notice's file is uploaded or picked from Files, and the run receives the choice by its value and the file by its id. It assumes a signed-in builder; the console steps use the demo's card dispute and levy notice workflows, the SDK and CLI steps make their own.

| Use case | |
|---|---|
| Id | `uc-445` |
| Area | Console |
| Runs | Python, TypeScript, CLI; console steps in `scripts/test-uc-445-ui.mjs` |
| Run it | `make usecase-test UC=uc-445`; on staging `make usecase-test UC=uc-445 LAYER=<ui\|sdk\|cli> ENV=staging` |

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A person chooses a workflow and its form opens with titled labels, a choice for the card type and an upload or picker for the file | ui | 1-3 | 3 |
| S2 | A developer reads the same form from the trigger's schema and starts runs that receive the choice by its value and the file by its id | sdk | 1-3 | 3 |
| S3 | A developer reads the same form from the trigger's schema and starts runs that receive the choice by its value and the file by its id | cli | 1-3 | 3 |

## Who is in it

| Person | Role | Signs in as |
|---|---|---|
| James Richardson, who builds and starts the workflows | Builder | the `builder` profile |

## Before you start

The ui layer starts its own stack on the scripted model and signs in on the login page. The Python, TypeScript and CLI steps sign in as the builder profile on the stack `make up` started and make their own workflows and file. No real model is called.

```python tab="Python" tab-group="language"
from ops_ai import OpsAI

builder = OpsAI(profile="builder")
```

```ts tab="TypeScript"
import assert from 'node:assert/strict';
import { OpsAI } from '@chanl-ai/ops-ai';

const builder = new OpsAI({ profile: 'builder' });
const node = (id: string, type: string, name: string, parameters: object = {}) => ({ id, type, typeVersion: 1, name, parameters });
const link = (from: string, to: string) => ({ from: { node: from, port: 'payload' }, to: { node: to, port: 'in' } });
```

```bash tab="CLI"
set -euo pipefail
export OPS_PROFILE=builder
```

## Steps

### 1. The form is drawn from the trigger's schema

```python tab="Python" tab-group="language"
# The labels and the choice come from the schema's titles, so a builder names a field once and the form and the run agree.
SCHEMA = """
schemaVersion: 2
id: card_dispute_form
name: Card dispute
nodes:
- id: start
  type: ops.trigger.request
  typeVersion: 1
  name: Dispute received
  parameters:
    inputSchema:
      type: object
      required: [cardholder, ssnLast4]
      properties:
        cardholder: {type: string, title: Cardholder name}
        ssnLast4: {type: string, title: Last four digits of SSN}
        cardType:
          type: string
          title: Card type
          oneOf: [{const: debit, title: Debit card}, {const: credit, title: Credit card}]
- {id: done, type: ops.flow.end, typeVersion: 1, name: Logged, parameters: {outcome: logged}}
connections:
- {from: {node: start, port: payload}, to: {node: done, port: in}}
"""
builder.workflows.apply(SCHEMA)
builder.workflows.publish("card_dispute_form")
fields = builder.workflows.get_definition("card_dispute_form")["definition"]["nodes"][0]["parameters"]["inputSchema"]["properties"]
assert [f["title"] for f in fields.values()] == ["Cardholder name", "Last four digits of SSN", "Card type"]
assert [(c["const"], c["title"]) for c in fields["cardType"]["oneOf"]] == [("debit", "Debit card"), ("credit", "Credit card")]
```

```ts tab="TypeScript"
// The labels and the choice come from the schema's titles, so a builder names a field once and the form and the run agree.
await builder.workflows.apply({
  schemaVersion: 2,
  id: 'card_dispute_form',
  name: 'Card dispute',
  nodes: [
    node('start', 'ops.trigger.request', 'Dispute received', {
      inputSchema: {
        type: 'object',
        required: ['cardholder', 'ssnLast4'],
        properties: {
          cardholder: { type: 'string', title: 'Cardholder name' },
          ssnLast4: { type: 'string', title: 'Last four digits of SSN' },
          cardType: { type: 'string', title: 'Card type', oneOf: [{ const: 'debit', title: 'Debit card' }, { const: 'credit', title: 'Credit card' }] },
        },
      },
    }),
    node('done', 'ops.flow.end', 'Logged', { outcome: 'logged' }),
  ],
  connections: [link('start', 'done')],
});
await builder.workflows.publish('card_dispute_form');
const stored: any = await builder.workflows.getDefinition('card_dispute_form');
const fields = stored.definition.nodes[0].parameters.inputSchema.properties;
assert.deepEqual(Object.values(fields).map((f: any) => f.title), ['Cardholder name', 'Last four digits of SSN', 'Card type']);
assert.deepEqual(fields.cardType.oneOf.map((c: any) => [c.const, c.title]), [['debit', 'Debit card'], ['credit', 'Credit card']]);
```

```bash tab="CLI"
# The labels and the choice come from the schema's titles, so a builder names a field once and the form and the run agree.
cat > card-dispute.yaml <<'YAML'
schemaVersion: 2
id: card_dispute_form
name: Card dispute
nodes:
- id: start
  type: ops.trigger.request
  typeVersion: 1
  name: Dispute received
  parameters:
    inputSchema:
      type: object
      required: [cardholder, ssnLast4]
      properties:
        cardholder: {type: string, title: Cardholder name}
        ssnLast4: {type: string, title: Last four digits of SSN}
        cardType:
          type: string
          title: Card type
          oneOf: [{const: debit, title: Debit card}, {const: credit, title: Credit card}]
- {id: done, type: ops.flow.end, typeVersion: 1, name: Logged, parameters: {outcome: logged}}
connections:
- {from: {node: start, port: payload}, to: {node: done, port: in}}
YAML
opsai workflows --json apply card-dispute.yaml > /dev/null
opsai workflows --json publish card_dispute_form > /dev/null
opsai workflows export card_dispute_form --format json \
  | jq -e '.nodes[0].parameters.inputSchema.properties | ([.[].title] == ["Cardholder name","Last four digits of SSN","Card type"]) and ([.cardType.oneOf[].const] == ["debit","credit"])'
```

Expected: the form's fields carry their titles in order, and the card type is a choice of Debit card or Credit card. In the console the same schema opens as a form when the person chooses the workflow (checks 1a to 1c).

### 2. The run receives the choice by its value

```python tab="Python" tab-group="language"
# The form sends the choice by its value, so the run holds debit, not the words on the screen.
run = builder.workflows.run(
    "card_dispute_form",
    input={"cardholder": "Jordan Whitfield", "ssnLast4": "5555", "cardType": "debit"},
    mode="live",
    wait=True,
)
stored = builder.runs.get(run["id"])
assert run["status"] == "succeeded" and stored["input"]["cardType"] == "debit"
# The stored run masks a social security number, so the run page shows [SSN] and never the digits.
assert stored["input"]["ssnLast4"] == "[SSN]"
```

```ts tab="TypeScript"
// The form sends the choice by its value, so the run holds debit, not the words on the screen.
const run = await builder.workflows.run('card_dispute_form', {
  input: { cardholder: 'Jordan Whitfield', ssnLast4: '5555', cardType: 'debit' },
  mode: 'live',
  wait: true,
});
const kept: any = await builder.runs.get(run.id);
assert.ok(run.status === 'succeeded' && kept.input.cardType === 'debit');
// The stored run masks a social security number, so the run page shows [SSN] and never the digits.
assert.equal(kept.input.ssnLast4, '[SSN]');
```

```bash tab="CLI"
# The form sends the choice by its value, so the run holds debit, not the words on the screen.
echo '{"cardholder": "Jordan Whitfield", "ssnLast4": "5555", "cardType": "debit"}' > dispute.json
RUN=$(opsai workflows --json run card_dispute_form --input dispute.json --live --wait | jq -r .id)
# The stored run masks a social security number, so the run page shows [SSN] and never the digits.
opsai workflows --json inspect "$RUN" | jq -e '.status == "succeeded" and .input.cardType == "debit" and .input.ssnLast4 == "[SSN]"'
```

Expected: the run succeeded holding the card type `debit`, and its stored input holds `[SSN]` where the digits were (console check 1d).

### 3. A file reaches the run as its bare id

```python tab="Python" tab-group="language"
# The form uploads the file first and sends only its id, so the run never carries the bytes.
builder.workflows.apply("""
schemaVersion: 2
id: mailed_notice
name: Mailed notice
nodes:
- id: start
  type: ops.trigger.request
  typeVersion: 1
  name: Notice received
  parameters:
    inputSchema:
      type: object
      required: [fileId, from]
      properties:
        fileId: {type: string, title: Notice file, format: file}
        from: {type: string, title: Sender's email}
- {id: done, type: ops.flow.end, typeVersion: 1, name: Filed, parameters: {outcome: filed}}
connections:
- {from: {node: start, port: payload}, to: {node: done, port: in}}
""")
builder.workflows.publish("mailed_notice")
notice = builder.upload("levy-notice.txt", b"Levy notice for Jordan Whitfield", mime="text/plain", purpose="case_attachment")
run = builder.workflows.run("mailed_notice", input={"fileId": notice["id"], "from": "levies@courts.example"}, mode="live", wait=True)
assert notice["id"].startswith("fil_") and builder.runs.get(run["id"])["input"]["fileId"] == notice["id"]
```

```ts tab="TypeScript"
// The form uploads the file first and sends only its id, so the run never carries the bytes.
await builder.workflows.apply({
  schemaVersion: 2,
  id: 'mailed_notice',
  name: 'Mailed notice',
  nodes: [
    node('start', 'ops.trigger.request', 'Notice received', {
      inputSchema: {
        type: 'object',
        required: ['fileId', 'from'],
        properties: { fileId: { type: 'string', title: 'Notice file', format: 'file' }, from: { type: 'string', title: "Sender's email" } },
      },
    }),
    node('done', 'ops.flow.end', 'Filed', { outcome: 'filed' }),
  ],
  connections: [link('start', 'done')],
});
await builder.workflows.publish('mailed_notice');
const notice: any = await builder.files.upload('levy-notice.txt', new TextEncoder().encode('Levy notice for Jordan Whitfield'), { mime: 'text/plain', purpose: 'case_attachment' });
const filed = await builder.workflows.run('mailed_notice', { input: { fileId: notice.id, from: 'levies@courts.example' }, mode: 'live', wait: true });
const seen: any = await builder.runs.get(filed.id);
assert.ok(notice.id.startsWith('fil_') && seen.input.fileId === notice.id);
```

```bash tab="CLI"
# The form uploads the file first and sends only its id, so the run never carries the bytes.
cat > mailed-notice.yaml <<'YAML'
schemaVersion: 2
id: mailed_notice
name: Mailed notice
nodes:
- id: start
  type: ops.trigger.request
  typeVersion: 1
  name: Notice received
  parameters:
    inputSchema:
      type: object
      required: [fileId, from]
      properties:
        fileId: {type: string, title: Notice file, format: file}
        from: {type: string, title: "Sender's email"}
- {id: done, type: ops.flow.end, typeVersion: 1, name: Filed, parameters: {outcome: filed}}
connections:
- {from: {node: start, port: payload}, to: {node: done, port: in}}
YAML
opsai workflows --json apply mailed-notice.yaml > /dev/null
opsai workflows --json publish mailed_notice > /dev/null
echo "Levy notice for Jordan Whitfield" > levy-notice.txt
FILE=$(opsai files upload levy-notice.txt --purpose case_attachment --json | jq -r .id)
echo "{\"fileId\": \"$FILE\", \"from\": \"levies@courts.example\"}" > notice.json
RUN=$(opsai workflows --json run mailed_notice --input notice.json --live --wait | jq -r .id)
opsai workflows --json inspect "$RUN" | jq -e --arg f "$FILE" '($f | startswith("fil_")) and .input.fileId == $f'
```

Expected: the run holds the uploaded file's id and nothing else of it. In the console the same field is an upload and a picker of Files (checks 2a, 2b and 3).

## Gaps

None open.

## What proves it

> [!IMPORTANT]
> Step 2 fails when the run does not receive the card type by its value or the stored run shows the digits of the social security number. Step 3 fails when an uploaded file does not reach the run as its bare id. Console checks 1d and 2b hold the same two facts from the form.

## Details

| | |
|---|---|
| Services the run starts | platform, agents and files services and the workflow worker; no real model is called |
| Names it makes | `card_dispute_form`, `mailed_notice`, `levy-notice.txt` |
| Replaces | the old uc-445 doc, with the same console script. The SDK and CLI steps come from the workflows job page of the same use case. |
