"""scripts/scrub_evidence.py leaves no secret in a HAR or a trace that goes on a public pull request."""

from __future__ import annotations

import json
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "scrub_evidence.py"
SECRETS = ["bearer-secret", "cookie-secret", "key-secret", "tok-123", "hunter2-secret", "session-secret"]


def header(name: str, value: str) -> dict[str, str]:
    return {"name": name, "value": value}


def scrub(path: Path) -> None:
    done = subprocess.run([sys.executable, str(SCRIPT), str(path)], capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr


def test_a_har_keeps_no_authorization_cookie_key_or_token(tmp_path: Path) -> None:
    har = {
        "log": {
            "entries": [
                {
                    "request": {
                        "url": "http://h/api?token=tok-123&x=1",
                        "headers": [
                            header("Authorization", "Bearer bearer-secret"),
                            header("X-Api-Key", "key-secret"),
                            header("Accept", "*/*"),
                        ],
                        "cookies": [{"name": "sid", "value": "cookie-secret"}],
                        "queryString": [{"name": "token", "value": "tok-123"}, {"name": "x", "value": "1"}],
                        "postData": {"mimeType": "application/json", "text": '{"password":"hunter2-secret"}'},
                    },
                    "response": {
                        "headers": [header("Set-Cookie", "sid=cookie-secret; Path=/")],
                        "cookies": [{"name": "sid", "value": "cookie-secret"}],
                    },
                }
            ]
        }
    }
    path = tmp_path / "context-1.har"
    path.write_text(json.dumps(har))
    scrub(path)
    text = path.read_text()
    assert [s for s in SECRETS if s in text] == []
    assert '"Accept"' in text and '"x"' in text


def test_a_trace_keeps_no_typed_password_session_or_header_literal(tmp_path: Path) -> None:
    events = [
        {
            "type": "before",
            "callId": "c1",
            "class": "Frame",
            "method": "fill",
            "params": {"selector": 'internal:label="Password"i', "value": "hunter2-secret"},
        },
        {"type": "log", "callId": "c1", "message": 'fill("hunter2-secret")'},
        {
            "type": "before",
            "callId": "c2",
            "class": "BrowserContext",
            "method": "addInitScript",
            "params": {"arg": {"value": {"s": "session-secret"}}},
        },
        {
            "type": "before",
            "callId": "c3",
            "class": "Frame",
            "method": "evaluateExpression",
            "params": {
                "expression": (
                    "fetch('/api?token=tok-123', "
                    "{headers: {Authorization: 'Bearer bearer-secret', 'X-Api-Key': 'key-secret'}})"
                )
            },
        },
        {
            "type": "before",
            "callId": "c4",
            "class": "Frame",
            "method": "fill",
            "params": {"selector": "#email", "value": "a@b.example"},
        },
    ]
    trace = tmp_path / "trace.zip"
    with zipfile.ZipFile(trace, "w") as z:
        z.writestr("trace.trace", "\n".join(json.dumps(e) for e in events))
        z.writestr("trace.network", "")
    scrub(trace)
    with zipfile.ZipFile(trace) as z:
        text = z.read("trace.trace").decode()
    assert [s for s in SECRETS if s in text] == []
    assert "a@b.example" in text
