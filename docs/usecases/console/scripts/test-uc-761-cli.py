"""uc-761, cli layer: docs/usecases/console/workflow-drafts-and-versions.md, steps 17, 18 and 21 to 24. A developer
runs `opsai workflows save-copy`, `diff` and `publish --working-copy` as a builder, then keeps an exported file and
applies it again and again while an admin edits the same workflow. Platform sign-in and agents-service.
No model is called."""

from __future__ import annotations

import copy
import json
import secrets
import tempfile
from pathlib import Path
from typing import Any

from apps_walk import AUTH, ops_cli
from usecase_harness import agents, check, finish, platform

WF = f"uc761_cli_{secrets.token_hex(3)}"
DEFINITION: dict[str, Any] = {
    "schemaVersion": 2,
    "id": WF,
    "name": "Claim intake",
    "nodes": [
        {"id": "start", "type": "ops.trigger.request", "typeVersion": 1, "name": "Claim filed", "parameters": {}},
        {"id": "fields", "type": "ops.data.set", "typeVersion": 1, "name": "Claim", "parameters": {"values": {"policy": "$.input.policy"}}},
        {"id": "done", "type": "ops.flow.end", "typeVersion": 1, "name": "Done", "parameters": {"outcome": "ok"}},
    ],
    "connections": [
        {"from": {"node": "start", "port": "payload"}, "to": {"node": "fields", "port": "in"}},
        {"from": {"node": "fields", "port": "out"}, "to": {"node": "done", "port": "in"}},
    ],
}


def written(name: str, body: dict[str, Any]) -> str:
    path = Path(tempfile.mkdtemp(prefix="uc761-cli-")) / f"{name}.json"
    path.write_text(json.dumps(body))
    return str(path)


with platform(), agents(env=AUTH):
    code, made = ops_cli("builder", "workflows", "apply", written("first", DEFINITION), options_first=True)
    ops_cli("builder", "workflows", "publish", WF, "--note", "First.", options_first=True)
    changed = copy.deepcopy(DEFINITION)
    changed["nodes"][1]["parameters"]["values"] = {"policy": "$.input.policy", "claimant": "$.input.name"}
    saved_code, saved = ops_cli("builder", "workflows", "save-copy", WF, written("changed", changed), options_first=True)
    diff_code, diff = ops_cli("builder", "workflows", "diff", WF, options_first=True)
    check(
        "17 `opsai workflows save-copy` saves the working copy and `diff` names the changed step",
        code == 0 and saved_code == 0 and diff_code == 0 and [s["id"] for s in diff["changed"]] == ["fields"],
        {"apply": code, "save": (saved_code, saved), "diff": (diff_code, diff)},
    )
    published_code, published = ops_cli("builder", "workflows", "publish", WF, "--note", "Second.", "--working-copy", options_first=True)
    shown_code, shown = ops_cli("builder", "workflows", "export", WF, "--format", "json", options_first=True)
    check(
        "18 `opsai workflows publish --working-copy` makes the next version live with the change",
        published_code == 0 and shown_code == 0 and "claimant" in json.dumps(shown),
        {"publish": (published_code, published), "export": shown_code},
    )

    # An exported file, kept and edited by the developer.
    file = Path(tempfile.mkdtemp(prefix="uc761-cli-")) / "kept.json"
    file.write_text(json.dumps(json.loads(shown)))

    def edited(claim: str) -> dict[str, Any]:
        """The kept file with the Claim step's claimant changed, its base left as the last command wrote it."""
        body = json.loads(file.read_text())
        body["nodes"][1]["parameters"]["values"]["claimant"] = claim
        return body

    def versions() -> int:
        return int(json.loads(ops_cli("builder", "workflows", "export", WF, "--format", "json", options_first=True)[1])["base"]["version"])

    def applied(path: str | Path, who: str = "builder") -> tuple[int, Any]:
        return ops_cli(who, "workflows", "apply", str(path), options_first=True)

    before = versions()
    file.write_text(json.dumps(edited("$.input.first")))
    unanswered = written("unanswered", json.loads(file.read_text()))
    one = applied(file)
    again = applied(file)
    lost = applied(unanswered)
    check(
        "21 an exported file is applied, applied again, and applied once more as if the first answer was lost: one version",
        [c for c, _ in (one, again, lost)] == [0, 0, 0]
        and [a["created"] for _, a in (one, again, lost)] == [True, False, False]
        and {a["version"] for _, a in (one, again, lost)} == {before + 1}
        and versions() == before + 1,
        {"first": one, "again": again, "after a lost answer": lost},
    )
    file.write_text(json.dumps(edited("$.input.second")))
    second = applied(file)
    check(
        "22 the same file is edited and applied again with no export between",
        second[0] == 0 and second[1]["version"] == before + 2 and json.loads(file.read_text())["base"]["version"] == before + 2,
        {"second": second},
    )
    copies = []
    for claim in ("$.input.third", "$.input.fourth"):
        file.write_text(json.dumps(edited(claim)))
        unanswered = written("unanswered-copy", json.loads(file.read_text()))
        for path in (str(file), unanswered):
            copies.append(ops_cli("builder", "workflows", "save-copy", WF, path, options_first=True)[0])
    check(
        "23 the file is saved as the working copy, edited and saved again, each save repeated as if its answer was lost",
        copies == [0, 0, 0, 0],
        {"exits": copies},
    )
    theirs = applied(written("theirs", edited("$.input.theirs") | {"name": "Claim intake, admin"}), who="admin")
    file.write_text(json.dumps(edited("$.input.fifth")))
    kept = file.read_text()
    late, late_copy = applied(file), ops_cli("builder", "workflows", "save-copy", WF, str(file), options_first=True)
    check(
        "24 once an admin has saved a newer version, `apply` and `save-copy` of the file are refused and store nothing",
        theirs[0] == 0
        and (late[0], late_copy[0]) == (3, 3)
        and "stale_base" in str(late[1])
        and versions() == before + 3
        and file.read_text() == kept,
        {"theirs": theirs, "apply": late, "save-copy": late_copy},
    )

finish()
