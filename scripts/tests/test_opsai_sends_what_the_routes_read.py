"""What `opsai` sends is what the services' routes read. Each command below runs for real up to the network, and its
writes are held against the request model of the route they reach, from the service's own app: a body the route needs
and does not get, a field with another name, or a body for a route that reads none turns the test red. No stack."""

from __future__ import annotations

import importlib.util
import json
import re
from functools import cache
from pathlib import Path
from typing import Any

import httpx
import pytest
from jsonschema import Draft202012Validator
from ops_ai.cli import main

ROOT = Path(__file__).resolve().parents[2]


@cache
def document(service: str) -> dict[str, Any]:
    """The OpenAPI document the service's app makes from its routes now, not the committed file."""
    path = ROOT / f"services/{service}-service/scripts/check_openapi.py"
    spec = importlib.util.spec_from_file_location(f"check_openapi_{service}", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.document()


def route(service: str, method: str, path: str) -> tuple[str, dict[str, Any]]:
    """The route a request reaches; one with fewer parameters wins, as `/files/uploads` over `/files/{file_id}`."""
    found = [
        (template, methods[method])
        for template, methods in document(service)["paths"].items()
        if method in methods and re.fullmatch(re.sub(r"\\{\w+\\}", "[^/]+", re.escape(template)), path)
    ]
    assert found, f"{service}-service has no {method.upper()} {path}"
    return min(found, key=lambda f: f[0].count("{"))


def misfits(request: httpx.Request) -> list[str]:
    """Why the route would refuse the request's body, or drop it unread."""
    at = re.fullmatch(r"/api/(\w+)(/.*)", request.url.path)
    assert at, request.url
    template, operation = route(at[1], request.method.lower(), at[2])
    where = f"{request.method} {template}"
    reads = operation.get("requestBody")
    if not request.content:
        return [f"{where}: no body, and the route needs one"] if reads and reads.get("required") else []
    if reads is None:
        return [f"{where}: a body the route does not read: {request.content.decode()}"]
    schema = {**reads["content"]["application/json"]["schema"], "components": document(at[1])["components"]}
    errors = Draft202012Validator(schema).iter_errors(json.loads(request.content))
    return [f"{where}: {e.json_path}: {e.message}" for e in errors]


def sample(schema: dict[str, Any], schemas: dict[str, Any], depth: int = 0) -> Any:
    """A value the schema describes, with the optional fields of the answer itself. Each string is `rec_1`."""
    if "$ref" in schema:
        return sample(schemas[schema["$ref"].rsplit("/", 1)[1]], schemas, depth)
    if choices := schema.get("anyOf") or schema.get("oneOf"):
        return sample(choices[0], schemas, depth)
    if "enum" in schema or "const" in schema:
        return schema["const"] if "const" in schema else schema["enum"][0]
    if schema.get("type") == "array":
        return [sample(schema["items"], schemas, depth + 1)] if depth < 8 else []
    if schema.get("type") == "object" or "properties" in schema:
        needed = schema.get("required", [])
        fields = {k: v for k, v in schema.get("properties", {}).items() if k in needed or depth < 2}
        return {k: sample(v, schemas, depth + 1) for k, v in fields.items()}
    return {"string": "rec_1", "integer": 1, "number": 1, "boolean": True, "null": None}.get(schema.get("type", ""), {})


def reply(request: httpx.Request) -> Any:
    """What the request's own route answers."""
    at = re.fullmatch(r"/api/(\w+)(/.*)", request.url.path)
    assert at, request.url
    _, operation = route(at[1], request.method.lower(), at[2])
    ok = next(r for status, r in operation["responses"].items() if status.startswith("2"))
    schema = ok.get("content", {}).get("application/json", {}).get("schema", {})
    return sample(schema, document(at[1])["components"]["schemas"])


@pytest.fixture
def writes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[httpx.Request]:
    sent: list[httpx.Request] = []

    def answer(_: httpx.HTTPTransport, request: httpx.Request) -> httpx.Response:
        request.read()
        if request.method != "GET":
            sent.append(request)
        return httpx.Response(200, json=reply(request), request=request)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", answer)
    monkeypatch.setenv("OPS_API_KEY", "ok_test")
    monkeypatch.setenv("OPS_BASE_URL", "https://ops.test")
    monkeypatch.setenv("OPS_TEAM", "team_1")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    (tmp_path / "agent.yaml").write_text("apiVersion: ops.ai/v2\nname: Clerk\n")
    (tmp_path / "sections.yaml").write_text("sections: [{id: role, kind: custom, label: Role, presets: []}]\n")
    return sent


COMMANDS = """
workflows pause wf_1
workflows archive wf_1
workflows publish wf_1 --note Ready
workflows run wf_1 --input {"period":"May"}
workflows retry run_1
agents update agt_1 --name Clerk
agents validate agent.yaml
agents diff agt_1 --file agent.yaml
agents draft Answers
agents sections-apply sections.yaml
agents publish agt_1 --note Ready --no-eval
agents pause agt_1
agents test agt_1 --message Hello
agents add-reference agt_1 knowledge kb_1
agents grant-tools agt_1 ledger.get_entry
skills publish skl_1 --note Ready
resources plan ledger rec_1
resources add ledger rec_1
kb create Ledger
kb scopes --plugin acme.ledger --source files
kb set kb_1 --rewrite off
kb push src_1 --name terms --title Terms --text Net-30
kb add-text kb_1 --title Terms --text Net-30
kb sync src_1
kb sync src_1 --full
kb sync kb_1
kb search kb_1 terms
apps add-tool app_1 get_entry
apps default app_1 acc_1
apps default app_1 acc_1 --mine
apps test app_1 --account acc_1
apps connect app_1 --account acc_1
apps end-sign-in app_1 person_1 --account acc_1
connectors finish --state state-of-the-sign-in --code c_1
tools create ledger_1 --display-name Ledger
tools request-review mod_1 --note Ready
tools publish mod_1 --note Ready
secrets create LEDGER_KEY --value v
secrets rotate LEDGER_KEY --value v
secrets rename LEDGER_KEY LEDGER_KEY_2
egress allow-host api.ledger.example --note Ledger
egress allow-range 10.1.0.0/16 --note Ledger
egress remove-host api.ledger.example
egress remove-range 10.1.0.0/16
policies set some_key 7
runs start wf_1 --input {"period":"May"}
runs cancel run_1
runs retry run_1
runs redrive run_1
runs bulk redrive --workflow wf_1 --code tool_failed
tasks decide task_1 approve --reason Checked
cases note case_1 Called
files watch add Ledger --plugin acme.ledger --source files --values {"folder":"in"}
files watch check watch_1
files watch check watch_1 --wait 1
people invite a@example.com --role builder --send
batches retry bat_1
risk projects set prj_1 --revision 3 --name Ledger
risk projects send prj_1
risk inventory add Ledger --kind model
risk level prj_1 high --reason Payments
risk ask Who
risk lines add Payments
risk register add prj_1 Outage --category operational --likelihood 2 --impact 3
risk register edit prj_1 rsk_1 --revision 3 --impact 2
risk register close prj_1 rsk_1 --revision 3
"""


@pytest.mark.parametrize("command", COMMANDS.strip().splitlines())
def test_a_command_sends_what_its_route_reads(
    command: str, writes: list[httpx.Request], capsys: pytest.CaptureFixture[str]
) -> None:
    code = main(command.split())
    said = capsys.readouterr()
    assert code == 0, said.out + said.err
    assert writes, "the command wrote nothing"
    assert [m for request in writes for m in misfits(request)] == []
