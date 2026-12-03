# Sort a support email and draft the reply

Status: draft for review.

In this example we will save a workflow that puts a support email in a category and drafts a reply, test-run it on a
billing complaint from an online bookshop's customer, and check what each AI step wrote, not only that the run ended.
It assumes a signed-in builder and a model set up for the team.

On the scripted model, which use-case runs use when no real model is approved, the Sort step's text carries a
scripted-model hint: an `answer {...}` line the scripted model returns as its answer. Steps 3 and 4 then check the
wiring (the category is stored, the run routes by it, and the draft is stored and shown), not that the classifier
works. Step 5 checks the classifier on a real model, with no hint.

| Use case | |
|---|---|
| Id | `uc-988` |
| Area | Workflows |
| Runs | Python |
| Run it | `make usecase-test UC=uc-988 LAYER=sdk` |

## Who is in it

| Person | Role | Signs in as |
|---|---|---|
| The support operations builder | Builder | the `builder` profile |

## The workflow file

The run writes this file next to the code before it starts.

```yaml title="workflow.yaml"
schemaVersion: 2
id: sort_and_draft_support_email
name: Sort a support email and draft the reply
nodes:
- id: start
  type: ops.trigger.request
  typeVersion: 1
  parameters:
    inputSchema:
      type: object
      required: [subject, body]
- id: sort
  type: ops.ai.classify
  typeVersion: 1
  parameters:
    # scriptedHint is empty on a real run; on the scripted model it is the answer the Sort step returns.
    text: "{$.input.body}\n\n{$.input.scriptedHint}"
    categories:
    - { name: billing, description: "Charges, refunds, invoices and payment problems" }
    - { name: technical, description: "Errors, sign-in trouble and features that do not work" }
- id: draft
  type: ops.ai.draft
  typeVersion: 1
  parameters:
    text: $.input.body
    instructions: Write a short, polite reply that names the invoice number and says a refund is being checked.
- id: drafted
  type: ops.flow.end
  typeVersion: 1
  parameters: { outcome: drafted }
- id: other
  type: ops.flow.end
  typeVersion: 1
  parameters: { outcome: not_billing }
- id: failed
  type: ops.flow.end
  typeVersion: 1
  parameters: { outcome: failed, result: failed }
connections:
- { from: { node: start, port: payload }, to: { node: sort, port: in } }
- { from: { node: sort, port: billing }, to: { node: draft, port: in } }
- { from: { node: sort, port: technical }, to: { node: other, port: in } }
- { from: { node: sort, port: otherwise }, to: { node: other, port: in } }
- { from: { node: sort, port: error }, to: { node: failed, port: in } }
- { from: { node: draft, port: ok }, to: { node: drafted, port: in } }
- { from: { node: draft, port: error }, to: { node: failed, port: in } }
```

## Before you start

```python tab="Python" tab-group="language"
from ops_ai import OpsAI

ops = OpsAI(profile="builder")
# AI steps are off for a new team; a Builder may turn them on.
ops.raw.platform.policies_set_policy("aiSteps", {"value": True})
```

## Steps

### 1. Save the workflow as a draft

```python tab="Python" tab-group="language"
# Saving the same file again changes nothing, so the run always uses this definition.
saved = ops.workflows.apply("workflow.yaml")
assert saved["workflowId"]
```

Expected: the draft is stored under its id.

### 2. Test-run a billing complaint

```python tab="Python" tab-group="language"
# A test run calls the model but reaches no real system, so nothing is sent to the customer.
email = {"subject": "Charged twice for order 5521", "body": "Hello, invoice INV-5521 was charged to my card twice "
         "this week. Please refund the second charge. Thanks, Ada"}
# Scripted-model hint, not proof the classifier works: the scripted model answers with this line. Step 5 has none.
hint = 'answer {"category": "billing", "confidence": 0.9, "reason": "A second charge on an invoice"}'
run = ops.workflows.run("sort_and_draft_support_email", input={**email, "scriptedHint": hint}, mode="test", wait=True)
steps = {s["nodeId"]: s for s in ops.workflows.trace(run["id"])["steps"]}
# The run id and the AI steps are printed so a red can be traced to its run.
print(run["id"], steps.get("sort"), steps.get("draft"))
```

Expected: the run ends. Which end it reached is checked in the next steps.

### 3. The category is stored and the run routes by it

```python tab="Python" tab-group="language"
# A run that ends is not enough: the sort step's answer has to be stored and choose the billing branch.
assert steps["sort"]["port"] == "billing", steps["sort"]
assert steps["sort"]["output"]["category"] == "billing"
assert steps["sort"]["output"]["modelUsed"]["alias"], steps["sort"]["output"]
```

Expected: the sort step succeeded, stored billing, left by the billing port and names the model alias it used.

### 4. The draft is stored and shown

```python tab="Python" tab-group="language"
# The billing branch reaches the draft step, and its answer is on the run for a reviewer to read.
assert run["outcome"] == "drafted", run.get("failure")
assert isinstance(steps["draft"]["output"]["body"], str), steps["draft"]
```

Expected: the run ended at `drafted`, and the draft step's answer is on the run.

### 5. On a real model, the email is sorted as billing and the draft names the invoice

```python tab="Python" tab-group="language"
import os

# Real model only: the scripted model has no way to sort text, so without an approved real call this step says so.
if os.environ.get("APPROVED_REAL_CALLS"):
    real = ops.workflows.run("sort_and_draft_support_email", input=email, mode="test", wait=True)
    found = {s["nodeId"]: s for s in ops.workflows.trace(real["id"])["steps"]}
    assert found["sort"]["output"]["category"] == "billing", found["sort"]
    assert real["outcome"] == "drafted", real.get("failure")
    assert "INV-5521" in found["draft"]["output"]["body"], found["draft"]
else:
    print("step 5 not run: it needs a real model (APPROVED_REAL_CALLS)")
```

Expected: on a real model, with no hint, the sort step chooses billing and the draft names invoice INV-5521.

## Gaps

| Product fix | Step | Tab | What is missing | Where |
|---|---|---|---|---|

## What proves it

> [!IMPORTANT]
> Step 3 fails when an AI step errors or its answer is not stored or routed, even though the run itself ends
> cleanly at the Failed end. A check on the run's status alone passes in that case. Step 5 is the only check that
> the classifier and the draft are right, and it runs only on a real model.

## Details

| | |
|---|---|
| Services the run starts | platform and agents services, the workflow worker and the team's model |
| Names it makes | `sort_and_draft_support_email` |
| Test run | Reaches no real system and sends nothing |
