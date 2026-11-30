# Cite the answer

Status: draft for review.

In this example we will make a lending policy knowledge base, write the hardship policy into it, and ask a question, so the answer names the document, the section and the version it came from. We ask a question nothing answers and get no passage, then replace the policy and see only the new version quoted. It assumes a signed-in builder in the team and nothing else: the knowledge base starts empty.

| Use case | |
|---|---|
| Id | `uc-080` |
| Area | Knowledge |
| Runs | Python, TypeScript, CLI; the PDF, scan, Changes and chat checks in `api.py`; console steps in `ui.mjs` |
| Run it | `make usecase-test UC=uc-080` |

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A builder makes a base that has an owner, writes a policy and the first passage names the document, section and version | sdk, cli | 1, 2 | 2 |
| S2 | A question nothing answers returns no passage, and a rewritten policy is quoted at its next version only | sdk, cli | 3, 4 | 4 |
| S3 | Uploaded PDFs are cited by page and section, a scan with no text fails with its reason, the Changes feed shows v1 to v2, and an agent not granted the base cannot open a thread on it | api | | api checks 1 to 9 |
| S4 | A department's PDF becomes a cited answer in the console: the citation opens the document on the cited page, and a second version shows on Changes | ui | | ui checks |

## Who is in it

| Person | Role | Signs in as |
|---|---|---|
| The lending policy owner | Builder | the `builder` profile |

## Before you start

```python tab="Python" tab-group="language"
from ops_ai import OpsAI
from ops_ai.errors import BadRequest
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
```

## Steps

### 1. Make a base that has an owner

```python tab="Python" tab-group="language"
# An answer needs someone who answers for it, so a base made without an owner is refused.
with pytest.raises(BadRequest) as refused:
    ops.knowledge.add_base("Lending policy")
assert refused.value.code == "collection_without_owner"

lending = ops.knowledge.add_base("Lending policy", owner="maya.okafor@harborpine.example")
```

```ts tab="TypeScript"
// An answer needs someone who answers for it, so a base made without an owner is refused.
await assert.rejects(ops.knowledge.addBase('Lending policy'), { code: 'collection_without_owner' });

const lending = await ops.knowledge.addBase('Lending policy', { owner: 'maya.okafor@harborpine.example' });
```

```bash tab="CLI"
# An answer needs someone who answers for it, so a base made without an owner is refused.
if refused=$(opsai kb create "Lending policy" 2>&1); then exit 1; fi
grep -q 'collection_without_owner' <<<"$refused"

LENDING=$(opsai kb create "Lending policy" --owner maya.okafor@harborpine.example --json | jq -r .id)
```

Expected: the base without an owner is refused with `collection_without_owner`; the one with an owner is made.

### 2. The answer names its document, section and version

```python tab="Python" tab-group="language"
# The first passage names where it came from, so a banker can open the policy and check the answer.
text = "## Eligibility\n\nA borrower who lost their job may defer up to three mortgage payments in a year."
ops.knowledge.add_page(lending["id"], "Mortgage Hardship Policy", text)

found = ops.knowledge.search({"kbIds": [lending["id"]], "question": "How many payments can a borrower who lost their job defer?"})
top = found["passages"][0]
assert (top["title"], top["version"]) == ("Mortgage Hardship Policy", "v1") and "three mortgage payments" in top["text"]
assert "Eligibility" in top["section"]
```

```ts tab="TypeScript"
// The first passage names where it came from, so a banker can open the policy and check the answer.
const text = '## Eligibility\n\nA borrower who lost their job may defer up to three mortgage payments in a year.';
await ops.knowledge.addPage(lending.id, 'Mortgage Hardship Policy', text);

const found = (await ops.knowledge.search({ kbIds: [lending.id], question: 'How many payments can a borrower who lost their job defer?' })) as any;
const top = found.passages[0];
assert.deepEqual([top.title, top.version], ['Mortgage Hardship Policy', 'v1']);
assert.match(top.text, /three mortgage payments/);
assert.match(top.section, /Eligibility/);
```

```bash tab="CLI"
# The first passage names where it came from, so a banker can open the policy and check the answer.
TEXT=$'## Eligibility\n\nA borrower who lost their job may defer up to three mortgage payments in a year.'
opsai kb add-text "$LENDING" --title "Mortgage Hardship Policy" --text "$TEXT" --json > /dev/null
opsai kb search "$LENDING" "How many payments can a borrower who lost their job defer?" --json \
  | jq -e '.passages[0] | .title == "Mortgage Hardship Policy" and .version == "v1" and (.section | contains("Eligibility"))'
```

Expected: the first passage is the policy's Eligibility section at version 1, quoting three payments.

### 3. A question nothing answers returns no passage

```python tab="Python" tab-group="language"
# A base that has no answer says so, instead of quoting its nearest page as if it were one.
nothing = ops.knowledge.search({"kbIds": [lending["id"]], "question": "What will the weather be in Lisbon tomorrow?"})
assert nothing["passages"] == []
```

```ts tab="TypeScript"
// A base that has no answer says so, instead of quoting its nearest page as if it were one.
const nothing = (await ops.knowledge.search({ kbIds: [lending.id], question: 'What will the weather be in Lisbon tomorrow?' })) as any;
assert.deepEqual(nothing.passages, []);
```

```bash tab="CLI"
# A base that has no answer says so, instead of quoting its nearest page as if it were one.
opsai kb search "$LENDING" "What will the weather be in Lisbon tomorrow?" --json | jq -e '.passages == []'
```

Expected: no passages.

### 4. A rewritten policy is quoted at its next version only

```python tab="Python" tab-group="language"
# The same title saves the next version, so a banker is never told the old rule.
newer = "## Eligibility\n\nA borrower who lost their job may defer up to six mortgage payments in a year."
ops.knowledge.add_page(lending["id"], "Mortgage Hardship Policy", newer)

found = ops.knowledge.search({"kbIds": [lending["id"]], "question": "How many payments can a borrower who lost their job defer?"})
assert {p["version"] for p in found["passages"]} == {"v2"}
assert "six mortgage payments" in found["passages"][0]["text"] and "three" not in " ".join(p["text"] for p in found["passages"])
```

```ts tab="TypeScript"
// The same title saves the next version, so a banker is never told the old rule.
const newer = '## Eligibility\n\nA borrower who lost their job may defer up to six mortgage payments in a year.';
await ops.knowledge.addPage(lending.id, 'Mortgage Hardship Policy', newer);

const again = (await ops.knowledge.search({ kbIds: [lending.id], question: 'How many payments can a borrower who lost their job defer?' })) as any;
assert.deepEqual([...new Set(again.passages.map((p: any) => p.version))], ['v2']);
assert.match(again.passages[0].text, /six mortgage payments/);
assert.ok(!again.passages.some((p: any) => /three/.test(p.text)));
```

```bash tab="CLI"
# The same title saves the next version, so a banker is never told the old rule.
NEWER=$'## Eligibility\n\nA borrower who lost their job may defer up to six mortgage payments in a year.'
opsai kb add-text "$LENDING" --title "Mortgage Hardship Policy" --text "$NEWER" --json > /dev/null
opsai kb search "$LENDING" "How many payments can a borrower who lost their job defer?" --json \
  | jq -e '([.passages[].version] | unique) == ["v2"] and (.passages[0].text | contains("six")) and ([.passages[].text | contains("three")] | any | not)'
```

Expected: every passage is version 2 and quotes six payments; the old rule is not returned.

## Gaps

None open.

## What proves it

> [!IMPORTANT]
> Step 4 fails if a replaced policy is still quoted: a passage at version 1, or the old count of payments, would be returned beside the new one. Api check 4 holds the same for PDFs by page, and the ui check on the citation opens the cited page of the document.

## In the console

The console steps run in `ui.mjs`, since a browser cannot run the code above.

| # | Step | Expected |
|---|---|---|
| 1 | Knowledge, New knowledge base | The base is made with the signed-in person as its owner |
| 2 | Add source, Files: upload the branch manual PDF, Create and sync | The source is made with the file by id and the PDF indexes |
| 3 | Search the knowledge list | The base is found |
| 4 | Chat with an agent granted only this base: ask the daily ATM limit, open Citation 1 and its document | The passage shows its page, section and version, and the document opens on the cited page |
| 5 | Put a second version of the PDF in Files, add it to the source and sync; open Knowledge, Changes, Decided | The change reads changed from v1 to v2 |

## Details

| | |
|---|---|
| Services the run starts | knowledge, files, documents and agents services on the scripted model; no provider is called |
| Names it makes | `Lending policy` |
| Replaces | uc-075 (folded in: its console script is `ui.mjs`; deleted, because it is this job's console layer) and the old uc-080 api script (its PDF, scan, Changes and chat checks are `api.py`; its owner, no-answer and second-version checks are steps 1, 3 and 4) |
