"""Where each alias ends, on which model id and what is said, for every start of a local stack. Three rules decide each
row: nothing named and no settings is the fake, and nothing paid is reached without a line that says so; settings set,
their server is the one called, never an older address; a person's choice stays, and the line says it may be paid.

models-service is stood in at its HTTP edge. Every key and address is made up, and nothing leaves the process."""

from __future__ import annotations

import functools
import importlib.util
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "demo_model.py"
FAKE = "http://127.0.0.1:8746/v1"
OPENAI = "https://api.openai.com/v1"
GATEWAY = "https://gateway.example.test/v1"
MINE = "https://mine.example.test/v1"
AZURE = "https://made-up.openai.azure.com"


def shown(url: str) -> str:
    """What the lines say of an address: its server, without the path."""
    return url.removesuffix("/v1")


class Models:
    """Connections, the account's aliases over the install's shared ones, and the routes the script calls."""

    def __init__(self) -> None:
        self.providers: dict[str, dict[str, Any]] = {}
        self.account: dict[str, dict[str, Any]] = {}
        self.shared: dict[str, dict[str, Any]] = {"default": self.record("default", "prov_install_default", "default")}
        self.shared_at: str | None = FAKE
        self.keys: dict[str, str] = {}

    @staticmethod
    def record(name: str, provider: str, model: str, version: int = 1) -> dict[str, Any]:
        found = {"name": name, "providerId": provider, "modelId": model, "version": version}
        return found | {"clearedSensitivity": "restricted", "inputPerMillion": "1", "outputPerMillion": "2"}

    def connection(self, name: str, url: str, kind: str = "openai-compatible") -> str:
        made = f"prov_{name}"
        self.providers[made] = {"id": made, "name": name, "type": kind, "baseUrl": url, "keyRef": None}
        return made

    def alias(self, name: str, connection: str, model: str) -> None:
        self.account[name] = self.record(name, connection, model)

    def seen(self, name: str) -> dict[str, Any] | None:
        if name in self.account:
            return self.account[name]
        return self.shared[name] | {"shared": True} if name in self.shared else None

    def ends_on(self, name: str) -> tuple[str, str]:
        found = self.seen(name)
        assert found, name
        held = self.providers.get(found["providerId"])
        return (held["baseUrl"] if held else str(self.shared_at)), found["modelId"]

    def handle(self, req: httpx.Request) -> httpx.Response:
        path, q, method = req.url.path.removeprefix("/v1"), req.url.params, req.method
        body = json.loads(req.content) if req.content else {}

        def reply(data: Any, status: int = 200) -> httpx.Response:
            return httpx.Response(status, json={"data": data})

        def page(rows: list[Any]) -> httpx.Response:
            return reply({"data": rows, "pagination": {"hasNext": False}})

        if path == "/provider-keys":
            return page([{"name": q["ids"]}] if q["ids"] in self.keys else [])
        if path.startswith("/provider-keys/"):
            self.keys[path.rsplit("/", 1)[1]] = body["value"]
            return reply({})
        if path == "/models/providers/shared":
            # An account that does not hold the install's right is sent no address.
            shown = {"baseUrl": self.shared_at} if self.shared_at else {}
            return reply({"type": "openai-compatible", **shown})
        if path == "/models/providers" and method == "GET":
            want = q.get("ids") or q.get("search")
            return page([p for p in self.providers.values() if not want or want in p["id"] or want in p["name"]])
        if path == "/models/providers":
            assert body["name"] not in [p["name"] for p in self.providers.values()], "a name is unique in an account"
            made = self.connection(body["name"], body["baseUrl"], body["type"])
            self.providers[made].update(body)
            return reply(self.providers[made])
        if path.startswith("/models/providers/"):
            self.providers[path.rsplit("/", 1)[1]].update(body)
            return reply({})
        if path == "/models/aliases" and method == "GET":
            names = [q["ids"]] if "ids" in q else sorted({*self.account, *self.shared})
            return page([found for name in names if (found := self.seen(name))])
        if path == "/models/aliases":
            self.account[body["name"]] = self.record(body["name"], body["providerId"], body["modelId"])
            return reply(self.account[body["name"]])
        name = path.split("/")[3]
        found = self.seen(name)
        if method == "GET":
            return reply({"data": [found]}) if found else reply({}, 404)
        assert found
        self.account[name] = self.record(name, body["providerId"], body["modelId"], found["version"] + 1)
        return reply(self.account[name])


def load(monkeypatch: pytest.MonkeyPatch, models: Models, settings: dict[str, str]) -> Any:
    for name in ("OPENAI_API_TYPE", "OPENAI_API_BASE", "OPENAI_BASE_URL", "OPENAI_API_VERSION", "OPENAI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    for name in ("OPS_MODEL_PROVIDER_KEYS", "OPS_PROVIDER_KEY_NAME", "OPS_PROVIDER_KEY_ENV", "CREATE", "PROVIDER"):
        monkeypatch.delenv(name, raising=False)
    for name in ("RUN_ALIASES", "REPORT_AT_END", "EFFORT", "VIA"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("KEEP_ADMIN_CHOICE", "1")  # as make up runs it
    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    spec = importlib.util.spec_from_file_location("demo_model_table", SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "admin_headers", lambda: {})
    transport = httpx.MockTransport(models.handle)
    monkeypatch.setattr(mod.httpx, "Client", functools.partial(httpx.Client, transport=transport))
    return mod


def point(monkeypatch: pytest.MonkeyPatch, mod: Any, alias: str, model: str) -> None:
    monkeypatch.setenv("ALIAS", alias)
    monkeypatch.setenv("MODEL", model)
    monkeypatch.setattr(mod.sys, "argv", ["demo_model.py"])
    assert mod.main() == 0


NONE: dict[str, str] = {}
TO_GATEWAY = {"OPENAI_API_BASE": GATEWAY}
HAND = {"KEEP_ADMIN_CHOICE": ""}  # make demo-model, not make up
TO_AZURE = {"OPENAI_API_TYPE": "azure", "OPENAI_API_BASE": AZURE, "OPENAI_API_VERSION": "v1"}
NAMED = "gpt-5.4-mini"


def fresh(models: Models) -> None:
    del models


def on_local(url: str, model: str = NAMED, kind: str = "openai-compatible") -> Any:
    def state(models: Models) -> None:
        models.alias("default", models.connection("openai-local", url, kind), model)

    return state


def on_sample_fake(models: Models) -> None:
    models.alias("default", models.connection("fake-demo", FAKE), "default")


def on_a_persons(models: Models) -> None:
    models.alias("default", models.connection("theirs", MINE), "theirs-model")


def shared_at(url: str) -> Any:
    def state(models: Models) -> None:
        models.shared_at = url

    return state


def scripted_shared(models: Models) -> None:
    models.shared = {"default": Models.record("default", "prov_install_scripted", "scripted-standard")}


def own_on_shared(models: Models) -> None:
    """A person's own alias on the install's shared connection, whose route gives no name."""
    models.shared_at = MINE
    models.alias("default", "prov_install_default", "theirs-model")


def on_a_persons_like_named(models: Models) -> None:
    models.alias("default", models.connection("openai-local-eu", MINE), "theirs-model")


def on_a_repointed_sample_fake(models: Models) -> None:
    models.alias("default", models.connection("fake-demo", MINE), "default")


# settings, the model named, what was there, then: the address, the model id, and words of the printed line.
ROWS = {
    "none-none-sample-fake": (NONE, "fake", on_sample_fake, FAKE, "default", "already on the fake"),
    "none-none-after-a-named-run": (NONE, "fake", on_local(OPENAI), FAKE, "default", "->"),
    "none-none-shared": (NONE, "fake", fresh, FAKE, "default", "served on the fake"),
    "none-none-persons-shared": (NONE, "fake", shared_at(MINE), MINE, "default", "may be paid"),
    "none-none-persons-alias": (NONE, "fake", on_a_persons, MINE, "theirs-model", "may be paid"),
    "none-named-shared": (NONE, NAMED, fresh, OPENAI, NAMED, "created"),
    "none-named-on-the-fake": (NONE, NAMED, on_local(FAKE, "default"), OPENAI, NAMED, "->"),
    "none-named-persons-alias": (NONE, NAMED, on_a_persons, MINE, "theirs-model", "may be paid"),
    "none-named-persons-shared": (NONE, NAMED, shared_at(MINE), MINE, "default", "may be paid"),
    "none-named-scripted-shared": (NONE, NAMED, scripted_shared, OPENAI, NAMED, "created"),
    "set-named-first-start": (TO_GATEWAY, NAMED, shared_at(GATEWAY), GATEWAY, NAMED, "created"),
    "set-named-sample-fake": (TO_GATEWAY, NAMED, on_sample_fake, GATEWAY, NAMED, "->"),
    "set-named-on-the-fake": (TO_GATEWAY, NAMED, on_local(FAKE, "default"), GATEWAY, NAMED, "moved"),
    "set-named-older-server": (TO_GATEWAY, NAMED, on_local(OPENAI), GATEWAY, NAMED, "moved"),
    "set-named-persons-alias": (TO_GATEWAY, NAMED, on_a_persons, MINE, "theirs-model", "may be paid"),
    "set-named-persons-shared": (TO_GATEWAY, NAMED, shared_at(MINE), MINE, "default", "may be paid"),
    "set-named-other-type": (TO_AZURE, NAMED, on_local(FAKE, "default"), AZURE, NAMED, "created"),
    "set-named-no-price": (TO_GATEWAY, "llama3.1", shared_at(GATEWAY), GATEWAY, "llama3.1", "default alias's price"),
    "set-none-older-server": (TO_GATEWAY, "fake", on_local(OPENAI), GATEWAY, NAMED, "may be paid"),
    "set-none-other-type": (TO_AZURE, "fake", on_local(OPENAI), AZURE, NAMED, "may be paid"),
    "set-none-on-the-server": (TO_GATEWAY, "fake", on_local(GATEWAY), GATEWAY, NAMED, "may be paid"),
    "set-none-on-the-fake": (TO_GATEWAY, "fake", on_local(FAKE, "default"), FAKE, "default", "on the fake"),
    "set-none-shared": (TO_GATEWAY, "fake", shared_at(GATEWAY), GATEWAY, "default", "may be paid"),
    "set-none-persons-alias": (TO_GATEWAY, "fake", on_a_persons, MINE, "theirs-model", "may be paid"),
    # A running models-service keeps the shared default earlier settings wrote: it stays, and no person is named.
    "none-none-shared-from-old-settings": (NONE, "fake", shared_at(GATEWAY), GATEWAY, "default", "did not set"),
    "set-named-shared-from-old-settings": (TO_GATEWAY, NAMED, shared_at(MINE), MINE, "default", "did not set"),
    "none-none-own-on-shared": (NONE, "fake", own_on_shared, MINE, "theirs-model", "may be paid"),
    "none-named-own-on-shared": (NONE, NAMED, own_on_shared, MINE, "theirs-model", "may be paid"),
    "none-none-persons-like-named": (NONE, "fake", on_a_persons_like_named, MINE, "theirs-model", "may be paid"),
    "set-named-persons-like-named": (TO_GATEWAY, NAMED, on_a_persons_like_named, MINE, "theirs-model", "may be paid"),
    "set-named-own-server-with-a-slash": (TO_GATEWAY, NAMED, shared_at(f"{GATEWAY}/"), GATEWAY, NAMED, "created"),
    "set-none-on-the-server-with-a-slash": (
        TO_GATEWAY,
        "fake",
        on_local(f"{GATEWAY}/"),
        f"{GATEWAY}/",
        NAMED,
        "may be paid",
    ),
    "none-none-repointed-sample-fake": (NONE, "fake", on_a_repointed_sample_fake, FAKE, "default", "->"),
    # One address in two spellings of its host; a path in other letters is another address.
    "set-none-host-in-capitals": (
        {"OPENAI_API_BASE": GATEWAY.replace("gateway", "Gateway")},
        "fake",
        on_local(GATEWAY),
        GATEWAY,
        NAMED,
        "left on",
    ),
    "set-none-path-in-capitals": (
        TO_GATEWAY,
        "fake",
        on_local(GATEWAY.replace("/v1", "/V1")),
        GATEWAY,
        NAMED,
        "moved from",
    ),
}


@pytest.mark.parametrize("row", ROWS, ids=list(ROWS))
def test_the_alias_ends_where_the_three_rules_put_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], row: str
) -> None:
    settings, model, state, address, model_id, words = ROWS[row]
    models = Models()
    state(models)
    mod = load(monkeypatch, models, {"OPENAI_API_KEY": "made-up-word", **settings})
    monkeypatch.setattr(mod, "usable", lambda model: None)
    point(monkeypatch, mod, "default", model)
    said = capsys.readouterr().out
    assert models.ends_on("default") == (address, model_id), said
    assert words in said, said
    if not settings and model == "fake" and address == FAKE:
        assert "may be paid" not in said, said


def test_a_password_in_an_address_is_never_printed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The lines for a connection made, moved, left and switched."""
    secret = "https://user:made-up-word@gateway.example.test/v1?key=made-up-word"
    for state in (shared_at(secret), on_local(FAKE, "default"), on_local(secret, "old")):
        models = Models()
        state(models)
        mod = load(monkeypatch, models, {"OPENAI_API_BASE": secret})
        for model in (NAMED, NAMED, "gpt-4.1-mini", "fake"):
            point(monkeypatch, mod, "default", model)
    said = capsys.readouterr().out
    assert "gateway.example.test" in said and "made-up-word" not in said, said


@pytest.mark.parametrize(("settings", "then"), [(NONE, FAKE), (TO_GATEWAY, GATEWAY)])
def test_an_alias_set_by_hand_on_a_connection_that_moves_is_named(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], settings: dict[str, str], then: str
) -> None:
    models = Models()
    local = models.connection("openai-local", OPENAI)
    models.alias("default", local, NAMED)
    models.alias("builder", local, NAMED)
    mod = load(monkeypatch, models, settings)
    point(monkeypatch, mod, "default", "fake")
    said = capsys.readouterr().out
    assert models.ends_on("builder") == (then, NAMED), said
    assert f"alias builder: on openai-local too, as {NAMED}; it now calls {shown(then)}" in said, said


def test_make_up_names_at_its_end_every_alias_that_may_be_paid(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    models = Models()
    models.shared_at = OPENAI
    models.shared["bank-embed"] = Models.record("bank-embed", "prov_install_default", "text-embedding-3-small")
    models.shared["bank-standard"] = Models.record("bank-standard", "prov_install_scripted", "scripted-standard")
    on_sample_fake(models)
    models.alias("builder", models.connection("theirs", MINE), "theirs-model")
    mod = load(monkeypatch, models, {"OPENAI_API_BASE": OPENAI})
    monkeypatch.setattr(mod.sys, "argv", ["demo_model.py", "--report"])
    assert mod.main() == 0
    said = capsys.readouterr().out
    assert "bank-embed on text-embedding-3-small at https://api.openai.com" in said, said
    assert f"builder on theirs-model at {shown(MINE)}" in said and "may be paid" in said, said
    assert "default on" not in said and "bank-standard" not in said, said


def test_make_up_keeps_its_may_be_paid_for_the_end(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """On a first start the sample team moves these aliases to the fake after this line is printed."""
    models = Models()
    models.shared_at = GATEWAY
    mod = load(monkeypatch, models, {**TO_GATEWAY, "REPORT_AT_END": "1"})
    point(monkeypatch, mod, "default", "fake")
    assert "may be paid" not in capsys.readouterr().out


def test_the_sample_team_leaves_a_shared_connection_a_person_set(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    models = Models()
    models.shared_at = MINE
    load(monkeypatch, models, {})
    monkeypatch.syspath_prepend(str(SCRIPT.parent))
    import sample_team  # noqa: PLC0415

    transport = httpx.MockTransport(models.handle)
    monkeypatch.setattr(sample_team.httpx, "Client", functools.partial(httpx.Client, transport=transport))
    admin: Any = type("Admin", (), {"token": "t", "team": ""})()
    sample_team.ensure_fake_aliases({"modelAlias": "bank-assist", "modelAliases": ["default"]}, admin)
    assert models.ends_on("default") == (MINE, "default")
    assert "may be paid" in capsys.readouterr().out


def test_a_password_holding_a_slash_is_never_printed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for address in ("https://user:made/up-word@gateway.example.test/v1", "https://u:a@made-up/word@example.test/v1"):
        models = Models()
        models.shared_at = address
        mod = load(monkeypatch, models, {"OPENAI_API_BASE": address})
        point(monkeypatch, mod, "default", NAMED)
    said = capsys.readouterr().out
    assert "made" not in said.replace("made-up-model", ""), said


def test_a_connection_that_moves_takes_this_run_s_key(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """And the key saved for the old server stays where it is."""
    models = Models()
    models.keys["openai"] = "made-up-word-for-the-old-server"
    local = models.connection("openai-local", OPENAI)
    models.providers[local]["keyRef"] = "openai"
    models.alias("default", local, NAMED)
    mod = load(
        monkeypatch,
        models,
        {**TO_GATEWAY, "OPENAI_API_TYPE": "openai", "OPENAI_API_KEY": "made-up-word-for-the-new-server"},
    )
    point(monkeypatch, mod, "default", NAMED)
    name = mod.own_key_name(GATEWAY)
    assert models.providers[local]["keyRef"] == name, models.providers
    assert models.keys == {"openai": "made-up-word-for-the-old-server", name: "made-up-word-for-the-new-server"}
    assert f"provider key {name}: set from OPENAI_API_KEY" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("settings", "words"),
    [(NONE, "puts it on the fake"), (TO_GATEWAY, f"puts it on {shown(GATEWAY)}, and its calls may be paid")],
)
def test_a_shared_default_with_no_address_shown_is_reported_as_start_up_writes_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], settings: dict[str, str], words: str
) -> None:
    models = Models()
    models.shared_at = None
    mod = load(monkeypatch, models, settings)
    monkeypatch.setattr(mod.sys, "argv", ["demo_model.py", "--report"])
    assert mod.main() == 0
    said = capsys.readouterr().out
    assert "default: on the install's shared default, whose address this account is not shown" in said, said
    assert words in said and ("may be paid" in said) is bool(settings), said


@pytest.mark.parametrize("base", ["user:made-up-word@host/v1", "https://u:p[made-up-word]x@host/v1"])
def test_an_address_the_settings_cannot_read_ends_in_one_line_without_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], base: str
) -> None:
    models = Models()
    mod = load(monkeypatch, models, {"OPENAI_API_BASE": base})
    monkeypatch.setattr(mod.sys, "argv", ["demo_model.py", "--need-key"])
    with pytest.raises(SystemExit) as stopped:
        mod.main()
    line = str(stopped.value)
    assert "OPENAI_API_BASE" in line and "made-up-word" not in line and "\n" not in line, line
    assert "made-up-word" not in mod.address(base) and "made-up-word" not in capsys.readouterr().out


def test_a_named_model_the_key_cannot_use_is_refused_before_anything_moves(monkeypatch: pytest.MonkeyPatch) -> None:
    """The guard before the stack is touched takes every name the run would point an alias at."""
    mod = load(monkeypatch, Models(), {"OPENAI_API_KEY": "made-up-word"})
    listed = {"data": [{"id": "gpt-5.4-mini"}, {"id": "gpt-5.4-nano"}]}
    monkeypatch.setattr(mod.httpx, "get", lambda *a, **k: httpx.Response(200, json=listed))
    monkeypatch.setattr(mod, "admin_headers", lambda: pytest.fail("asked the stack"))
    monkeypatch.setattr(mod.sys, "argv", ["demo_model.py", "--need-key", "gpt-5.4-mini", "gpt-none", "gpt-5.4-nano"])
    with pytest.raises(SystemExit, match="cannot use gpt-none"):
        mod.main()


@pytest.mark.parametrize("left_on_the_fake", [False, True])
def test_a_key_a_person_saved_stays_where_no_connection_that_used_it_moved(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], left_on_the_fake: bool
) -> None:
    models = Models()
    models.keys["openai"] = "made-up-word-a-person-saved"
    if left_on_the_fake:
        models.alias("default", models.connection("openai-local", FAKE), "default")
    mod = load(monkeypatch, models, {"OPENAI_API_KEY": "made-up-word-from-the-environment"})
    monkeypatch.setattr(mod, "usable", lambda model: None)
    point(monkeypatch, mod, "default", NAMED)
    name = mod.own_key_name(OPENAI)
    assert models.keys == {"openai": "made-up-word-a-person-saved", name: "made-up-word-from-the-environment"}
    assert f"provider key {name}: set from OPENAI_API_KEY" in capsys.readouterr().out


AZURE_SET = {"OPENAI_API_TYPE": "azure", "OPENAI_API_BASE": AZURE}


@pytest.mark.parametrize(
    ("settings", "name"),
    [
        (AZURE_SET, "OPENAI_API_VERSION"),
        ({**AZURE_SET, "OPENAI_API_VERSION": "2023-01-01"}, "OPENAI_API_VERSION"),
        ({**AZURE_SET, "OPENAI_API_BASE": f"{AZURE}/path", "OPENAI_API_VERSION": "v1"}, "OPENAI_API_BASE"),
        ({"OPS_PROVIDER_KEY_NAME": "gateway", "OPS_PROVIDER_KEY_ENV": "MADE_UP_UNSET"}, "OPS_PROVIDER_KEY_ENV"),
        ({"OPENAI_API_TYPE": "azure"}, "OPENAI_API_BASE"),
    ],
)
def test_the_one_line_names_the_setting_at_fault(
    monkeypatch: pytest.MonkeyPatch, settings: dict[str, str], name: str
) -> None:
    mod = load(monkeypatch, Models(), settings)
    with pytest.raises(SystemExit) as stopped:
        mod.model_settings()
    assert str(stopped.value).startswith(f"demo-model: {name} "), str(stopped.value)


def test_a_trailing_slash_is_no_other_server(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    models = Models()
    local = models.connection("openai-local", f"{OPENAI}/")
    models.alias("default", local, NAMED)
    mod = load(monkeypatch, models, {"OPENAI_API_KEY": "made-up-word-from-the-environment"})
    models.providers[local]["keyRef"] = mod.own_key_name(OPENAI)
    monkeypatch.setattr(mod, "usable", lambda model: None)
    point(monkeypatch, mod, "default", NAMED)
    said = capsys.readouterr().out
    assert "moved" not in said and models.providers[local]["baseUrl"] == f"{OPENAI}/", said
    assert len(models.providers) == 1 and models.keys == {mod.own_key_name(OPENAI): "made-up-word-from-the-environment"}


def test_a_report_that_cannot_read_the_stack_says_so_in_one_line(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """It runs where a start has failed, so the services it asks may be down."""
    mod = load(monkeypatch, Models(), {})

    def down() -> dict[str, str]:
        raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(mod, "admin_headers", down)
    monkeypatch.setattr(mod.sys, "argv", ["demo_model.py", "--report"])
    assert mod.main() == 1
    said = capsys.readouterr().out
    assert said.count("\n") == 1 and "could not read which aliases may be paid" in said, said


def test_a_key_is_read_without_the_blanks_around_it_and_a_failed_call_is_one_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    models = Models()
    mod = load(monkeypatch, models, {"OPENAI_API_KEY": " made-up-word \n"})
    sent: list[str] = []

    def listed(url: str, headers: dict[str, str], **_: object) -> httpx.Response:
        sent.append(headers["Authorization"])
        return httpx.Response(200, json={"data": [{"id": NAMED}]})

    monkeypatch.setattr(mod.httpx, "get", listed)
    point(monkeypatch, mod, "default", NAMED)
    assert sent == ["Bearer made-up-word"] and set(models.keys.values()) == {"made-up-word"}, (sent, models.keys)

    def broken(*_: object, **__: object) -> httpx.Response:
        raise httpx.LocalProtocolError("Illegal header value b'Bearer made-up-word'")

    # A key with a character no header takes fails while the request is built, and the error quotes it.
    for error in (broken, lambda url, **k: httpx.Request("GET", url, headers={"Authorization": "made-up\u2019word"})):
        monkeypatch.setattr(mod.httpx, "get", error)
        with pytest.raises(SystemExit) as stopped:
            mod.usable(NAMED)
        line = str(stopped.value)
        assert "made-up" not in line and "\u2019" not in line and "\n" not in line, line


@pytest.mark.parametrize("kind", ["openai-compatible", "azure-openai"])
def test_the_sample_team_moves_an_alias_off_every_connection_of_the_stack_s_own(
    monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    models = Models()
    models.alias("default", models.connection(f"openai-local-{kind}", GATEWAY, kind), NAMED)
    load(monkeypatch, models, {})
    monkeypatch.syspath_prepend(str(SCRIPT.parent))
    import sample_team  # noqa: PLC0415

    transport = httpx.MockTransport(models.handle)
    monkeypatch.setattr(sample_team.httpx, "Client", functools.partial(httpx.Client, transport=transport))
    admin: Any = type("Admin", (), {"token": "t", "team": ""})()
    sample_team.ensure_fake_aliases({"modelAlias": "bank-assist", "modelAliases": ["default"]}, admin)
    assert models.ends_on("default") == (FAKE, "default")


def test_a_paid_start_leaves_every_other_alias_on_the_fake(monkeypatch: pytest.MonkeyPatch) -> None:
    """A model named by hand, a plain start and a paid one in a row: an alias on the fake whose connection went to a
    paid server would call a model id that server does not have. The guardrail model of the paid start is the fake."""
    models = Models()
    local = models.connection("openai-local", FAKE)
    named, others = ("default", "extract"), ("bank-standard", "guardrail-check")
    for name in (*named, *others):
        models.alias(name, local, name)
    scripted = {name: (FAKE, name) for name in (*named, *others)}
    paid = scripted | dict.fromkeys(named, (OPENAI, NAMED))

    def up(*on_a_model: str, points: tuple[str, ...], at: dict[str, str] = NONE) -> dict[str, tuple[str, str]]:
        run = " ".join(on_a_model or points)
        mod = load(monkeypatch, models, {"OPENAI_API_KEY": "made-up-word", "RUN_ALIASES": run, **at})
        monkeypatch.setattr(mod, "usable", lambda model: None)
        for alias in points:
            point(monkeypatch, mod, alias, NAMED if alias in on_a_model else "fake")
        return {name: models.ends_on(name) for name in scripted}

    hand = load(monkeypatch, models, HAND | {"OPENAI_API_KEY": "made-up-word"})
    monkeypatch.setattr(hand, "usable", lambda model: None)
    point(monkeypatch, hand, "bank-standard", NAMED)
    assert {name: models.ends_on(name) for name in scripted} == scripted | {"bank-standard": (OPENAI, NAMED)}
    assert up(points=(*named, *others)) == scripted
    for _ in range(2):
        assert up(*named, points=(*named, "guardrail-check")) == paid
    # An endpoint set in between takes the aliases on a named model along; a start that names none gives no other one.
    at_gateway = scripted | dict.fromkeys(named, (GATEWAY, NAMED))
    assert up(points=(*named, *others), at=TO_GATEWAY) == at_gateway
    assert up(points=(*named, *others)) == scripted
    # The same with all of them on one paid connection, as a start that named a model for each leaves it.
    for alias in (*named, "guardrail-check"):
        models.alias(alias, local, NAMED)
    models.alias("bank-standard", models.connection("fake-demo", FAKE), "bank-standard")
    models.providers[local]["baseUrl"] = OPENAI
    assert up(*named, points=(*named, "guardrail-check")) == paid
    every = (*named, "guardrail-check")
    assert up(*every, points=every) == paid | {"guardrail-check": (OPENAI, NAMED)}


def by_hand(monkeypatch: pytest.MonkeyPatch, models: Models, settings: dict[str, str] = NONE) -> Any:
    mod = load(monkeypatch, models, {"OPENAI_API_KEY": "made-up-word", "KEEP_ADMIN_CHOICE": ""} | settings)
    monkeypatch.setattr(mod, "usable", lambda model: None)
    return mod


def test_a_model_named_by_hand_leaves_the_other_aliases_on_the_fake(monkeypatch: pytest.MonkeyPatch) -> None:
    """As after a plain start that followed a paid one: each alias is on the fake through one connection."""
    models = Models()
    local = models.connection("openai-local", FAKE)
    names = ("default", "bank-standard", "extract", "gpt-5.5")
    for name in names:
        models.alias(name, local, name)
    mod = by_hand(monkeypatch, models)
    for moved in ("bank-standard", "extract"):
        point(monkeypatch, mod, moved, NAMED)
    ends = {name: models.ends_on(name) for name in names}
    paid = (OPENAI, NAMED)
    assert ends == {"default": (FAKE, "default"), "bank-standard": paid, "extract": paid, "gpt-5.5": (FAKE, "gpt-5.5")}
    assert len(models.providers) == 2
    point(monkeypatch, mod, "extract", "fake")
    assert models.ends_on("extract") == (FAKE, "extract") and models.ends_on("bank-standard") == paid
    models.alias("builder", models.connection("mine", MINE), NAMED)
    models.alias("bank-standard", local, "bank-standard")
    models.providers = {i: p for i, p in models.providers.items() if p["name"] != "openai-local-named"}
    with pytest.raises(SystemExit, match="openai-local-named in this account; CREATE=1 makes it"):
        point(monkeypatch, by_hand(monkeypatch, models), "builder", NAMED)


def test_a_model_named_by_hand_moves_an_alias_no_person_placed(monkeypatch: pytest.MonkeyPatch) -> None:
    models = Models()
    on_local(FAKE, "default")(models)
    point(monkeypatch, by_hand(monkeypatch, models, TO_AZURE), "default", NAMED)
    assert models.ends_on("default") == (AZURE, NAMED)
    new = Models()
    point(monkeypatch, by_hand(monkeypatch, new), "guardrail-check", NAMED)
    assert new.ends_on("guardrail-check") == (OPENAI, NAMED)


@pytest.mark.parametrize(
    ("state", "provider"), [(on_a_persons, ""), (on_a_repointed_sample_fake, ""), (on_sample_fake, "openai-locl")]
)
def test_a_connection_a_person_answers_for_is_made_only_when_asked(
    monkeypatch: pytest.MonkeyPatch, state: Any, provider: str
) -> None:
    """An alias a person pointed at their own server, and a connection name this account does not hold."""
    models = Models()
    state(models)
    was = models.ends_on("default")
    mod = by_hand(monkeypatch, models, {"PROVIDER": provider} if provider else NONE)
    with pytest.raises(SystemExit, match="CREATE=1 makes it"):
        point(monkeypatch, mod, "default", NAMED)
    assert models.ends_on("default") == was and len(models.providers) == 1 and not models.keys


def test_the_name_of_a_saved_key_holds_nothing_of_a_sign_in(monkeypatch: pytest.MonkeyPatch) -> None:
    named = load(monkeypatch, Models(), {}).own_key_name
    held = "https://ana:{}@host.example.test/v1"
    for one, other in (("made-up", "else"), ("a/made-up", "a/else"), ("5#made-up", "5#else"), ("a@made-up", "a@else")):
        assert named(held.format(one)) == named(held.format(other)), one


@pytest.mark.parametrize("other", ["https://b.example.test/v1/t@x", "https://a.example.test:81/v1/t@x"])
def test_two_servers_never_share_the_name_of_a_saved_key(monkeypatch: pytest.MonkeyPatch, other: str) -> None:
    named = load(monkeypatch, Models(), {}).own_key_name
    assert named(other) != named("https://a.example.test/v1/t@x")


@pytest.mark.parametrize("state", [scripted_shared, fresh, on_sample_fake])
def test_a_model_named_by_hand_moves_what_the_stack_itself_put_there(
    monkeypatch: pytest.MonkeyPatch, state: Any
) -> None:
    """As on a new database, where a plain start has made no connection of the stack's own."""
    models = Models()
    state(models)
    point(monkeypatch, by_hand(monkeypatch, models), "default", NAMED)
    assert models.ends_on("default") == (OPENAI, NAMED)


@pytest.mark.parametrize(("model", "state"), [("fake", on_local(OPENAI)), (NAMED, fresh)])
def test_make_up_moves_no_connection_a_person_named_in_their_env_file(
    monkeypatch: pytest.MonkeyPatch, model: str, state: Any
) -> None:
    models = Models()
    theirs = models.connection("theirs", MINE)
    state(models)
    mod = load(monkeypatch, models, {"PROVIDER": "theirs", "OPENAI_API_KEY": "made-up-word"})
    monkeypatch.setattr(mod, "usable", lambda model: None)
    monkeypatch.setattr(mod.sys, "argv", ["demo_model.py", "--key", model])
    assert mod.main() == 0
    point(monkeypatch, mod, "default", model)
    assert models.providers[theirs]["baseUrl"] == MINE and models.providers[theirs]["keyRef"] is None


@pytest.mark.parametrize(
    "url",
    [
        "https://ana:made-up",
        "https://ana:made-up%40host.example.test/v1",
        "https://ana:made-up[::1]:8700/v1",
        "http://[::1]made-up",
        "https://[made-up]/v1",
        "https://ana:made/up@host.example.test",
        "https://ana:5#made-up@host.example.test",
        "https://made-up\uff20host.example.test",
        "https://ana made-up/v1",
        "made-up@host.example.test",
        "https://[::1%25made-up]:8700/v1",
        "https://host.example.test/made-up/v1",
        "https://host.example.test/v1?key=made-up",
        "https://ana:made-up@host.example.test/v1",
    ],
)
def test_a_line_says_the_server_of_an_address_and_no_more(monkeypatch: pytest.MonkeyPatch, url: str) -> None:
    said = load(monkeypatch, Models(), {}).address(url)
    assert said in ("https://host.example.test", "an address that cannot be shown"), said


def test_an_answer_that_repeats_what_it_was_sent_is_told_by_its_code(monkeypatch: pytest.MonkeyPatch) -> None:
    mod = load(monkeypatch, Models(), {})
    asked = httpx.Request("POST", "http://127.0.0.1:8730/v1/models/providers")
    for body, code in (
        ({"error": {"code": "invalid_address", "message": "made-up"}}, " invalid_address"),
        ({"error": {"code": "made-up word"}}, ""),
        ({"error": "made-up"}, ""),
        (["made-up"], ""),
    ):
        with pytest.raises(SystemExit) as stopped:
            mod.data(httpx.Response(422, json=body, request=asked))
        assert str(stopped.value) == f"demo-model: POST /v1/models/providers answered 422{code}"


def test_no_call_is_free_when_the_fake_is_named_off_this_machine(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    models = Models()
    models.shared_at = MINE
    models.alias("default", models.connection("fake-demo", MINE), "default")
    settings = {"OPS_MODELS_FAKE_OPENAI_URL": MINE, "OPENAI_API_KEY": "made-up-word"}
    mod = load(monkeypatch, models, settings)
    monkeypatch.setattr(mod.sys, "argv", ["demo_model.py", "--key", "fake"])
    assert mod.main() == 0
    point(monkeypatch, mod, "default", "fake")
    monkeypatch.delenv("KEEP_ADMIN_CHOICE")
    point(monkeypatch, mod, "default", "fake")
    assert models.keys == {} and models.ends_on("default") == (MINE, "default")
    printed = capsys.readouterr().out
    assert printed.count("may be paid") == printed.count("alias default:") > 1, printed
    for asked in (["--report"], ["--paid", "guardrail-check", "default"]):
        monkeypatch.setattr(mod.sys, "argv", ["demo_model.py", *asked])
        assert mod.main() == 0
        said = capsys.readouterr().out
        assert f"default on default at {shown(MINE)}" in said and "none" not in said, said
