"""`make up` ends with `demo_model.py MODEL=fake` for each alias. A stack whose models database lost the `openai-local`
connection (a box whose aliases were bound to it) stopped there with "has no provider connection openai-local", so
every box use-case run failed before its first step. models-service is faked at its HTTP edge."""

from __future__ import annotations

import functools
import importlib.util
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "demo_model.py"


def load(monkeypatch: pytest.MonkeyPatch, models: dict[str, Any]) -> Any:
    for name in ("OPENAI_API_TYPE", "OPENAI_API_BASE", "OPENAI_BASE_URL", "CREATE", "PROVIDER", "ALIAS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("MODEL", "fake")
    monkeypatch.setenv("KEEP_ADMIN_CHOICE", "1")  # as make up runs it
    spec = importlib.util.spec_from_file_location("demo_model_under_test", SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "admin_headers", lambda: {})

    def reply(body: Any, status: int = 200) -> httpx.Response:
        return httpx.Response(status, json={"data": body})

    def handler(req: httpx.Request) -> httpx.Response:
        path, q = req.url.path, req.url.params
        providers, alias = models["providers"], models["alias"]
        models.setdefault("seen", []).append((req.method, path))
        saved: dict[str, str] = models.setdefault("provider_keys", {})
        if path == "/v1/provider-keys" and req.method == "GET":
            return reply({"data": [{"name": q["ids"]}] if q["ids"] in saved else []})
        if path.startswith("/v1/provider-keys/") and path.endswith("/check"):
            works = saved[path.split("/")[3]] in models.get("accepted", ())
            return reply({"ok": works, "reason": None if works else "Incorrect API key provided", "models": 0})
        if path.startswith("/v1/provider-keys/") and req.method == "PUT":
            saved[path.rsplit("/", 1)[1]] = json.loads(req.content)["value"]
            return reply({})
        if path == "/v1/models/aliases/default/versions" and req.method == "GET":
            return reply({"data": [alias]})
        if path == "/v1/models/aliases" and req.method == "GET":
            return reply({"data": [alias]})
        if path == "/v1/models/providers" and req.method == "GET":
            want = q.get("ids") or q.get("search")
            return reply({"data": [p for p in providers.values() if want in (p["id"], p["name"])]})
        if path == "/v1/models/providers" and req.method == "POST":
            body = json.loads(req.content)
            made = {"id": "prov_new", "keyRef": None, **body}
            providers["prov_new"] = made
            return reply(made)
        if path.startswith("/v1/models/providers/") and req.method == "PUT":
            providers[path.rsplit("/", 1)[1]].update(json.loads(req.content))
            return reply({})
        if path == "/v1/models/aliases/default/versions" and req.method == "POST":
            body = json.loads(req.content)
            alias.update(providerId=body["providerId"], modelId=body["modelId"], version=alias["version"] + 1)
            models.setdefault("versions", []).append(body)
            return reply(alias)
        return httpx.Response(404, json={"error": f"{req.method} {path}"})

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(mod.httpx, "Client", functools.partial(httpx.Client, transport=transport))
    return mod


def alias_on(provider: str) -> dict[str, Any]:
    return {
        "name": "default",
        "shared": False,
        "providerId": provider,
        "modelId": "default",
        "version": 1,
        "clearedSensitivity": "internal",
        "inputPerMillion": "0",
        "outputPerMillion": "0",
    }


def test_a_lost_openai_local_is_made_again_on_the_fake_and_the_alias_follows(monkeypatch: pytest.MonkeyPatch) -> None:
    models: dict[str, Any] = {"providers": {}, "alias": alias_on("prov_gone")}
    mod = load(monkeypatch, models)
    assert mod.main() == 0
    made = models["providers"]["prov_new"]
    assert (made["name"], made["baseUrl"]) == ("openai-local", mod.FAKE)
    assert models["alias"]["providerId"] == "prov_new", "the alias stayed on a connection that no longer exists"


def via_staging(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, models: dict[str, Any], key: str | None) -> Any:
    """The script as `make demo-model VIA=staging` runs it: the config folder names staging's app, and holds the key
    file `make model-key-create` writes unless `key` is None."""
    mod = load(monkeypatch, models)
    conf = tmp_path / "conf"
    conf.mkdir()
    (conf / "staging.env").write_text("STG_APP_PREFIX=stgtest\nSTG_APP=stgtest-app\nSTG_DB_APP=stgtest-db\n")
    if key is not None:
        (conf / "model-key-staging").write_text(f"{key}\n")
    monkeypatch.setenv("OPS_STAGING_CONFIG", str(conf))
    monkeypatch.setenv("VIA", "staging")
    monkeypatch.setenv("MODEL", "default")
    return mod


def test_via_staging_without_its_key_refuses_in_one_line_before_any_request(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Fails when the run signs in or reaches models-service first (a stack that is not up answers with a connection
    error instead of the one thing to do), or the refusal is not one line naming the command that makes the key."""
    models: dict[str, Any] = {"providers": {}, "alias": alias_on("prov1")}
    mod = via_staging(monkeypatch, tmp_path, models, key=None)
    monkeypatch.setattr(mod, "admin_headers", lambda: pytest.fail("signed in before the key file was checked"))
    with pytest.raises(SystemExit) as stopped:
        mod.main()
    line = str(stopped.value)
    assert "\n" not in line and "make model-key-create" in line and "model-key-staging" in line, line
    assert models.get("seen", []) == [], models["seen"]


def test_via_staging_points_openai_local_at_the_gateway_with_its_own_key_and_asks_openai_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Fails when the connection is bound to api.openai.com, shares the `openai` key name (the account's key for
    that, or the staging key saved under it), keeps a stale staging key after the key file changed, asks OpenAI which
    models the key can use (the model is a staging alias, not an OpenAI id), prices the alias at nothing, or prints
    the key."""
    provider = {"id": "prov1", "name": "openai-local", "baseUrl": "http://fake", "keyRef": None}
    models: dict[str, Any] = {
        "providers": {"prov1": provider},
        "alias": alias_on("prov1"),
        "provider_keys": {"staging-gateway": "mk_stale_from_an_earlier_key"},
    }
    mod = via_staging(monkeypatch, tmp_path, models, key="mk_staging_key_value")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-the-developers-own-key")
    monkeypatch.setattr(mod, "usable", lambda model: pytest.fail("asked OpenAI about a staging alias"))
    assert mod.main() == 0
    assert (provider["baseUrl"], provider["keyRef"]) == (
        "https://stgtest-app.fly.dev/api/models/v1/models",
        "staging-gateway",
    )
    assert models["provider_keys"] == {"staging-gateway": "mk_staging_key_value"}
    (version,) = models["versions"]
    assert version["modelId"] == "default" and float(version["inputPerMillion"]) > 0, version
    shown = capsys.readouterr()
    assert "mk_staging_key_value" not in shown.out + shown.err


@pytest.mark.parametrize(
    ("held", "kept"), [("sk-retired", "sk-the-developers-own-key"), ("sk-an-admins-own", "sk-an-admins-own")]
)
def test_a_saved_key_is_replaced_only_when_the_provider_refuses_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], held: str, kept: str
) -> None:
    """Fails when a retired key stays saved (the switch reports the new model and every reply then ends on
    provider_auth_failed), when a key that still works is overwritten, or when a key is printed."""
    provider = {"id": "prov1", "name": "openai-local", "baseUrl": "http://fake", "keyRef": None}
    models: dict[str, Any] = {
        "providers": {"prov1": provider},
        "alias": alias_on("prov1"),
        "provider_keys": {"openai": held},
        "accepted": ("sk-an-admins-own", "sk-the-developers-own-key"),
    }
    mod = load(monkeypatch, models)
    monkeypatch.setenv("MODEL", "gpt-5.4-mini")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-the-developers-own-key")
    monkeypatch.setattr(mod, "usable", lambda model: None)
    assert mod.main() == 0
    assert models["provider_keys"] == {"openai": kept}
    shown = capsys.readouterr()
    assert "sk-" not in shown.out + shown.err


def test_an_alias_an_admin_moved_to_another_connection_stays_there(monkeypatch: pytest.MonkeyPatch) -> None:
    theirs = {"id": "prov_admin", "name": "their-model", "baseUrl": "https://models.example/v1", "keyRef": "k"}
    models: dict[str, Any] = {"providers": {"prov_admin": theirs}, "alias": alias_on("prov_admin")}
    mod = load(monkeypatch, models)
    assert mod.main() == 0
    assert models["alias"]["providerId"] == "prov_admin"
