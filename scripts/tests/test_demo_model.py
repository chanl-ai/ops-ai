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
    for name in (
        "OPENAI_API_TYPE",
        "OPENAI_API_BASE",
        "OPENAI_BASE_URL",
        "CREATE",
        "PROVIDER",
        "ALIAS",
        "OPENAI_API_KEY",
        "OPS_MODEL_PROVIDER_KEYS",
    ):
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
        if path.startswith("/v1/provider-keys/") and req.method == "PUT":
            saved[path.rsplit("/", 1)[1]] = json.loads(req.content)["value"]
            return reply({})
        if path.startswith("/v1/models/aliases/") and req.method == "GET":
            return reply({"data": [alias]})
        if path == "/v1/models/providers/shared" and "shared" in models:
            return reply(models["shared"])
        if path == "/v1/models/aliases" and req.method == "GET":
            found = models.get("others", {}).get(q.get("ids"), alias)
            return reply({"data": [found]})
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


def test_an_alias_an_admin_moved_to_another_connection_stays_there(monkeypatch: pytest.MonkeyPatch) -> None:
    theirs = {"id": "prov_admin", "name": "their-model", "baseUrl": "https://models.example/v1", "keyRef": "k"}
    models: dict[str, Any] = {"providers": {"prov_admin": theirs}, "alias": alias_on("prov_admin")}
    mod = load(monkeypatch, models)
    assert mod.main() == 0
    assert models["alias"]["providerId"] == "prov_admin"


# A server on this machine can pass calls on, so only the stack's fake is free.
@pytest.mark.parametrize(
    ("base", "paid"),
    [("https://api.openai.com/v1", True), ("http://127.0.0.1:11434/v1", True), ("http://localhost:8746/v1", False)],
)
def test_an_alias_an_admin_chose_is_left_and_said_to_be_paid_when_it_is_not_the_fake(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], base: str, paid: bool
) -> None:
    models: dict[str, Any] = {
        "providers": {
            "prov_local": {"id": "prov_local", "name": "openai-local", "baseUrl": "", "keyRef": None},
            "prov_theirs": {"id": "prov_theirs", "name": "theirs", "baseUrl": base, "keyRef": "k"},
        },
        "alias": alias_on("prov_theirs"),
    }
    mod = load(monkeypatch, models)
    assert mod.main() == 0
    said = capsys.readouterr().out
    assert "left on the model an admin chose" in said and ("may be paid" in said) is paid, said
    assert models.get("versions") is None


@pytest.mark.parametrize("openai_local", [True, False])
def test_an_alias_on_the_sample_teams_fake_follows_a_named_model(
    monkeypatch: pytest.MonkeyPatch, openai_local: bool
) -> None:
    """After a plain `make up` the sample team has put the aliases on `fake-demo`: no admin chose that."""
    fake_demo = {"id": "prov_demo", "name": "fake-demo", "baseUrl": "http://127.0.0.1:8746/v1", "keyRef": None}
    providers = {"prov_demo": fake_demo}
    if openai_local:
        providers["prov_new"] = {"id": "prov_new", "name": "openai-local", "baseUrl": "http://fake", "keyRef": None}
    models: dict[str, Any] = {"providers": providers, "alias": alias_on("prov_demo")}
    mod = load(monkeypatch, models)
    monkeypatch.setenv("MODEL", "gpt-5.4-mini")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-made-up-for-this-test")
    monkeypatch.setattr(mod, "usable", lambda model: None)
    assert mod.main() == 0
    assert (models["alias"]["providerId"], models["alias"]["modelId"]) == ("prov_new", "gpt-5.4-mini")
    assert models["providers"]["prov_new"]["baseUrl"] == mod.OPENAI
    assert fake_demo["baseUrl"] == "http://127.0.0.1:8746/v1", "the fake connection was rebound"


def test_an_alias_on_the_sample_teams_fake_stays_there_on_a_scripted_run(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_demo = {"id": "prov_demo", "name": "fake-demo", "baseUrl": "http://127.0.0.1:8746/v1", "keyRef": None}
    models: dict[str, Any] = {"providers": {"prov_demo": fake_demo}, "alias": alias_on("prov_demo")}
    mod = load(monkeypatch, models)
    assert mod.main() == 0
    said = capsys.readouterr().out
    assert models["alias"]["providerId"] == "prov_demo" and "admin" not in said, said


def test_the_paid_line_names_what_each_alias_serves_afterwards(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """An alias left on the fake is not paid, whatever model the run named; another server here may be."""
    models: dict[str, Any] = {
        "providers": {
            "prov_paid": {"id": "prov_paid", "name": "openai-local", "baseUrl": "https://api.openai.com/v1"},
            "prov_own": {"id": "prov_own", "name": "theirs", "baseUrl": "http://user:secret@localhost:11434/v1?k=v"},
            "prov_demo": {"id": "prov_demo", "name": "fake-demo", "baseUrl": "http://127.0.0.1:8746/v1"},
        },
        "alias": alias_on("prov_paid") | {"modelId": "gpt-5.4-mini"},
        "others": {"extract": alias_on("prov_own") | {"modelId": "own"}, "memory-extract": alias_on("prov_demo")},
    }
    mod = load(monkeypatch, models)
    monkeypatch.setattr(mod.sys, "argv", ["demo_model.py", "--paid", "default", "extract", "memory-extract"])
    assert mod.main() == 0
    said = capsys.readouterr().out
    assert "paid model: default on gpt-5.4-mini" in said and "on the fake: memory-extract" in said, said
    assert "extract on own at http://localhost:11434;" in said and "secret" not in said, said


def test_a_shared_default_that_follows_the_settings_is_said_to_be_paid(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    models: dict[str, Any] = {"providers": {}, "alias": alias_on("prov_install") | {"shared": True}}
    mod = load(monkeypatch, models)
    monkeypatch.setenv("OPENAI_API_BASE", "https://gateway.example.test/v1")
    assert mod.main() == 0
    assert "may be paid" in capsys.readouterr().out


def test_a_named_model_without_its_key_is_refused_in_one_line(monkeypatch: pytest.MonkeyPatch) -> None:
    mod = load(monkeypatch, {"providers": {}, "alias": alias_on("p")})
    monkeypatch.setattr(mod.sys, "argv", ["demo_model.py", "--need-key"])
    monkeypatch.setattr(mod, "admin_headers", lambda: pytest.fail("asked the stack before it started"))
    with pytest.raises(SystemExit) as stopped:
        mod.main()
    line = str(stopped.value)
    assert "OPENAI_API_KEY" in line and "\n" not in line, line
    monkeypatch.setenv("OPS_MODEL_PROVIDER_KEYS", '{"openai": "sk-made-up"}')
    assert mod.main() == 0


@pytest.mark.parametrize(("name", "paid"), [("fake-demo", False), ("openai-local", True)])
def test_make_up_with_no_model_named_goes_on_when_the_settings_hold_the_connection(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], name: str, paid: bool
) -> None:
    """OPENAI_API_BASE set and no name: an account alias is left where it is, and said to be paid when it is."""
    base = "https://gateway.example.test/v1" if paid else "http://127.0.0.1:8746/v1"
    held = {"id": "prov", "name": name, "baseUrl": base, "keyRef": None}
    providers = {"prov": held}
    if name != "openai-local":
        providers["prov_local"] = {"id": "prov_local", "name": "openai-local", "baseUrl": "", "keyRef": None}
    models: dict[str, Any] = {"providers": providers, "alias": alias_on("prov")}
    mod = load(monkeypatch, models)
    monkeypatch.setenv("OPENAI_API_BASE", "https://gateway.example.test/v1")
    assert mod.main() == 0
    said = capsys.readouterr().out
    assert ("may be paid" in said) is paid and models.get("versions") is None, said


def test_a_blank_key_is_no_key(monkeypatch: pytest.MonkeyPatch) -> None:
    mod = load(monkeypatch, {"providers": {}, "alias": alias_on("p")})
    monkeypatch.setenv("OPENAI_API_KEY", "  ")
    monkeypatch.setattr(mod.sys, "argv", ["demo_model.py", "--need-key"])
    with pytest.raises(SystemExit, match="OPENAI_API_KEY"):
        mod.main()


def test_an_endpoint_named_in_the_settings_needs_no_key_to_start(monkeypatch: pytest.MonkeyPatch) -> None:
    mod = load(monkeypatch, {})
    monkeypatch.setenv("OPENAI_API_BASE", "http://127.0.0.1:11434/v1")
    monkeypatch.setattr(mod.sys, "argv", ["demo_model.py", "--need-key"])
    assert mod.main() == 0


@pytest.mark.parametrize("left_on_the_fake", [False, True])
def test_a_named_model_is_called_at_the_address_the_settings_give(
    monkeypatch: pytest.MonkeyPatch, left_on_the_fake: bool
) -> None:
    providers: dict[str, Any] = {}
    if left_on_the_fake:
        providers["prov_old"] = {"id": "prov_old", "name": "openai-local", "type": "openai-compatible", "keyRef": None}
        providers["prov_old"]["baseUrl"] = "http://127.0.0.1:8746/v1"
    models: dict[str, Any] = {"providers": providers, "alias": alias_on("prov_old")}
    mod = load(monkeypatch, models)
    monkeypatch.setenv("MODEL", "gpt-5.4-mini")
    monkeypatch.setenv("OPENAI_API_BASE", "https://gateway.example.test/v1")
    monkeypatch.setenv("OPENAI_API_TYPE", "openai")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-made-up-for-this-test")
    assert mod.main() == 0
    made = providers[models["alias"]["providerId"]]
    name = mod.own_key_name("https://gateway.example.test/v1")
    assert (made["name"], made["baseUrl"], made["keyRef"]) == ("openai-local", "https://gateway.example.test/v1", name)
    assert models["alias"]["modelId"] == "gpt-5.4-mini"
    assert models["provider_keys"] == {name: "sk-made-up-for-this-test"}


def test_make_up_with_the_settings_and_no_model_named_makes_no_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    """A connection made on the fake here would answer for the model a later run names."""
    fake_demo = {"id": "prov_demo", "name": "fake-demo", "baseUrl": "http://127.0.0.1:8746/v1", "keyRef": None}
    models: dict[str, Any] = {"providers": {"prov_demo": fake_demo}, "alias": alias_on("prov_demo")}
    mod = load(monkeypatch, models)
    monkeypatch.setenv("OPENAI_API_BASE", "https://gateway.example.test/v1")
    assert mod.main() == 0
    assert list(models["providers"]) == ["prov_demo"]


@pytest.mark.parametrize(
    "named",
    [
        {"OPENAI_API_TYPE": "openai"},
        {"OPENAI_API_BASE": "https://api.openai.com/v1"},
        {
            "OPENAI_API_TYPE": "azure",
            "OPENAI_API_BASE": "https://made-up.openai.azure.com",
            "OPENAI_API_VERSION": "v1",
        },
    ],
)
def test_settings_that_cannot_answer_without_a_key_are_refused_without_one(
    monkeypatch: pytest.MonkeyPatch, named: dict[str, str]
) -> None:
    mod = load(monkeypatch, {})
    for name, value in named.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(mod.sys, "argv", ["demo_model.py", "--need-key"])
    with pytest.raises(SystemExit, match="OPENAI_API_KEY is not set"):
        mod.main()


def test_a_scripted_shared_alias_is_not_said_to_be_paid(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    scripted = alias_on("prov_install_scripted") | {"shared": True}
    models: dict[str, Any] = {"providers": {}, "alias": scripted}
    mod = load(monkeypatch, models)
    monkeypatch.setenv("ALIAS", "bank-standard")
    monkeypatch.setenv("OPENAI_API_BASE", "https://gateway.example.test/v1")
    assert mod.main() == 0
    assert "may be paid" not in capsys.readouterr().out


def test_the_shared_aliases_that_follow_the_settings_are_named(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_demo = {"id": "prov_demo", "name": "fake-demo", "baseUrl": "http://127.0.0.1:8746/v1"}
    shared = alias_on("prov_install_default") | {"shared": True}
    models: dict[str, Any] = {
        "providers": {"prov_demo": fake_demo},
        "alias": alias_on("prov_demo"),
        "others": {"assistant": shared, "builder": shared},
    }
    mod = load(monkeypatch, models)
    monkeypatch.setenv("OPENAI_API_BASE", "https://gateway.example.test/v1")
    assert mod.main() == 0
    said = capsys.readouterr().out
    line = next(x for x in said.splitlines() if x.startswith("shared aliases"))
    assert "assistant, builder" in line and "may be paid" in line, said


def test_make_up_leaves_a_shared_connection_a_person_set(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    models: dict[str, Any] = {
        "providers": {},
        "alias": alias_on("prov_install_default") | {"shared": True},
        "shared": {"baseUrl": "https://models.example.test/v1"},
    }
    mod = load(monkeypatch, models)
    assert mod.main() == 0
    assert "may be paid" in capsys.readouterr().out
    assert all(method == "GET" for method, _ in models["seen"])


def test_the_key_the_start_accepted_is_the_one_the_account_is_given(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_demo = {"id": "prov_demo", "name": "fake-demo", "baseUrl": "http://127.0.0.1:8746/v1", "keyRef": None}
    local = {"id": "prov_new", "name": "openai-local", "baseUrl": "http://fake", "keyRef": None}
    models: dict[str, Any] = {"providers": {"prov_demo": fake_demo, "prov_new": local}, "alias": alias_on("prov_demo")}
    mod = load(monkeypatch, models)
    monkeypatch.setenv("MODEL", "gpt-5.4-mini")
    monkeypatch.setenv("OPS_MODEL_PROVIDER_KEYS", '{"openai": "sk-made-up-for-this-test"}')
    monkeypatch.setattr(mod, "usable", lambda model: None)
    assert mod.main() == 0
    assert models["provider_keys"] == {mod.own_key_name(mod.OPENAI): "sk-made-up-for-this-test"}
