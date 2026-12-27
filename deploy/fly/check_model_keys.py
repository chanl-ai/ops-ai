"""Fails unless models-service knows each model key the machine holds. A rebuilt database loses every issued key while
the Fly secrets stay, and chat, knowledge embedding and document reads then fail with 401 invalid_key long after every
process reports up. stg-deploy runs it on the staging machine after the processes are up; `make stg-model-keys` runs it
after issuing new ones.

    python3 deploy/fly/check_model_keys.py [--url http://127.0.0.1:8730] OPS_MODELS_KEY_AGENTS [NAME ...]

Each NAME is an environment variable holding a key. Prints one `ok` or `FAIL` line per name and never a value.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request

# A chat call that names no account (no X-Tenant-Id). models-service looks the key up first: 401 invalid_key for one it
# does not know, and for one it does, 400 tenant_required before any alias or provider is read, so the call spends
# nothing. Anything else (a spent key's 429, a changed order of checks) is not accepted silently.
PROBE = {"model": "key-check", "messages": [{"role": "user", "content": "key check"}]}
ACCEPTED = (400, "tenant_required")


def probe(base: str, secret: str) -> tuple[int, str]:
    """The status and error code models-service answers the probe call with this key."""
    request = urllib.request.Request(
        f"{base}/v1/models/chat/completions",
        data=json.dumps(PROBE).encode(),
        headers={"Authorization": f"Bearer {secret}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as r:
            return r.status, ""
    except urllib.error.HTTPError as e:
        try:
            return e.code, str(json.load(e)["error"]["code"])
        except (ValueError, KeyError, TypeError):
            return e.code, ""


def accepted(status: int, code: str) -> bool:
    return (status, code) == ACCEPTED


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--url", default=os.environ.get("OPS_MODELS_URL", "http://127.0.0.1:8730"))
    p.add_argument("names", nargs="+", help="environment variables that hold a model key")
    a = p.parse_args(argv)
    failed = 0
    for name in a.names:
        secret = os.environ.get(name, "")
        if not secret:
            print(f"FAIL model key {name}: the secret is not set on this machine (make stg-model-keys)")
            failed += 1
            continue
        try:
            status, code = probe(a.url, secret)
        except OSError as e:
            print(f"FAIL model key {name}: models-service at {a.url} did not answer ({type(e).__name__})")
            failed += 1
            continue
        if accepted(status, code):
            print(f"ok model key {name}: models-service knows it")
        elif status == 401:
            print(
                f"FAIL model key {name}: models-service does not know it (401 {code or 'no code'}), as after its "
                "database was rebuilt; issue new keys with: make stg-model-keys"
            )
            failed += 1
        else:
            print(f"FAIL model key {name}: models-service answered {status} {code or 'no code'}")
            failed += 1
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
