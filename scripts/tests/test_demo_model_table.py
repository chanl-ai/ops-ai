"""Where each alias ends, on which model id and what is said, for every start of a local stack. Three rules decide each
row: nothing named and no settings is the fake, and nothing paid is reached without a line that says so; settings set,
their server is the one called, never an older address; a person's choice stays, and the line says it may be paid.

models-service is stood in at its HTTP edge. Every key and address is made up, and nothing leaves the process."""

from __future__ import annotations

import functools
import importlib.util
import json
import sys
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
            held = self.providers[path.rsplit("/", 1)[1]]
            no_path = not httpx.URL(body["baseUrl"]).path.strip("/")
            assert held["type"] != "azure-openai" or no_path, "Azure takes no path"
            held.update(body)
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
    for name in ("RUN_ALIASES", "REPORT_AT_END", "EFFORT", "VIA", "OPS_MODELS_FAKE_OPENAI_URL", "OPS_FAKE_OPENAI_PORT"):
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


def with_theirs(state: Any) -> Any:
    def both(models: Models) -> None:
        state(models)
        models.connection("theirs", MINE)

    return both


def with_builder(state: Any) -> Any:
    """The state with a second alias on `openai-local`."""

    def both(models: Models) -> None:
        state(models)
        models.alias("builder", "prov_openai-local", NAMED)

    return both


ELSEWHERE = {"OPS_MODELS_FAKE_OPENAI_URL": MINE}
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
    # An alias set by hand on the connection moves with it, and a line names it.
    "none-none-another-moves-along": (
        NONE,
        "fake",
        with_builder(on_local(OPENAI)),
        FAKE,
        "default",
        f"alias builder: on openai-local too, as {NAMED}; it now calls {shown(FAKE)}",
    ),
    "set-none-another-moves-along": (
        TO_GATEWAY,
        "fake",
        with_builder(on_local(OPENAI)),
        GATEWAY,
        NAMED,
        f"alias builder: on openai-local too, as {NAMED}; it now calls {shown(GATEWAY)}, and its calls may be paid",
    ),
    # One address in two spellings of its host; a path in other letters is another address.
    "set-none-host-in-capitals": (
        {"OPENAI_API_BASE": GATEWAY.replace("https://gateway", "HTTPS://Gateway")},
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
    # A connection a person named in their env file is not make up's to move.
    "none-none-provider-in-the-env-file": (
        {"PROVIDER": "theirs"},
        "fake",
        with_theirs(on_local(OPENAI)),
        FAKE,
        "default",
        "provider openai-local: moved",
    ),
    "none-named-provider-in-the-env-file": (
        {"PROVIDER": "theirs"},
        NAMED,
        with_theirs(fresh),
        OPENAI,
        NAMED,
        "provider openai-local: created",
    ),
    # A stand-in that OPS_MODELS_FAKE_OPENAI_URL names on another machine can pass calls on.
    "none-none-fake-elsewhere": (ELSEWHERE, "fake", on_a_repointed_sample_fake, MINE, "default", "may be paid"),
    "hand-none-fake-elsewhere": (ELSEWHERE | HAND, "fake", on_local(MINE, "default"), MINE, "default", "may be paid"),
    # By hand: what the stack itself put there moves, a new database included; a person's choice needs CREATE=1.
    "hand-named-shared": (HAND, NAMED, fresh, OPENAI, NAMED, "created"),
    "hand-named-scripted-shared": (HAND, NAMED, scripted_shared, OPENAI, NAMED, "created"),
    "hand-named-sample-fake": (HAND, NAMED, on_sample_fake, OPENAI, NAMED, "->"),
    "hand-named-other-type": (HAND | TO_AZURE, NAMED, on_local(FAKE, "default"), AZURE, NAMED, "created"),
    "hand-named-persons-alias": (HAND, NAMED, on_a_persons, MINE, "theirs-model", "CREATE=1 makes it"),
    "hand-named-repointed-sample-fake": (HAND, NAMED, on_a_repointed_sample_fake, MINE, "default", "CREATE=1 makes it"),
    "hand-named-mistyped-provider": (
        HAND | {"PROVIDER": "openai-locl"},
        NAMED,
        on_sample_fake,
        FAKE,
        "default",
        "connection openai-locl in this account; CREATE=1 makes it",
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
    refused = ""
    try:
        point(monkeypatch, mod, "default", model)
    except SystemExit as stopped:
        refused = str(stopped)
    said = capsys.readouterr().out + refused
    assert bool(refused) is ("CREATE=1" in words), said
    assert models.ends_on("default") == (address, model_id), said
    assert words in said, said
    if not settings and model == "fake" and address == FAKE:
        assert "may be paid" not in said, said


def test_a_paid_start_leaves_every_other_alias_on_the_fake(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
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

    def checked() -> tuple[int, str]:
        capsys.readouterr()
        monkeypatch.setitem(sys.modules, "demo_model", load(monkeypatch, models, NONE))
        spec = importlib.util.spec_from_file_location("model_check_table", SCRIPT.with_name("model_check.py"))
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod.check(), capsys.readouterr().out

    # A paid start and a plain one, twice: the connections the stack made are all on this machine again, whichever
    # server they were at, and also when a start that names a model for more aliases has emptied one in between.
    default, extract, *_ = six = ("default", "extract", "guardrail-check", "memory-extract", "gpt-5.5", "builder")
    scripted = {name: (FAKE, name) for name in six}
    azure = TO_AZURE | {"OPENAI_API_KEY": "made-up-word"}
    for at, more, made in ((NONE, (), 2), (NONE, six, 2), (TO_GATEWAY, (), 2), (azure, (), 2), (azure, six, 2)):
        models = Models()
        local = models.connection("openai-local", FAKE)
        for name in six:
            models.alias(name, local, name)
        for _ in range(2):
            up(default, extract, points=(default, extract), at=at)
            assert (checked()[0], models.ends_on("builder")) == (1, scripted["builder"])
            if more:
                up(*more, points=more)
            assert up(points=six) == scripted
            code, said = checked()
            assert (code, "every alias is on this machine" in said) == (0, True), said
            assert len(models.providers) == made, models.providers
        assert {p["keyRef"] for p in models.providers.values()} == {None}

    # What a person made or pointed elsewhere, and what still holds an alias, stays as it is and is named.
    up(default, extract, points=(default, extract))
    set_by_start = models.providers["prov_openai-local-named"].copy()
    for name, change, on_it in (
        ("theirs", {}, ()),
        ("openai-local-eu", {}, ()),
        ("openai-local-named", {"baseUrl": MINE}, ("default",)),
        ("openai-local-named", {"keyRef": "their-key"}, ("default",)),
        ("openai-local-named", {"baseUrl": MINE, "keyRef": None}, ()),
        ("openai-local-named", {}, ("default", "their-alias")),
        ("openai-local-named", {"baseUrl": "http://127.0.0.1:11434/v1", "keyRef": None}, ("default",)),
        ("fake-demo", {"baseUrl": MINE, "keyRef": None}, ("default",)),
    ):
        models = Models()
        local = models.connection("openai-local", FAKE)
        kept = models.providers[f"prov_{name}"] = set_by_start | {"id": f"prov_{name}", "name": name} | change
        for alias in (*six, *on_it):
            models.alias(alias, kept["id"] if alias in on_it else local, NAMED if alias in on_it else alias)
        was = kept.copy()
        up(points=six)
        assert models.providers[was["id"]] == was
        code, said = checked()
        here = "127.0.0.1" in was["baseUrl"]
        assert code == (0 if here else 1), said
        assert (f"connection {name} calls {shown(was['baseUrl'])}" in said) is not here, said
    # The staging gateway's connection goes back as well once its last alias has left it. With a server in the settings,
    # or a model named, an empty one stays.
    at_staging = {"baseUrl": GATEWAY, "keyRef": "staging-gateway"}
    models.providers = {local: models.providers[local]}
    kept = models.providers["prov_openai-local-named"] = set_by_start | at_staging
    models.alias("default", kept["id"], NAMED)
    up(points=six)
    assert (kept["baseUrl"], kept["keyRef"], checked()[0]) == (FAKE, None, 0)
    kept.update(set_by_start)
    up(points=six, at=TO_GATEWAY)
    assert kept == set_by_start
    empty = set_by_start | {"id": "prov_empty", "name": "openai-local-openai-compatible"}
    models.providers["prov_empty"] = empty.copy()
    up(default, points=(default,))
    assert models.providers["prov_empty"] == empty
    # An Azure connection goes back to the fake's server however its address ends.
    empty = empty | {"type": "azure-openai", "baseUrl": AZURE, "keyRef": "staging-gateway"}
    for path in ("/v1/", "/openai/v1"):
        models.providers["prov_empty"] = empty.copy()
        models.alias("default", "prov_empty", NAMED)
        up(points=(default,), at={"OPS_MODELS_FAKE_OPENAI_URL": f"http://127.0.0.1:8746{path}"})
        assert models.providers["prov_empty"]["baseUrl"] == "http://127.0.0.1:8746"


def test_no_line_shows_more_of_an_address_than_its_server(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The lines for a connection made, moved, left and switched; then every odd form an address can take."""
    secret = "https://user:made-up@gateway.example.test/v1?key=made-up"
    for state in (shared_at(secret), on_local(FAKE, "default"), on_local(secret, "old")):
        models = Models()
        state(models)
        mod = load(monkeypatch, models, {"OPENAI_API_BASE": secret})
        for model in (NAMED, NAMED, "gpt-4.1-mini", "fake"):
            point(monkeypatch, mod, "default", model)
    said = capsys.readouterr().out
    assert "gateway.example.test" in said and "made-up" not in said, said
    unread = load(monkeypatch, Models(), {"OPENAI_API_BASE": "https://u:p[made-up]x@host/v1"})
    with pytest.raises(SystemExit) as stopped:
        unread.model_settings()
    assert "OPENAI_API_BASE" in str(stopped.value) and "made-up" not in str(stopped.value), stopped.value
    for url in (
        "https://ana:made-up@host.example.test/v1",
        "https://host.example.test/made-up/v1",
        "HTTPS://Host.example.test?key=made-up",
    ):
        assert mod.address(url) == "https://host.example.test", url
    assert mod.address("http://ana:made-up@[::1]:8700/v1") == "http://[::1]:8700"
    # The name a key is saved under is printed too, and a short password could be guessed from its digest.
    for one, other in (("made-up", "else"), ("a/made-up", "a/else"), ("a@made-up", "a@else")):
        held = "https://ana:{}@host.example.test/v1"
        assert mod.own_key_name(held.format(one)) == mod.own_key_name(held.format(other)), one
    for url in (
        "https://ana:made-up",
        "https://ana:made-up%40host.example.test/v1",
        "https://ana:made-up[::1]:8700/v1",
        "http://[::1]made-up",
        "https://[made-up]/v1",
        "https://[dead:beef]/v1",
        "https://ana:made/up@host.example.test",
        "https://ana:5#made-up@host.example.test",
        "https://made-up\uff20host.example.test",
        "https://\u212aost.example.test",  # a sign that is the letter k once letter case is left out
        "https://ana made-up/v1",
        "made-up@host.example.test",
        "https://[::1%25made-up]:8700/v1",
        "https://host.example.test:99999/v1",
    ):
        assert mod.address(url) == "an address that cannot be shown", url


def test_the_last_lines_name_every_alias_that_may_be_paid(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    models = Models()
    models.shared_at = GATEWAY
    mod = load(monkeypatch, models, {**TO_GATEWAY, "REPORT_AT_END": "1"})

    def lines(*asked: str) -> str:
        monkeypatch.setattr(mod.sys, "argv", ["demo_model.py", *asked])
        assert mod.main() == 0
        return capsys.readouterr().out

    # While the start runs, a line says what stays and leaves the cost to the end: the sample team may move it.
    point(monkeypatch, mod, "default", "fake")
    said = capsys.readouterr().out
    assert "alias default: " in said and "left as is" in said and "may be paid" not in said, said
    assert f"default on default at {shown(GATEWAY)}" in lines("--report")
    point(monkeypatch, mod, "default", NAMED)
    said = capsys.readouterr().out
    assert f"alias default: created on {NAMED}" in said and "may be paid" not in said, said
    models.shared["bank-standard"] = Models.record("bank-standard", "prov_install_scripted", "scripted-standard")
    on_sample_fake(models)
    models.alias("builder", models.connection("theirs", "http://user:made-up@localhost:11434/v1?k=v"), "own")
    report = lines("--report")
    assert "builder on own at http://localhost:11434" in report and "may be paid" in report, report
    assert "default" not in report and "bank-standard" not in report and "made-up" not in report, report
    assert "builder" not in lines("--report", "builder")
    paid = lines("--paid", "guardrail-check", "default", "builder")
    assert "paid model: builder on own" in paid and "on the fake: default" in paid, paid
    # An account that is not sent the address is told where a start puts it.
    models.account.clear()
    models.shared_at = None
    assert f"puts it on {shown(GATEWAY)}, and its calls may be paid" in lines("--report")

    def down() -> dict[str, str]:
        raise httpx.ConnectError("made-up")

    monkeypatch.setattr(mod, "admin_headers", down)
    monkeypatch.setattr(mod.sys, "argv", ["demo_model.py", "--report"])
    assert mod.main() == 1
    failed = capsys.readouterr().out
    assert failed.count("\n") == 1 and "could not read which aliases may be paid" in failed, failed


@pytest.mark.parametrize(
    ("kind", "at"), [("", MINE), ("openai-compatible", FAKE), ("azure-openai", FAKE)], ids=["persons", "own", "azure"]
)
def test_the_sample_team_moves_only_what_the_stack_put_there(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], kind: str, at: str
) -> None:
    models = Models()
    models.shared_at = MINE
    if kind:
        models.alias("default", models.connection(f"openai-local-{kind}", GATEWAY, kind), NAMED)
    load(monkeypatch, models, {})
    monkeypatch.syspath_prepend(str(SCRIPT.parent))
    import sample_team  # noqa: PLC0415

    transport = httpx.MockTransport(models.handle)
    monkeypatch.setattr(sample_team.httpx, "Client", functools.partial(httpx.Client, transport=transport))
    admin: Any = type("Admin", (), {"token": "t", "team": ""})()
    sample_team.ensure_fake_aliases({"modelAlias": "bank-assist", "modelAliases": ["default"]}, admin)
    assert models.ends_on("default") == (at, "default")
    assert ("may be paid" in capsys.readouterr().out) is (at == MINE)


def test_a_named_model_is_tried_with_the_key_before_anything_moves(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every name the start would use, with the key as it is read: without the blanks around it."""
    mod = load(monkeypatch, Models(), {"OPENAI_API_KEY": " made-up \n"})
    sent: list[str] = []

    def listed(url: str, headers: dict[str, str], **_: object) -> httpx.Response:
        sent.append(headers["Authorization"])
        return httpx.Response(200, json={"data": [{"id": NAMED}, {"id": "gpt-5.4-nano"}]})

    monkeypatch.setattr(mod.httpx, "get", listed)
    monkeypatch.setattr(mod, "admin_headers", lambda: pytest.fail("asked the stack"))
    monkeypatch.setattr(mod.sys, "argv", ["demo_model.py", "--need-key", NAMED, "fake", "gpt-none", "gpt-5.4-nano"])
    with pytest.raises(SystemExit, match="cannot use gpt-none"):
        mod.main()
    assert set(sent) == {"Bearer made-up"}, sent
    # A key with a character no header takes fails while the request is built, and the error quotes it.
    monkeypatch.setattr(mod.httpx, "get", lambda url, **k: httpx.Request("GET", url, headers={"X": "made-up\u2019"}))
    with pytest.raises(SystemExit) as stopped:
        mod.usable(NAMED)
    assert "made-up" not in str(stopped.value) and "\n" not in str(stopped.value), stopped.value
