"""`opsai workflows apply` on the version a file was exported at, by failure mode: an exported file applied later
names no version, so the service cannot refuse it once someone saved a newer draft; a refused apply does not say which
version is newer or who saved it, or is sent again."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from ops_ai import OpsAI
from ops_ai._io import load_definition
from ops_ai.cli import main

WID = "normalize_support_request"
DEFINITION = {
    "schemaVersion": 2,
    "id": WID,
    "name": "Normalize a support request",
    "nodes": [{"id": "start", "type": "ops.trigger.request", "typeVersion": 1}],
}
DIGEST = "d" * 64
# What GET /v1/workflows/definitions/{id} answers for the newest version, as far as export reads it.
STORED = {
    "workflowId": WID,
    "name": DEFINITION["name"],
    "version": 4,
    "digest": DIGEST,
    "definition": DEFINITION,
    "saveBase": {"version": 4, "digest": DIGEST},
}


def _acting_through(monkeypatch: pytest.MonkeyPatch, handler: Any) -> None:
    """Every `opsai workflows` call in the test is answered by `handler`."""
    http = httpx.Client(transport=httpx.MockTransport(handler))
    ops = OpsAI(api_key="ok_test", base_url="https://ops.test", team="team_a", http=http)
    monkeypatch.setattr("ops_ai._cli.workflows.client", lambda _ns: ops)


def _ok(data: Any, status: int = 200) -> httpx.Response:
    return httpx.Response(status, json={"success": True, "data": data})


def test_cli_apply_of_an_exported_file_names_the_version_and_digest_it_was_exported_at(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    seen: list[httpx.Request] = []

    def handler(r: httpx.Request) -> httpx.Response:
        seen.append(r)
        if r.method == "GET":
            return _ok(STORED)
        return _ok({"workflowId": WID, "version": 5, "digest": "e" * 64, "created": True, "warnings": []}, 201)

    _acting_through(monkeypatch, handler)
    assert main(["workflows", "export", WID]) == 0
    file = tmp_path / "workflow.yaml"
    file.write_text(capsys.readouterr().out)
    seen.clear()
    assert main(["workflows", "apply", str(file)]) == 0
    # The file alone carries what it was read at: apply reads nothing before it writes.
    assert [(r.method, r.url.path.endswith("/v1/workflows/definitions")) for r in seen] == [("POST", True)], seen
    body = json.loads(seen[0].content)
    assert (body.get("baseVersion"), body.get("baseDigest")) == (4, DIGEST), body
    sent = body["definition"] if body.get("definition") is not None else load_definition(body["yaml"])
    assert sent == DEFINITION, "the definition is applied as it was exported, the base apart from it"


def test_cli_apply_refused_as_stale_exits_3_naming_the_newer_version_and_who_saved_it_and_asks_once(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    seen: list[httpx.Request] = []
    refused = {
        "code": "stale_base",
        "message": "The draft was saved after it was read; reload and try again.",
        "details": {"version": 5, "savedBy": "kim@harborpine.example", "savedAt": "2026-03-02T09:00:00Z"},
    }

    def handler(r: httpx.Request) -> httpx.Response:
        seen.append(r)
        return httpx.Response(409, json={"success": False, "error": refused})

    _acting_through(monkeypatch, handler)
    file = tmp_path / "workflow.json"
    file.write_text(json.dumps(DEFINITION))
    assert main(["workflows", "apply", str(file)]) == 3
    said = capsys.readouterr()
    assert said.err == (
        "stale_base: version 5 was saved by kim@harborpine.example after this file was read; export again\n"
    ), said.err
    assert said.out == "" and [r.method for r in seen] == ["POST"], (said.out, seen)
