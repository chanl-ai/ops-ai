"""uc-996, sdk layer: docs/usecases/tools-service/a-tool-asks-first-at-once.md. A builder signed in through the Python SDK
turns on a published write's approval with the generated client (`ops.raw.tools.tool_modules_update_operation`; no
hand-written verb edits an operation), reads the module back, and finds no version to publish. Platform sign-in
(lib/main_chains.py bank_stack)."""

from __future__ import annotations

import time

from apps_walk import signed_sdk
from main_chains import bank_stack, publish_bank_module
from usecase_harness import check, finish

RUN = int(time.time())

with bank_stack() as s:
    from ops_ai import OpsError

    mid, _, write = publish_bank_module(s.gw, RUN, approval=False, team=s.who["builder"], security=s.who["security"])
    ops = signed_sdk("builder")
    before = ops.raw.tools.tool_modules_get(mid)
    op_id = next(o["id"] for o in before["operations"] if o["name"] == write)

    ops.raw.tools.tool_modules_update_operation(mid, op_id, {"requiresApproval": True})
    module = ops.raw.tools.tool_modules_get(mid)
    op = next(o for o in module["operations"] if o["id"] == op_id)
    staged = [c["detail"] for c in module["pendingChanges"] if c["operation"] == write]
    check(
        "1 the write asks a reviewer at once, on the same version, with nothing staged",
        op.get("approvalMode") == "reviewer" and module["version"] == before["version"] and not staged,
        (op.get("approvalMode"), module["version"], before["version"], staged),
    )

    try:
        ops.tools.publish_version(mid, "uc-996")
        refused: object = "published"
    except OpsError as exc:
        refused = (exc.status, str(exc))
    check(
        "2 there is no version to publish",
        isinstance(refused, tuple) and refused[0] == 400 and "There are no changes to publish." in refused[1],
        refused,
    )
finish()
