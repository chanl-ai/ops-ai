# Sort a support email and draft the reply

Status: draft for review.

In this example we will save a workflow that puts a support email in a category and drafts a reply, test-run it on a
billing complaint from an online bookshop's customer, and check what each AI step wrote, not only that the run ended.
It assumes a signed-in builder and a model set up for the team.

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
    text: $.input.body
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
run = ops.workflows.run("sort_and_draft_support_email", input=email, mode="test", wait=True)
steps = {s["nodeId"]: s for s in ops.workflows.trace(run["id"])["steps"]}
# The run id and the AI steps are printed so a red can be traced to its run.
print(run["id"], steps.get("sort"), steps.get("draft"))
```

Expected: the run ends. Which end it reached is checked in the next steps.

### 3. The email is sorted as billing

```python tab="Python" tab-group="language"
# A run that ends is not enough: the sort step has to pick the category a person would.
assert steps["sort"]["port"] == "billing", steps["sort"]
assert steps["sort"]["output"]["category"] == "billing"
```

Expected: the sort step succeeded and chose billing.

### 4. The draft is a reply to this email

```python tab="Python" tab-group="language"
# The draft must name the invoice, so a reviewer can send it without rewriting it.
assert run["outcome"] == "drafted", run.get("failure")
assert "INV-5521" in steps["draft"]["output"]["body"]
```

Expected: the run ended at `drafted`, and the draft names invoice INV-5521.

## Gaps

| Product fix | Step | Tab | What is missing | Where |
|---|---|---|---|---|
| Classify and Draft steps answer on staging | 3, 4 | Python | Every Classify and Draft step on staging fails with "The answer did not have the shape that was asked for" | card: bugs-workflows |

## What proves it

> [!IMPORTANT]
> Step 3 fails when an AI step errors or picks the wrong category, even though the run itself ends cleanly at the
> Failed end. A check on the run's status alone passes in that case.

## Details

| | |
|---|---|
| Services the run starts | platform and agents services, the workflow worker and the team's model |
| Names it makes | `sort_and_draft_support_email` |
| Test run | Reaches no real system and sends nothing |
