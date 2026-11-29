# Read the tool call log

Status: current.

You can see every call your agents and workflows make to your systems, who made it, whether it ran or was refused, and
how each tool is doing over the last day. The log fills from real calls, so the numbers are not an estimate.

## When a customer asks what the agent did

A customer disputes an address change, or your risk team asks which agent touched a loan account last Tuesday. Without a
log, someone searches chat transcripts and each system's own audit trail, and still cannot say which run made the call
or whether anything was refused first.

Ops AI sends every tool call through one gateway, and the gateway records each one, including the calls it refuses.
You read the record in the console, or from the command line.

## The plan

<!-- site: steps -->
1. **Let a tool run**, from an agent, a workflow or a person's test.
2. **Open the log** and find the call by tool, caller or run.
3. **Read the row**: who asked, the decision, how the call ended and how long it took.
4. **Read a tool's activity** to see its counts over the last day and its calls per day.

## Try it

You need a role that may read the call log. A call appears when a tool runs, so run any tool first. [Build your first
tool](../build-your-first-tool.md) makes one, and [Connect an app to an agent](connect-an-app.md) uses it from chat.

| Step | Where | Expected |
|---|---|---|
| Open the log | **Govern › Activity › Tool calls** | Every call with its operation, caller, run, decision, status, latency and time. Model calls show in the same list, and the **Kind** filter separates them |
| Find one call | Search for the tool, the run or the case, or use the **Workflow**, **Approval** and **Status** filters | Only the calls that match |
| Read a refusal | **Govern › Activity › Tool calls**, with the **Status** filter set to denied. A denial comes from a change nobody approved, a call missing a required field, or a tool that no connected app provides | The call is logged as denied, and nothing left the gateway |
| Read a tool's activity | **Data › Tools**, open the tool, **Activity** tab | Calls and error rate over 24 hours, p95 latency (how long the slowest 5 percent of calls took), calls refused at the gateway, and calls per day for 14 days |

From the command line:

```bash
opsai tools calls --tool get_loan_account --limit 20
opsai tools call <call-id>
```

`calls` lists the log newest first. You can narrow it with `--tool`, or with `--thread`, which takes the id of the run you
want. `call` takes an id from that list and shows the one logged call in full.

Each step is tested end to end in [a tool call runs through the registry and is logged with its caller](../../usecases/tools-service/calls-through-the-registry.md)
and [a module's call counts and activity come from real calls](../../usecases/tools-service/module-traffic-from-real-calls.md).

## What success looks like

Every call has a row, refused ones too. A call's caller names the calling service, the agent and the run, and the
service comes from its signed token and never from what the caller sends. The counts add up: calls that reached your
system are either succeeded or failed, refusals count as denied, and if a caller retries a call it already made, the gateway returns the first result and doesn't count the retry. Counts cover the last 24 hours, and the chart covers 14 days in UTC.

## What happens without the log

Without the log, a refused write and a write that ran look the same from outside, and the error rate on a tool is
whatever someone remembers. You cannot show who made a call, so you cannot show who approved it.

## Limits

- The log's rows are tested through the API. In the browser, only a tool's **Activity** tab is tested, as part of a larger
  test that gives three tools to an agent. The **Tool calls** page itself has not been tested end to end yet.
- A refused call appears in the log and counts as denied. It doesn't count toward the tool's call count or its error rate.

## Next

<!-- site: cards -->
- **[Tools and apps](../apps.md)**: Apps, tools and their approval settings.
- **[Hold a write for approval](approve-a-write.md)**: Make changes wait for a person.
