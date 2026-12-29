"""Which key goes to which server: a key goes only to the server it was given for, a key a person saved is never
written, and this run's key for the server it names is the one used there.

models-service is stood in at its HTTP edge. Every key is a made-up word naming the server it is for."""

from __future__ import annotations

import importlib.util
import json
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest
from test_demo_model_table import (
    AZURE,
    GATEWAY,
    NAMED,
    OPENAI,
    SCRIPT,
    TO_AZURE,
    TO_GATEWAY,
    Models,
    load,
    point,
    shown,
)

OTHER = "https://other.example.test/v1"
PERSONS = "word-of-a-person"
# The type says the server is called with OPENAI_API_KEY; an address alone does not.
PAID = {**TO_GATEWAY, "OPENAI_API_TYPE": "openai"}
SERVERS: dict[str, dict[str, str]] = {
    OPENAI: {},
    GATEWAY: PAID,
    OTHER: {"OPENAI_API_BASE": OTHER, "OPENAI_API_TYPE": "openai"},
    AZURE: TO_AZURE,
}
# Two servers whose addresses cannot be printed, so both print as the same words.
UNPRINTED = ["https://one.example.test/v1/t@a", "https://two.example.test/v1/t@a"]
QUERIED = ["https://gateway.example.test/v1?tenant=1", "https://gateway.example.test/v1?tenant=2"]
PORTS = ["https://one.example.test/v1/t@a", "https://one.example.test:8443/v1/t@a"]
SERVERS |= {url: {"OPENAI_API_BASE": url, "OPENAI_API_TYPE": "openai"} for url in UNPRINTED + QUERIED + PORTS}
# The server the settings name (None: none) and the key this run has. A third value marks a start that names no model,
# as one with no server is.
Start = tuple[str | None, str | None] | tuple[str, str | None, bool]


def start(monkeypatch: pytest.MonkeyPatch, models: Models, step: Start, *, by_up: bool = True, **more: str) -> Any:
    server, key, *plain = step
    settings = {**(SERVERS[server] if server else {}), **({"OPENAI_API_KEY": key} if key else {}), **more}
    if not key and server != AZURE:  # a server that needs a key is not started on without one
        settings.pop("OPENAI_API_TYPE", None)
    mod = load(monkeypatch, models, settings)
    monkeypatch.setattr(mod, "usable", lambda model: None)
    if not by_up:
        monkeypatch.delenv("KEEP_ADMIN_CHOICE")
    model = NAMED if server and not plain else "fake"
    monkeypatch.delenv("KEY_IS_SET", raising=False)
    if by_up and "KEY_IS_SET" not in more:  # make up: its key step, then the alias steps
        monkeypatch.setattr(mod.sys, "argv", ["demo_model.py", "--key", model])
        assert mod.main() == 0
        monkeypatch.setenv("KEY_IS_SET", "1")
    for name, value in more.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(mod.sys, "argv", ["demo_model.py"])
    point(monkeypatch, mod, "default", model)
    return mod


def sent(models: Models) -> dict[str, str | None]:
    """For each connection, its address and the key models-service would send there."""
    return {p["baseUrl"]: models.keys.get(p.get("keyRef") or "") for p in models.providers.values()}


def persons(url: str) -> Models:
    """`openai-local` at `url`, signing in with a key a person saved as `openai`."""
    models = Models()
    local = models.connection("openai-local", url)
    models.providers[local]["keyRef"] = "openai"
    models.alias("default", local, NAMED)
    models.keys["openai"] = PERSONS
    return models


PLAIN: Start = (None, None)
AT_OPENAI, AT_GATEWAY = (OPENAI, "word-for-openai"), (GATEWAY, "word-for-gateway")
# The starts in turn, and whether a person had saved a key first.
TURNS: dict[str, tuple[bool, list[Start]]] = {
    "openai-gateway": (False, [AT_OPENAI, AT_GATEWAY]),
    "openai-plain-gateway": (False, [AT_OPENAI, PLAIN, AT_GATEWAY]),
    "gateway-plain-openai": (False, [AT_GATEWAY, PLAIN, AT_OPENAI]),
    "gateway-plain-other": (False, [AT_GATEWAY, PLAIN, (OTHER, "word-for-other")]),
    "openai-plain-azure": (False, [AT_OPENAI, PLAIN, (AZURE, "word-for-azure")]),
    "renewed": (False, [AT_GATEWAY, PLAIN, (GATEWAY, "word-for-gateway-renewed")]),
    "persons-openai-plain-gateway": (True, [AT_OPENAI, PLAIN, AT_GATEWAY]),
    "no-key-the-second-time": (False, [AT_GATEWAY, PLAIN, (GATEWAY, None)]),
    "key-first-on-a-start-with-no-model": (False, [(GATEWAY, None), (GATEWAY, "word-for-gateway", True)]),
    "renewed-on-a-start-with-no-model": (False, [AT_GATEWAY, (GATEWAY, "word-for-gateway-renewed", True)]),
    "persons-on-a-start-with-no-model": (True, [(GATEWAY, "word-for-gateway", True)]),
    "moved-by-a-start-with-no-model": (False, [AT_OPENAI, (GATEWAY, "word-for-gateway", True)]),
    "addresses-that-differ-in-the-query": (False, [(QUERIED[0], "word-for-one"), (QUERIED[1], None)]),
    "two-ports-of-one-host": (False, [(PORTS[0], "word-for-one"), (PORTS[1], None)]),
    "unprinted-addresses": (False, [(UNPRINTED[0], "word-for-one"), (UNPRINTED[1], None)]),
}


@pytest.mark.parametrize("turn", TURNS, ids=list(TURNS))
def test_a_key_goes_only_to_the_server_it_was_given_for(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], turn: str
) -> None:
    had_one, starts = TURNS[turn]
    models = persons(str(starts[0][0])) if had_one else Models()
    given: dict[str, str] = {}
    for step in starts:
        server, key = step[0], step[1]
        start(monkeypatch, models, step)
        if server and key:
            given[server] = key
        if server in given:
            assert sent(models)[server] == given[server], sent(models)
        assert all(value in (None, given.get(url)) for url, value in sent(models).items()), sent(models)
    assert models.keys.get("openai") == (PERSONS if had_one else None)
    said = capsys.readouterr().out
    assert "set from OPENAI_API_KEY" in said and "word-" not in said, said


FAKE_AT = "http://127.0.0.1:8746/v1"
# A connection: its name, its address and the key name it signs in with.
Connection = tuple[str, str, str | None]
MINE: Connection = ("mine", OPENAI, "openai")


def own(url: str) -> str:
    """The name the script saves the key for `url` under."""
    spec = importlib.util.spec_from_file_location("demo_model_names", SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.own_key_name(url)


def named(name: str, **more: str) -> dict[str, str]:
    return {**TO_GATEWAY, "OPS_PROVIDER_KEY_NAME": name, **more}


FROM_ENV = {"OPS_PROVIDER_KEY_ENV": "MADE_UP_KEY", "MADE_UP_KEY": "word-gw"}


@dataclass
class Row:
    """One row of who saved what, what the settings name and what the run brings."""

    how: str  # "plain": make up naming no model; "up": make up naming one; "hand": make demo-model
    settings: dict[str, str]
    connections: list[Connection]
    saved: dict[str, str] = field(default_factory=dict)
    sends: dict[str, str | None] = field(default_factory=dict)  # per connection, the key sent after the run
    writes: str | None = None  # the key saved under the gateway's (or OpenAI's) own name
    stops: tuple[str, ...] = ()  # words of the one line
    never: str = "word-"  # what that line must not say
    says: str = ""  # words of a line a run that goes on prints


def persons_key(url: str = OPENAI) -> list[Connection]:
    return [("openai-local", url, "openai")]


GW_SAVED = {own(GATEWAY): "word-gw"}
TABLE: dict[str, Row] = {
    "no-server-set": Row(
        "hand",
        {"OPENAI_API_KEY": "word-o"},
        persons_key(),
        {"openai": PERSONS},
        sends={"openai-local": "word-o"},
        writes="word-o",
    ),
    "no-server-set-and-no-key": Row(
        "hand",
        {},
        [("openai-local", FAKE_AT, None)],
        stops=("set OPENAI_API_KEY",),
        never="OPS_PROVIDER_KEY_ENV",
    ),
    "the-run-brings-a-key": Row(
        "plain",
        {**PAID, "OPENAI_API_KEY": "word-gw"},
        persons_key(),
        {"openai": PERSONS},
        sends={"openai-local": "word-gw"},
        writes="word-gw",
    ),
    "already-there-on-a-person-s-key": Row(
        "plain",
        {**PAID, "OPENAI_API_KEY": "word-gw"},
        persons_key(GATEWAY),
        {"openai": PERSONS},
        sends={"openai-local": "word-gw"},
        writes="word-gw",
    ),
    "an-earlier-run-saved-it": Row(
        "plain",
        TO_GATEWAY,
        persons_key(),
        {"openai": PERSONS, **GW_SAVED},
        sends={"openai-local": "word-gw"},
    ),
    "already-there-and-no-key": Row(
        "plain",
        TO_GATEWAY,
        persons_key(GATEWAY),
        {"openai": PERSONS},
        sends={"openai-local": PERSONS},
    ),
    "the-host-in-other-letters": Row(
        "plain",
        {**PAID, "OPENAI_API_BASE": GATEWAY.replace("gateway", "Gateway"), "OPENAI_API_KEY": "word-gw"},
        [("openai-local", GATEWAY, own(GATEWAY))],
        GW_SAVED,
        sends={"openai-local": "word-gw"},
    ),
    "a-key-beside-an-address-alone": Row(
        "plain",
        {**TO_GATEWAY, "OPENAI_API_KEY": "word-for-openai"},
        persons_key(),
        {"openai": PERSONS},
        sends={"openai-local": None},
    ),
    "a-key-beside-an-address-alone-and-a-named-model": Row(
        "hand",
        {**TO_GATEWAY, "OPENAI_API_KEY": "word-for-openai"},
        [("openai-local", FAKE_AT, None)],
        sends={"openai-local": None},
    ),
    "keyless-server": Row("plain", TO_GATEWAY, persons_key(), {"openai": PERSONS}, sends={"openai-local": None}),
    "a-server-that-needs-a-key": Row(
        "plain",
        PAID,
        persons_key(),
        {"openai": PERSONS},
        stops=("set OPENAI_API_KEY", "both OPS_PROVIDER_KEY_NAME and OPS_PROVIDER_KEY_ENV"),
    ),
    "the-server-s-own-name-is-used-elsewhere": Row(
        "plain",
        {**PAID, "OPENAI_API_KEY": "word-gw"},
        [("openai-local", OPENAI, None), ("moved-by-hand", OTHER, own(GATEWAY))],
        GW_SAVED,
        stops=("moved-by-hand", "Settings > Model providers"),
    ),
    "a-person-s-openai-is-the-settings-name": Row(
        "plain",
        named("openai", OPENAI_API_KEY="word-gw", OPS_PROVIDER_KEY_ENV="OPENAI_API_KEY"),
        [("openai-local", OTHER, None), MINE],
        {"openai": PERSONS},
        sends={"openai-local": "word-gw", "mine": PERSONS},
        writes="word-gw",
    ),
    "the-settings-name-and-its-entry-move": Row(
        "plain",
        named("llm", OPS_MODEL_PROVIDER_KEYS=json.dumps({"llm": "word-gw"})),
        [("openai-local", OPENAI, "llm")],
        {"llm": "word-o"},
        sends={"openai-local": "word-gw"},
        writes="word-gw",
    ),
    "a-named-key-nothing-else-uses": Row(
        "hand",
        named("gateway"),
        [("openai-local", FAKE_AT, None)],
        {"gateway": PERSONS},
        sends={"openai-local": PERSONS},
    ),
    "a-named-key-used-at-another-server": Row(
        "hand",
        named("openai"),
        [("openai-local", FAKE_AT, None), MINE],
        {"openai": PERSONS},
        stops=("OPS_PROVIDER_KEY_ENV", "mine"),
        never="save",
    ),
    "a-plain-start-leaves-an-alias-it-has-no-key-to-move": Row(
        "plain",
        named("openai"),
        persons_key(),
        {"openai": PERSONS},
        sends={"openai-local": PERSONS},
        says=f"this run has no key for {shown(GATEWAY)}, so it is not moved",
    ),
    "a-server-that-may-take-no-key": Row(
        "up", TO_GATEWAY, [("openai-local", FAKE_AT, None)], sends={"openai-local": None}
    ),
    "azure-without-its-address": Row(
        "plain",
        {"OPENAI_API_TYPE": "azure"},
        persons_key(),
        {"openai": PERSONS},
        stops=("demo-model: OPENAI_API_BASE ",),
    ),
    "azure-without-its-version": Row(
        "plain",
        {"OPENAI_API_TYPE": "azure", "OPENAI_API_BASE": AZURE},
        persons_key(),
        {"openai": PERSONS},
        stops=("demo-model: OPENAI_API_VERSION ",),
    ),
    "a-blank-key-is-none": Row(
        "up",
        {**PAID, "OPENAI_API_KEY": "  "},
        persons_key(),
        {"openai": PERSONS},
        stops=("OPENAI_API_KEY is not set",),
    ),
    "a-name-with-no-key": Row(
        "hand",
        named("nobody", OPENAI_API_KEY="word-not-for-it"),
        [("openai-local", FAKE_AT, None)],
        stops=("Settings > Model providers", "OPS_PROVIDER_KEY_ENV"),
    ),
    "a-variable-with-no-name": Row(
        "plain",
        {**TO_GATEWAY, **FROM_ENV},
        persons_key(),
        {"openai": PERSONS},
        stops=("OPS_PROVIDER_KEY_NAME", "unset OPS_PROVIDER_KEY_ENV"),
    ),
    "make-up-names-a-model-with-no-key": Row(
        "up",
        {**PAID, "OPS_PROVIDER_KEY_NAME": "gateway"},
        persons_key(),
        {"gateway": PERSONS},
        stops=("OPS_PROVIDER_KEY_ENV",),
    ),
    "a-named-keyless-address-at-make-up": Row(
        "up",
        named("gateway"),
        persons_key(),
        {"gateway": PERSONS},
        stops=("OPS_PROVIDER_KEY_ENV", "saved in Settings does not count here", "make demo-model MODEL="),
    ),
    "the-named-variable-is-not-set": Row(
        "plain",
        named("openai", OPS_PROVIDER_KEY_ENV="OPENAI_API_KEY"),
        persons_key(),
        {"openai": PERSONS},
        stops=("OPENAI_API_KEY, which is not set", "unset OPS_PROVIDER_KEY_ENV"),
    ),
}


@pytest.mark.parametrize("row", TABLE, ids=list(TABLE))
def test_each_row_of_who_saved_what_sends_a_key_only_to_its_server(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], row: str
) -> None:
    case = TABLE[row]
    models = Models()
    for name, url, key_name in case.connections:
        made = models.connection(name, url)
        models.providers[made]["keyRef"] = key_name
        if name == "openai-local":
            models.alias("default", made, NAMED if url != FAKE_AT else "default")
    models.keys.update(case.saved)

    def signed() -> dict[str, str | None]:
        return {p["name"]: models.keys.get(p.get("keyRef") or "") for p in models.providers.values()}

    def run() -> None:
        mod = load(monkeypatch, models, case.settings)
        monkeypatch.setattr(mod, "usable", lambda model: None)
        monkeypatch.delenv("KEY_IS_SET", raising=False)
        model = "fake" if case.how == "plain" else NAMED
        if case.how == "hand":
            monkeypatch.delenv("KEEP_ADMIN_CHOICE")
        else:
            for step in ([["--need-key", NAMED]] if case.how == "up" else []) + [["--key", model]]:
                monkeypatch.setattr(mod.sys, "argv", ["demo_model.py", *step])
                assert mod.main() == 0
            monkeypatch.setenv("KEY_IS_SET", "1")
        point(monkeypatch, mod, "default", model)

    before = signed()
    if case.stops:
        with pytest.raises(SystemExit) as stopped:
            run()
        line = str(stopped.value)
        assert all(word in line for word in case.stops), line
        assert "\n" not in line and "word-" not in line and case.never not in line, line
        assert signed() == before and models.keys == case.saved, (signed(), models.keys)
        return
    run()
    at = GATEWAY if "OPENAI_API_BASE" in case.settings else OPENAI
    assert signed() == case.sends, signed()
    assert models.keys == {**case.saved, **({own(at): case.writes} if case.writes else {})}, models.keys
    said = capsys.readouterr().out
    assert case.says in said and "word-" not in said, said
    assert [p["baseUrl"] for p in models.providers.values()] == [
        case.connections[0][1] if case.says else at,
        *[url for _, url, _ in case.connections[1:]],
    ], models.providers


def test_the_key_step_and_every_line_around_it_show_no_key(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """make up's key step saves the key and the alias steps only point at it; a refused save repeats nothing it was
    sent; OpenAI is not asked about another server's key."""
    models = Models()
    mod = load(monkeypatch, models, {**PAID, "OPENAI_API_KEY": "word-for-gateway"})
    monkeypatch.setattr(mod.httpx, "get", lambda *a, **k: pytest.fail("sent another server's key to OpenAI"))
    monkeypatch.setattr(mod.sys, "argv", ["demo_model.py", "--key", NAMED])
    assert mod.main() == 0
    assert list(models.keys.values()) == ["word-for-gateway"] and not models.providers
    # A connection made by hand with no key, for an alias no step of make up points, takes the key too.
    by_hand = Models()
    by_hand.alias("builder", by_hand.connection("openai-local", GATEWAY), NAMED)
    mod = load(monkeypatch, by_hand, {**PAID, "OPENAI_API_KEY": "word-for-gateway"})
    monkeypatch.setattr(mod.sys, "argv", ["demo_model.py", "--key", "fake"])
    assert mod.main() == 0
    assert sent(by_hand) == {GATEWAY: "word-for-gateway"}, sent(by_hand)
    mod = load(monkeypatch, models, {**PAID, "OPENAI_API_KEY": "word-for-gateway"})
    monkeypatch.setattr(mod.httpx, "get", lambda *a, **k: pytest.fail("sent another server's key to OpenAI"))
    # The guard before the stack is touched: another server's key is not tried on OpenAI, and a name with no key says
    # what to set.
    monkeypatch.setattr(mod.sys, "argv", ["demo_model.py", "--need-key", NAMED])
    assert mod.main() == 0
    monkeypatch.setenv("OPENAI_API_TYPE", "openai")  # a server that needs a key
    monkeypatch.setenv("OPS_PROVIDER_KEY_NAME", "nobody")
    with pytest.raises(SystemExit) as guarded:
        mod.main()
    assert "OPS_PROVIDER_KEY_ENV" in str(guarded.value) and "OPENAI_API_KEY" not in str(guarded.value), guarded.value
    monkeypatch.delenv("OPENAI_API_TYPE")
    monkeypatch.delenv("OPS_PROVIDER_KEY_NAME")
    handle = models.handle

    def refusing(req: httpx.Request) -> httpx.Response:
        if req.method == "PUT" and "/provider-keys/" in req.url.path:
            return httpx.Response(422, text=f"refused: {req.content.decode()}")
        return handle(req)

    monkeypatch.setattr(models, "handle", refusing)
    # The alias step is told the key is there, so it writes none and is refused nothing.
    start(monkeypatch, models, (GATEWAY, "word-for-gateway"), KEY_IS_SET="1")
    with pytest.raises(SystemExit) as stopped:
        start(monkeypatch, models, (OTHER, "word-for-other"))
    said = capsys.readouterr().out + str(stopped.value)
    assert "answered 422" in said and "word-" not in said, said
