"""uc-996, cli layer: docs/usecases/tools-service/a-tool-asks-first-at-once.md. No CLI verb edits an operation, so the
builder turns on the write's approval with the Python SDK, then runs `opsai tools publish`: the command refuses with
the service's line, because a change that makes a tool ask more applies at once and leaves nothing to publish. Platform
sign-in (lib/main_chains.py bank_stack)."""

from __future__ import annotations

import time

from apps_walk import ops_cli, signed_sdk
from main_chains import bank_stack, publish_bank_module
from usecase_harness import check, finish

RUN = int(time.time())

with bank_stack() as s:
    mid, _, write = publish_bank_module(s.gw, RUN, approval=False, team=s.who["builder"], security=s.who["security"])
    ops = signed_sdk("builder")
    op_id = next(o["id"] for o in ops.raw.tools.tool_modules_get(mid)["operations"] if o["name"] == write)
    ops.raw.tools.tool_modules_update_operation(mid, op_id, {"requiresApproval": True})

    code, said = ops_cli("builder", "tools", "publish", mid, "--note", "uc-996")
    check(
        "1 opsai tools publish refuses with the service's line and a failing exit code",
        code != 0 and "There are no changes to publish." in str(said),
        (code, said),
    )
finish()
