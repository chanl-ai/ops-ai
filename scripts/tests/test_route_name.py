"""A setup or demo script's message names the route it called, as the route's OpenAPI document writes it."""

from __future__ import annotations

import importlib
import json
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import route_name  # noqa: E402

PART = "aB3_xyz-0"
CASES = {
    f"http://127.0.0.1:8710/v1/invites/{PART}/accept": "/v1/invites/{token}/accept",
    f"https://ops.example.com/api/platform/v1/invites/{PART}": "/api/platform/v1/invites/{token}",
    f"https://ops.example.com/invite/{PART}?next=/chat": "/invite/{token}",
    f"/v1/invites/{PART}?page=2": "/v1/invites/{token}",
    "https://user:pw@ops.example.com/v1/agents/agt_1/spec?q=x#top": "/v1/agents/agt_1/spec",
    "/v1/settings/members/invite": "/v1/settings/members/invite",
}


@pytest.mark.parametrize(("address", "route"), CASES.items())
def test_an_address_is_named_by_its_route(address: str, route: str) -> None:
    assert route_name.route(address) == route


def test_the_javascript_scripts_name_a_route_the_same_way() -> None:
    code = (
        "import {route} from './scripts/route_name.mjs';"
        "console.log(JSON.stringify(JSON.parse(process.argv[1]).map(route)))"
    )
    ran = subprocess.run(
        ["node", "--input-type=module", "-e", code, json.dumps(list(CASES))],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert ran.returncode == 0, ran.stderr
    assert json.loads(ran.stdout) == list(CASES.values())


def test_every_route_with_a_token_is_named_as_its_document_writes_it() -> None:
    documents = [json.loads(p.read_text()) for p in ROOT.glob("services/*/openapi.json")]
    templates = [t for d in documents for t in d["paths"] if "{token}" in t]
    assert templates
    for template in templates:
        assert route_name.route(template.replace("{token}", PART)) == template


def refused(path: str, said: str) -> httpx.Response:
    request = httpx.Request("POST", f"http://127.0.0.1:8710{path}")
    return httpx.Response(410, json={"error": {"code": "invite_expired", "message": said}}, request=request)


@pytest.mark.parametrize("script", ["sample_team", "demo_model", "demo_risk", "demo_salesforce"])
def test_a_setup_script_names_the_route_that_refused(script: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DEMO_ENV", raising=False)
    data = importlib.import_module(script).data
    answer = refused(f"/v1/invites/{PART}/accept", f"No route /v1/invites/{PART}/accept")
    with pytest.raises((Exception, SystemExit)) as stopped:
        data(answer) if script in ("sample_team", "demo_model") else data(answer, "person")
    said = str(stopped.value)
    assert "POST /v1/invites/{token}/accept answered 410: " in said
    assert "invite_expired" in said
    assert PART not in said


def test_the_smoke_checks_name_the_route_that_refused() -> None:
    code = (
        "import {refusal} from './scripts/route_name.mjs';"
        "const [url, body] = JSON.parse(process.argv[1]);"
        "console.log(refusal({url, status: 410}, body))"
    )
    given = [f"https://ops.example.com/api/platform/v1/invites/{PART}/accept", {"error": {"message": f"gone: {PART}"}}]
    ran = subprocess.run(
        ["node", "--input-type=module", "-e", code, json.dumps(given)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert ran.returncode == 0, ran.stderr
    said = '/api/platform/v1/invites/{token}/accept answered 410: {"error":{"message":"gone: {token}"}}'
    assert ran.stdout.strip() == said


def test_a_call_made_by_hand_is_printed_by_its_route(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api_as = importlib.import_module("api_as")
    session = {"email": "a@b.example", "token": "t", "team": None}
    monkeypatch.setattr(api_as, "addresses", lambda _env: {"platform": "http://127.0.0.1:1"})
    monkeypatch.setattr(api_as, "token", lambda *_a, **_k: session)
    monkeypatch.setattr(api_as.httpx, "request", lambda *_a, **_k: httpx.Response(200, json={"data": 1}))
    args = api_as.argparse.Namespace(
        env="local", role="admin", method="get", path=f"/v1/invites/{PART}", body=None, team=None, service=None
    )
    assert api_as.call_api(args) == 0
    assert "GET platform/v1/invites/{token} as admin" in capsys.readouterr().out


def test_no_script_words_a_refused_call_for_itself() -> None:
    """One helper names the route; `connect_model.py` is sent to a machine alone, so it holds its own line."""
    own = {ROOT / "deploy/fly/connect_model.py"}
    scripts = [*ROOT.glob("scripts/**/*.py"), *ROOT.glob("scripts/**/*.mjs"), *ROOT.glob("deploy/fly/**/*.py")]
    scripts += ROOT.glob("deploy/fly/**/*.mjs")
    worded = [
        f"{p.relative_to(ROOT)}: {line.strip()}"
        for p in scripts
        if p not in own and "tests" not in p.parts and "node_modules" not in p.parts
        for line in p.read_text().splitlines()
        if "{r.request.url" in line or "${r.url}" in line or "r.url().replace(" in line or "${new URL(r.url())" in line
    ]
    assert worded == []
