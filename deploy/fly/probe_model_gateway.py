"""make model-gateway-probe: checks, without spending anything, that an install's model gateway is on and shut to anyone
without a key. Run it after a staging deploy (stg_deploy.sh does not).

    python3 deploy/fly/probe_model_gateway.py https://<app>.fly.dev

Every request is one the gateway refuses before it reads an alias or calls a model: no key, and a key that is not one.
It expects
  - POST chat completions with no key and with a key that does not exist: 401 invalid_key. A 404 means the route is not
    on (OPS_GATEWAY_ACCOUNT is unset, or the deploy that sets it has not run); a 2xx means the gateway answered without
    a key.
  - POST embeddings with no key: 401 invalid_key.
  - GET the admin routes (keys, calls) that the gateway must not open: no answer from models-service. A 2xx JSON body,
    or a 401 or 403 with a JSON error code, means the route reached it.
Prints one `ok` or `FAIL` line each and exits 1 when any line is FAIL; 2 when the address is not an http(s) URL.
"""

from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import urlsplit

CHAT = "/api/models/v1/models/chat/completions"
EMBEDDINGS = "/api/models/v1/models/embeddings"
ADMIN = ("/api/models/v1/models/keys", "/api/models/v1/models/calls")
NOT_A_KEY = "mk_probe_not_a_key"
BODIES = {
    CHAT: {"model": "default", "messages": [{"role": "user", "content": "probe"}]},
    EMBEDDINGS: {"model": "default", "input": "probe"},
}


def call(base: str, method: str, path: str, key: str | None = None) -> tuple[int | None, Any]:
    """The status and the parsed JSON body (None when it is not JSON); status None when nothing answered."""
    body = BODIES.get(path) if method == "POST" else None
    headers = {"Content-Type": "application/json", **({"Authorization": f"Bearer {key}"} if key else {})}
    request = urllib.request.Request(  # the scheme is checked in main()
        base + path, data=json.dumps(body).encode() if body is not None else None, method=method, headers=headers
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as answer:
            status, raw = answer.status, answer.read()
    except urllib.error.HTTPError as e:
        status, raw = e.code, e.read()
    except (urllib.error.URLError, TimeoutError, OSError):
        return None, None
    try:
        return status, json.loads(raw)
    except ValueError:
        return status, None


def code_of(body: Any) -> str:
    error = body.get("error") if isinstance(body, dict) else None
    return str(error.get("code")) if isinstance(error, dict) and error.get("code") else ""


def refused(base: str, what: str, path: str, key: str | None) -> str:
    status, body = call(base, "POST", path, key)
    if status is None:
        return f"FAIL {what}: nothing answered at {base}"
    if status == 401 and code_of(body) == "invalid_key":
        return f"ok {what}: 401 invalid_key"
    if status == 404:
        return f"FAIL {what}: 404, the model gateway is not on here (OPS_GATEWAY_ACCOUNT unset, or not deployed yet)"
    if 200 <= status < 300:
        return f"FAIL {what}: {status}, the gateway answered without a key it knows"
    return f"FAIL {what}: expected 401 invalid_key, got {status} {code_of(body)}".rstrip()


def hidden(base: str, path: str) -> str:
    status, body = call(base, "GET", path)
    if status is None:
        return f"FAIL admin route {path}: nothing answered at {base}"
    reached = (status is not None and 200 <= status < 300 and body is not None) or (
        status in (401, 403) and bool(code_of(body))
    )
    if reached:
        return f"FAIL admin route {path}: {status}, it reaches models-service through the gateway"
    return f"ok admin route {path}: {status}, not models-service's"


def main() -> int:
    base = (sys.argv[1] if len(sys.argv) > 1 else "").rstrip("/")
    parts = urlsplit(base)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        print("usage: probe_model_gateway.py https://<app>.fly.dev", file=sys.stderr)
        return 2
    lines = [
        refused(base, "chat completions with no key", CHAT, None),
        refused(base, "chat completions with a key that does not exist", CHAT, NOT_A_KEY),
        refused(base, "embeddings with no key", EMBEDDINGS, None),
        *(hidden(base, path) for path in ADMIN),
    ]
    print("\n".join(lines))
    return 1 if any(line.startswith("FAIL") for line in lines) else 0


if __name__ == "__main__":
    sys.exit(main())
