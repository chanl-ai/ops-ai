# A tool asks first at once

Status: current. Id: `uc-996`. Service: `tools-service`. Layers: api, sdk, cli.

Short title: A tool asks first at once

## Story

As a builder, I want a change that makes a published tool ask more before it runs to apply at once, so that I can
stop a risky write today without waiting for Security to review a new version.

## People

| Person | Role | Does what |
|---|---|---|
| James Richardson | builder, Operations | owns the module and changes its write's approval |
| Sam Adeyemi | admin, Security | approves the module's first review in setup |

## In this example

In this example James turns on approval for a published write (`freeze_account_…`) and adds a second approver. Both
apply at once on the same version, and there is nothing to publish. Going back to one approver asks less, so it is
staged for Security. It assumes the module was reviewed and published once, with the write's approval off.

The design is [tool lifecycle](../../architecture/tool-lifecycle.md); the rule is in
[roles and permissions](../../architecture/roles-and-permissions.md).

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | James turns on a write's approval and adds a second approver; both apply at once | api | 1, 2 | 2 |
| S2 | James finds no version to publish after a stricter change | api | 3 | 3 |
| S3 | James goes back to one approver and it waits for Security | api | 4 | 4 |
| S4 | James makes the change with the Python SDK and reads the module back | sdk | 1, 2 | 1 |
| S5 | `opsai tools publish` says there is nothing to publish | cli | 1 | 1 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL and OPA | `make db-up` |
| platform-service's dev seed | James (builder) on Operations, Sam (admin) on Security; password `northfield-demo` |
| A published module with one write, approval off | api: the builder makes the run's own module on the first host of the workspace's allow-list (`GET /v1/egress/hosts`), Security approves its review, and the admin deletes it in a finally. sdk and cli: `publish_bank_module(..., approval=False)` on `bank_stack()` in `lib/main_chains.py` |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | James turns on the write's approval (`requiresApproval: true`) | 200; the write asks a reviewer; the module's version is unchanged; no line is staged for it |
| 2 | He sets two approvers | 200; two approvers; still nothing staged |
| 3 | He publishes a version | 400 "There are no changes to publish." |
| 4 | He sets one approver again | 200; "Approvers 2 → 1" is staged as a change for Security |
| sdk 1 | Through `ops.raw.tools.tool_modules_update_operation`, then `tool_modules_get` | the write asks a reviewer on the same version with nothing staged |
| sdk 2 | `ops.tools.publish_version` | `OpsError` 400 "There are no changes to publish." |
| cli 1 | After the SDK change, `opsai tools publish <module>` | exits non-zero and prints "There are no changes to publish." |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `tools-service/scripts/test-uc-996-api.py` | written, runs on CI |
| sdk | `tools-service/scripts/test-uc-996-sdk.py` | written, runs on CI |
| cli | `tools-service/scripts/test-uc-996-cli.py` | written, runs on CI |

## Open

No CLI verb edits an operation, so the CLI script makes the change with the SDK first.

## Non-vacuous check

Step 1 fails on a service that stages every approval change: the write's line would be staged and the step's "nothing
staged" check would fail, as `tests/test_tool_approval_mode.py` did before this change. Step 4 shows the same route
still stages a looser change, so steps 1 and 2 cannot pass on a route that never stages.
