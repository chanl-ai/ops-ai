# Turn on rerank and query rewrite

Status: draft for review.

In this example we will turn on rerank for a payments knowledge base, then query rewrite, so a hard question finds the right passage and every search says what was done to it. It assumes a signed-in builder who owns the base and a base with two pages in it.

| Use case | |
|---|---|
| Id | `uc-677` |
| Area | Knowledge |
| Runs | Python, TypeScript, CLI; console steps in their own script |
| Run it | `make usecase-test UC=uc-677` |

## Who is in it

| Person | Role | Signs in as |
|---|---|---|
| The payments knowledge owner | Builder | the `builder` profile |

The run gives each person a profile on a stack it starts for itself. Rerank and rewrite call a chat model; the run answers
their prompts from a scripted model, so no provider is called.

## Before you start

```python tab="Python" tab-group="language"
from ops_ai import OpsAI
from ops_ai.errors import BadRequest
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
```

## Steps

### 1. Search a new base

The owner writes two pages. A new base has rerank on and rewrite off, so the agents' search for "domestic wire" returns passages, says it reranked them and names no rewrite. The command line asks the Playground's query, which says the same.

```python tab="Python" tab-group="language"
payments = ops.knowledge.add_base("Payments", owner="maya@harborpine.example")
ops.knowledge.add_page(payments["id"], "Wire cutoff", "## Cutoff\n\nA domestic wire sent after 5 pm goes out the next business day.")
ops.knowledge.add_page(payments["id"], "Wire fees", "## Fees\n\nAn outgoing domestic wire costs 25 dollars.")

plain = ops.knowledge.search({"kbIds": [payments["id"]], "question": "domestic wire"})
assert plain["passages"]
assert plain["rerank"]["ran"] is True and "rewrite" not in plain
```

```ts tab="TypeScript"
const payments = await ops.knowledge.addBase('Payments', { owner: 'maya@harborpine.example' });
await ops.knowledge.addPage(payments.id, 'Wire cutoff', '## Cutoff\n\nA domestic wire sent after 5 pm goes out the next business day.');
await ops.knowledge.addPage(payments.id, 'Wire fees', '## Fees\n\nAn outgoing domestic wire costs 25 dollars.');

const plain = (await ops.knowledge.search({ kbIds: [payments.id], question: 'domestic wire' })) as Record<string, any>;
assert.ok(plain.passages.length);
assert.equal(plain.rerank.ran, true);
assert.ok(!('rewrite' in plain));
```

```bash tab="CLI"
PAYMENTS=$(opsai kb create Payments --owner maya@harborpine.example --json | jq -r .id)
opsai kb add-text "$PAYMENTS" --title "Wire cutoff" --text $'## Cutoff\n\nA domestic wire sent after 5 pm goes out the next business day.' --json > /dev/null
opsai kb add-text "$PAYMENTS" --title "Wire fees" --text $'## Fees\n\nAn outgoing domestic wire costs 25 dollars.' --json > /dev/null
opsai kb search "$PAYMENTS" "domestic wire" --json | jq -e '(.passages | length) > 0 and .rerank.ran == true and (has("rewrite") | not)'
```

Expected: passages, `rerank.ran` and no `rewrite`.

### 2. Turn rerank on

The owner turns rerank on with the model alias `default`. The Playground's query now follows the model's 0 to 10 scores and says it reranked; a passage scored under 1 is left out.

```python tab="Python" tab-group="language"
ops.raw.kb.knowledge_bases_update(payments["id"], {"retrieval": {"rerank": True, "queryModel": "default"}})

ranked = ops.raw.kb.knowledge_bases_query(payments["id"], {"question": "domestic wire"})
assert ranked["rerank"]["ran"] is True
assert ranked["passages"][0]["title"] == "Wire fees" and ranked["passages"][0]["reranked"] == 9
assert "reranked" not in ranked["passages"][-1] and ranked["rerank"]["dropped"] == 0
```

```ts tab="TypeScript"
await ops.raw.kb.knowledge_bases_update({
  path: { kb_id: payments.id },
  body: { retrieval: { rerank: true, queryModel: 'default' } } as never,
});

const ranked = (await ops.raw.kb.knowledge_bases_query({
  path: { kb_id: payments.id },
  body: { question: 'domestic wire' } as never,
})) as Record<string, any>;
assert.equal(ranked.rerank.ran, true);
assert.deepEqual([ranked.passages[0].title, ranked.passages[0].reranked], ['Wire fees', 9]);
assert.deepEqual([ranked.passages.at(-1).reranked ?? null, ranked.rerank.dropped], [null, 0]);
```

```bash tab="CLI"
opsai kb set "$PAYMENTS" --rerank on --query-model default --json > /dev/null
opsai kb search "$PAYMENTS" "domestic wire" --json \
  | jq -e '.rerank.ran == true and .passages[0].title == "Wire fees" and .passages[0].reranked == 9 and (.passages[-1] | has("reranked") | not) and .rerank.dropped == 0'
```

Expected: `rerank.ran`; Wire fees first, scored 9; the other page, which the scripted model's reply leaves out, follows with no score. A page the model scores under 1 is dropped and counted in `rerank.dropped`, 0 here.

### 3. Turn rerank off

The owner turns rerank off again. The Playground's query then keeps the fused order and names no `rerank` step.

```python tab="Python" tab-group="language"
ops.raw.kb.knowledge_bases_update(payments["id"], {"retrieval": {"rerank": False}})

unranked = ops.raw.kb.knowledge_bases_query(payments["id"], {"question": "domestic wire"})
assert unranked["passages"] and "rerank" not in unranked
assert all("reranked" not in p for p in unranked["passages"])
```

```ts tab="TypeScript"
await ops.raw.kb.knowledge_bases_update({
  path: { kb_id: payments.id },
  body: { retrieval: { rerank: false } } as never,
});

const unranked = (await ops.raw.kb.knowledge_bases_query({
  path: { kb_id: payments.id },
  body: { question: 'domestic wire' } as never,
})) as Record<string, any>;
assert.ok(unranked.passages.length);
assert.ok(!('rerank' in unranked));
assert.ok(unranked.passages.every((p: Record<string, any>) => !('reranked' in p)));
```

```bash tab="CLI"
opsai kb set "$PAYMENTS" --rerank off --json > /dev/null
opsai kb search "$PAYMENTS" "domestic wire" --json \
  | jq -e '(.passages | length) > 0 and (has("rerank") | not) and all(.passages[]; has("reranked") | not)'
```

Expected: passages, no `rerank` in the answer and no `reranked` score on any passage.

### 4. Turn rewrite on

The owner turns rerank off and rewrite on, with an instruction. A loosely worded question is rewritten before it searches, and the answer shows both forms.

```python tab="Python" tab-group="language"
ops.raw.kb.knowledge_bases_update(
    payments["id"],
    {"retrieval": {"rerank": False, "rewrite": "rewrite", "rewriteInstructions": "Use the bank's payment terms."}},
)

asked = ops.raw.kb.knowledge_bases_query(payments["id"], {"question": "how late can money leave"})
assert asked["rewrite"]["asked"] == "how late can money leave"
assert asked["rewrite"]["rewritten"] == "domestic wire cutoff"
assert asked["passages"][0]["title"] == "Wire cutoff"
```

```ts tab="TypeScript"
await ops.raw.kb.knowledge_bases_update({
  path: { kb_id: payments.id },
  body: { retrieval: { rerank: false, rewrite: 'rewrite', rewriteInstructions: "Use the bank's payment terms." } } as never,
});

const asked = (await ops.raw.kb.knowledge_bases_query({
  path: { kb_id: payments.id },
  body: { question: 'how late can money leave' } as never,
})) as Record<string, any>;
assert.equal(asked.rewrite.asked, 'how late can money leave');
assert.equal(asked.rewrite.rewritten, 'domestic wire cutoff');
assert.equal(asked.passages[0].title, 'Wire cutoff');
```

```bash tab="CLI"
opsai kb set "$PAYMENTS" --rerank off --rewrite rewrite --rewrite-instructions "Use the bank's payment terms." --json > /dev/null
opsai kb search "$PAYMENTS" "how late can money leave" --json \
  | jq -e '.rewrite.asked == "how late can money leave" and .rewrite.rewritten == "domestic wire cutoff" and .passages[0].title == "Wire cutoff"'
```

Expected: the question as asked and as searched, and the cutoff page first.

### 5. A rewrite mode that is not built is refused

```python tab="Python" tab-group="language"
with pytest.raises(BadRequest) as refused:
    ops.raw.kb.knowledge_bases_update(payments["id"], {"retrieval": {"rewrite": "expand"}})
assert refused.value.code == "invalid_retrieval"
```

```ts tab="TypeScript"
await assert.rejects(
  ops.raw.kb.knowledge_bases_update({ path: { kb_id: payments.id }, body: { retrieval: { rewrite: 'expand' } } as never }),
  { code: 'invalid_retrieval' },
);
```

```bash tab="CLI"
# opsai takes only off and rewrite for --rewrite, so the service's refusal is shown with an instruction that is too long.
if opsai kb set "$PAYMENTS" --rewrite-instructions "$(printf 'x%.0s' $(seq 1001))" --json 2> refused.txt; then exit 1; fi
grep -q invalid_retrieval refused.txt
```

Expected: refused with `invalid_retrieval`. `opsai kb set --rewrite` takes only `off` and `rewrite`, so the command line
shows the same refusal with a rewrite instruction over 1,000 characters.

## What proves it

> [!IMPORTANT]
> Step 2 fails if the Playground's query ignores the model's scores: the first passage stays the fused order and
> `reranked` is missing. It was seen failing that way (`assert [2, 9] == [9, 2]`) with the reranked sort replaced by
> the fused order.

## In the console

The console steps run in their own script, since a browser cannot run the code above.

| # | Step | Expected |
|---|---|---|
| 1 | Knowledge, Payments, Retrieval tab: turn Rerank on, name alias `default`, save | One PATCH with `rerank: true` |
| 2 | Playground: ask "domestic wire" | The trace says a model re-ordered 2 passages on default and shows a Rerank score of 10 column with 9 first |

![The Retrieval tab with Rerank on, 1440 wide](https://opsai.chanl.ai/docs/usecases/knowledge/media/uc-677-retrieval-rerank-1440.png)
![The same tab, 390 wide](https://opsai.chanl.ai/docs/usecases/knowledge/media/uc-677-retrieval-rerank-390.png)
![The Playground trace with the Reranked column, 1440 wide](https://opsai.chanl.ai/docs/usecases/knowledge/media/uc-677-playground-reranked-1440.png)
![The same trace, 390 wide](https://opsai.chanl.ai/docs/usecases/knowledge/media/uc-677-playground-reranked-390.png)
![Turning rerank on and asking the Playground](https://opsai.chanl.ai/docs/usecases/knowledge/media/uc-677-rerank.gif)

`OPS_USECASE_MEDIA=1 make usecase-test UC=uc-677 LAYER=ui` writes the pictures and the clip here. The script checks that the
clip is under 15 s and 2 MB.

## Details

| | |
|---|---|
| Services the run starts | knowledge, files and documents services, and a scripted chat model (models service on the fake OpenAI from `services/kb-service/tests/fixtures/rerank-and-rewrite-fake-openai`) |
| Console script | `docs/usecases/kb-service/scripts/test-uc-677-ui.mjs` |
| Replaces | `test-uc-677-sdk.py`, deleted; `test-uc-677-api.py` keeps the api layer |
