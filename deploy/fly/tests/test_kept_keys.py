"""What deploy/fly/staging/apps.py stages on Fly: the kept keys file, each login, and which public apps idle-stop.

ops_host refuses to start any process while a variable processes.toml names is unset, so a keys file written before
OPS_SESSION_TOKEN_KEY existed would stop the whole one-machine app at its next deploy. A service with no database
(runner) has no login in roles.sql, so staging a login for it stops the whole staging deploy at a KeyError.
"""

from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest

APPS = Path(__file__).parents[1] / "staging" / "apps.py"
ROLES_SQL = Path(__file__).parents[2] / "database" / "golden" / "mssql" / "roles.sql"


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


def _roles() -> set[str]:
    """The services that have a runtime login: the chains roles.sql is compiled from."""
    return set(re.findall(r"CREATE LOGIN ops_(\w+)_runtime ", ROLES_SQL.read_text()))


def _fly(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, dict[str, Path], dict[str, dict[str, str]]]:
    """apps.py with a fake `fly` and the input files it reads; the dict fills with each app's staged secrets."""
    # A prefix of its own, so no app name from the owner's staging.env can reach a real `fly` here.
    conf = tmp_path / "conf"
    conf.mkdir()
    (conf / "staging.env").write_text("STG_APP_PREFIX=stgtest\n")
    monkeypatch.setenv("OPS_STAGING_CONFIG", str(conf))
    monkeypatch.delenv("STG_APP_PREFIX", raising=False)
    apps = _apps()
    files = {name: tmp_path / name for name in ("db", "admin", "models", "logins", "keep")}
    files["db"].write_text("postgres://postgres:pw@db.flycast:5432/ops?sslmode=disable\n")
    files["admin"].write_text("OPS_BOOTSTRAP_ADMIN_EMAIL=a@example.test\n")
    files["models"].write_text("OPS_MODELS_KEY_AGENTS=m\n")
    files["logins"].write_text("".join(f"ops_{c}_runtime=pw-{c}\n" for c in sorted(_roles())))
    staged: dict[str, dict[str, str]] = {}

    def fly(cmd: list[str], *, input: str | None = None, **_: Any) -> subprocess.CompletedProcess[str]:
        if cmd[:3] == ["fly", "secrets", "import"]:
            staged[cmd[cmd.index("-a") + 1]] = dict(line.split("=", 1) for line in (input or "").splitlines())
        return subprocess.CompletedProcess(cmd, 0, stdout="[]", stderr="")

    monkeypatch.setattr(apps.subprocess, "run", fly)
    return apps, files, staged


def test_the_one_machine_app_gets_a_login_for_each_service_with_a_database_and_none_for_runner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    apps, f, staged = _fly(tmp_path, monkeypatch)

    apps.one_secrets(f["db"], f["admin"], f["keep"], f["models"], f["logins"], app=f"{apps.PREFIX}-one")

    urls = {k for k in staged[f"{apps.PREFIX}-one"] if k.startswith("OPS_DATABASE_URL_")}
    assert urls == {f"OPS_DATABASE_URL_{c.upper()}" for c in _roles()}


def test_each_per_service_app_gets_its_login_only_when_its_service_has_a_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    apps, f, staged = _fly(tmp_path, monkeypatch)

    apps.secrets(f["db"], f["admin"], f["keep"], f["models"], f["logins"])

    assert f"{apps.PREFIX}-runner" in staged, "the runner app was not staged at all"
    for app in apps.APPS:
        if app.signs_as:
            holds = "OPS_DATABASE_URL" in staged[f"{apps.PREFIX}-{app.name}"]
            assert holds == (app.signs_as.lower() in _roles()), app.name


def test_a_public_staging_app_suspends_when_idle_and_starts_on_a_request() -> None:
    apps = _apps()
    public = [a for a in apps.APPS if a.public]
    assert public, "no public app: the check below would pass on nothing"
    for app in public:
        committed = tomllib.loads((APPS.parent / f"{app.name}.toml").read_text())["http_service"]
        # The committed file is what `apps.py write` emits; the rest of it names the app prefix, which differs per host.
        assert committed == tomllib.loads(apps.toml(app))["http_service"], f"{app.name}.toml: run apps.py write"
        # Suspend keeps memory, where the bank stand-in's disputes, inbox and holds live; stop would drop them.
        assert committed["auto_stop_machines"] == "suspend", app.name
        assert committed["auto_start_machines"] is True, app.name
        assert committed["min_machines_running"] == 0, app.name
