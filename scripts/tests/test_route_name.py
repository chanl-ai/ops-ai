"""A setup or demo script's message names the route it called, as the route's OpenAPI document writes it."""

from __future__ import annotations

import importlib
import json
import re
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


def refused(path: str, body: bytes) -> httpx.Response:
    request = httpx.Request("POST", f"http://127.0.0.1:8710{path}?part={PART}")
    return httpx.Response(410, content=body, request=request)


NO_CODE = "no error code"
# What a service, a proxy or nothing at all may send back, with the end of the message each one gives.
REPLIES: dict[str, tuple[bytes, str]] = {
    "a code": (json.dumps({"error": {"code": "invite_expired", "message": PART}}).encode(), "invite_expired"),
    "no code": (json.dumps({"error": {"message": PART}}).encode(), NO_CODE),
    "a sentence for a code": (json.dumps({"error": {"code": f"see /v1/invites/{PART}"}}).encode(), NO_CODE),
    "an error in words": (json.dumps({"error": PART}).encode(), NO_CODE),
    "a list": (json.dumps([PART]).encode(), NO_CODE),
    "no JSON": (f"<html>{PART}</html>".encode(), NO_CODE),
    "nothing": (b"", NO_CODE),
}


@pytest.mark.parametrize("script", ["sample_team", "demo_model", "demo_risk", "demo_salesforce"])
def test_a_setup_script_names_the_route_that_refused(script: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DEMO_ENV", raising=False)
    data = importlib.import_module(script).data
    answer = refused(f"/v1/invites/{PART}/accept", REPLIES["a code"][0])
    with pytest.raises((Exception, SystemExit)) as stopped:
        data(answer) if script in ("sample_team", "demo_model") else data(answer, "person")
    said = str(stopped.value)
    assert "POST /v1/invites/{token}/accept answered 410: invite_expired" in said
    assert PART not in said


@pytest.mark.parametrize(("body", "end"), REPLIES.values(), ids=REPLIES)
def test_a_refusal_holds_the_route_the_status_and_the_code(body: bytes, end: str) -> None:
    said = route_name.refusal(refused(f"/v1/invites/{PART}/accept", body))
    assert said == f"POST /v1/invites/{{token}}/accept answered 410: {end}"


def test_the_smoke_checks_word_a_refusal_the_same_way() -> None:
    code = (
        "import {refusal} from './scripts/route_name.mjs';"
        "const [url, replies] = JSON.parse(process.argv[1]);"
        "const read = (t) => { try { return JSON.parse(t); } catch { return undefined; } };"
        "console.log(JSON.stringify(replies.map((t) => refusal({url, status: 410}, read(t)))))"
    )
    url = f"https://ops.example.com/api/platform/v1/invites/{PART}/accept?part={PART}"
    ran = subprocess.run(
        ["node", "--input-type=module", "-e", code, json.dumps([url, [b.decode() for b, _ in REPLIES.values()]])],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert ran.returncode == 0, ran.stderr
    route = "/api/platform/v1/invites/{token}/accept"
    assert json.loads(ran.stdout) == [f"{route} answered 410: {end}" for _, end in REPLIES.values()]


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


# A message names an address with route() and a refused call with refusal(); these are the ways around them.
WORDED = re.compile(
    r"\{r\.request\.url|\$\{r\.url(\(\))?\}|r\.url\(\)\.replace\(|\$\{new URL\(r\.url\(\)\)"
    r"|(?<!new URL\()\b\w+\.uploadUrl|json\.dumps\(\w+\)\[:"
)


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
        if WORDED.search(line)
    ]
    assert worded == []
