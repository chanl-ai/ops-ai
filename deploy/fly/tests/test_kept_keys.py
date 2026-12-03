"""The kept staging keys file: a key added to the generated set after the file was written must reach the machine.

ops_host refuses to start any process while a variable processes.toml names is unset, so a keys file written before
OPS_SESSION_TOKEN_KEY existed would stop the whole one-machine app at its next deploy.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

APPS = Path(__file__).parents[1] / "staging" / "apps.py"


def _apps():
    spec = importlib.util.spec_from_file_location("staging_apps", APPS)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["staging_apps"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_an_existing_keys_file_gains_the_missing_keys_and_keeps_the_rest(tmp_path: Path) -> None:
    apps = _apps()
    keep = tmp_path / "keys.env"
    first = apps.kept_keys(keep)
    # A file from before the session key and the documents signing key existed.
    old = {k: v for k, v in first.items() if k not in ("OPS_SESSION_TOKEN_KEY", "OPS_SVC_KEY_DOCUMENTS")}
    public = json.loads(old["OPS_SERVICE_PUBLIC_KEYS"])
    del public["svc-documents-1"]
    old["OPS_SERVICE_PUBLIC_KEYS"] = json.dumps(public)
    keep.write_text("".join(f"{k}={v}\n" for k, v in old.items()))

    keys = apps.kept_keys(keep)

    assert keys["OPS_SESSION_TOKEN_KEY"], "the missing session key was not added"
    assert keys["OPS_SVC_KEY_DOCUMENTS"], "the missing service key was not added"
    assert "svc-documents-1" in json.loads(keys["OPS_SERVICE_PUBLIC_KEYS"]), "its public key was not listed"
    assert {k: keys[k] for k in old if k != "OPS_SERVICE_PUBLIC_KEYS"} == {
        k: v for k, v in old.items() if k != "OPS_SERVICE_PUBLIC_KEYS"
    }, "an existing key was rotated"
    assert apps._read_pairs(keep) == keys, "the added keys were not written back"
    assert keep.stat().st_mode & 0o777 == 0o600
