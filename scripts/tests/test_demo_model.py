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


def test_an_alias_an_admin_moved_to_another_connection_stays_there(monkeypatch: pytest.MonkeyPatch) -> None:
    theirs = {"id": "prov_admin", "name": "their-model", "baseUrl": "https://models.example/v1", "keyRef": "k"}
    models: dict[str, Any] = {"providers": {"prov_admin": theirs}, "alias": alias_on("prov_admin")}
    mod = load(monkeypatch, models)
    assert mod.main() == 0
    assert models["alias"]["providerId"] == "prov_admin"
