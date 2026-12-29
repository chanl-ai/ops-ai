"""Credentials are explicit: a client made with none refuses, nothing is read from OPS_* variables or a saved login
unless the caller asks for it (`OpsAI.from_login`), a public-route client sends no credential, and the CLI says how to
sign in when it has no login."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from ops_ai import AsyncOpsAI, MissingCredential, OpsAI
from ops_ai.cli import main

BASE = "https://ops.test"


def _ops_environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A shell that would once have signed every client in: variables set and a login saved."""
    login = {"baseUrl": BASE, "apiKey": "ok_saved", "accessToken": "t_saved", "refreshToken": "r_saved"}
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"current": "local", "profiles": {"local": login}}))
    monkeypatch.setenv("OPS_CONFIG", str(config))
    monkeypatch.setenv("OPS_API_KEY", "ok_env")
    monkeypatch.setenv("OPS_TOKEN", "t_env")
    monkeypatch.setenv("OPS_BASE_URL", BASE)
    monkeypatch.setenv("OPS_TEAM", "team_env")


def test_a_client_with_no_credential_refuses_even_when_the_environment_and_a_saved_login_hold_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _ops_environment(monkeypatch, tmp_path)
    with pytest.raises(MissingCredential, match="api_key"):
        OpsAI(base_url=BASE)
    with pytest.raises(MissingCredential, match="from_login"):
        OpsAI()
    with pytest.raises(ValueError, match="base_url"):
        OpsAI(api_key="ok_given")


def test_an_anonymous_client_sends_no_credential_or_team_header(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _ops_environment(monkeypatch, tmp_path)
    seen: list[httpx.Request] = []

    def handler(r: httpx.Request) -> httpx.Response:
        seen.append(r)
        return httpx.Response(200, json={"success": True, "data": {"token": "t1", "refreshToken": "r1"}})

    ops = OpsAI.anonymous(BASE, http=httpx.Client(transport=httpx.MockTransport(handler)))
    ops.raw.platform.auth_sign_in({"email": "ana@bank.example", "password": "pw"})
    sent = {name.lower() for name in seen[0].headers}
    assert not sent & {"authorization", "x-api-key", "x-team-id"}, sent


def test_the_cli_with_no_login_says_how_to_sign_in_and_exits_1(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: Any
) -> None:
    monkeypatch.setenv("OPS_CONFIG", str(tmp_path / "none.json"))
    for name in ("OPS_API_KEY", "OPS_TOKEN", "OPS_BASE_URL", "OPS_PROFILE", "OPS_TEAM"):
        monkeypatch.delenv(name, raising=False)
    assert main(["agents", "list"]) == 1
    assert "opsai login" in capsys.readouterr().err


def _anonymous_login(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, login: dict[str, Any]) -> None:
    config = tmp_path / "config.json"
    config.write_text(
        json.dumps({"current": "dev", "profiles": {"dev": {"anonymous": True, "team": "team_ops", **login}}})
    )
    monkeypatch.setenv("OPS_CONFIG", str(config))


def test_an_anonymous_login_on_a_local_stack_names_the_team_and_sends_no_credential(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # A dev-auth stack names the person by the team header alone and refuses any token it did not sign.
    _anonymous_login(
        monkeypatch, tmp_path, {"baseUrl": "http://127.0.0.1", "services": {"kb": "http://127.0.0.1:8740"}}
    )
    seen: list[httpx.Request] = []

    def handler(r: httpx.Request) -> httpx.Response:
        seen.append(r)
        return httpx.Response(200, json={"success": True, "data": []})

    ops = OpsAI.from_login(http=httpx.Client(transport=httpx.MockTransport(handler)))
    ops.raw.kb.knowledge_bases_list()
    sent = {name.lower(): value for name, value in seen[0].headers.items()}
    assert sent.get("x-team-id") == "team_ops"
    assert not set(sent) & {"authorization", "x-api-key"}, sent


def test_a_missing_profile_and_a_profile_with_no_credential_name_different_fixes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # `dev` is in the file but holds a team only, so the fix is a credential; `ghost` is not in the file at all.
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"current": "dev", "profiles": {"dev": {"team": "t1"}}}))
    monkeypatch.setenv("OPS_CONFIG", str(config))
    with pytest.raises(MissingCredential, match=r"^No saved login") as missing:
        OpsAI.from_login("ghost")
    assert "holds no API key or token" not in str(missing.value)
    with pytest.raises(MissingCredential, match="holds no API key or token") as bare:
        OpsAI.from_login("dev")
    assert "anonymous" in str(bare.value)
    assert "No saved login" not in str(bare.value)


@pytest.mark.parametrize(
    "login",
    [
        {"baseUrl": "https://ops.example.com", "services": {"kb": "http://127.0.0.1:8740"}},
        {"baseUrl": "http://127.0.0.1", "services": {"kb": "https://kb.ops.example.com"}},
        {"baseUrl": "http://127.0.0.1.example.com"},
    ],
)
def test_an_anonymous_login_is_refused_for_any_address_that_is_not_local(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, login: dict[str, Any]
) -> None:
    _anonymous_login(monkeypatch, tmp_path, login)
    for base_url in (None, "https://ops.example.com"):
        with pytest.raises(
            MissingCredential, match=r"^Profile dev is anonymous, which only a local dev stack"
        ) as refused:
            OpsAI.from_login(base_url=base_url)
        assert "example.com" not in str(refused.value)


def _changed(address: str) -> None:
    ops = OpsAI(
        api_key="k", base_url=BASE, http=httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200)))
    )
    ops.config.base_url = address
    ops.raw.agents.agents_list()


LOGINS = {
    "both": "https://ana:pa55@ops.test",
    "a user only": "https://ana55@ops.test",
    "a password only": "https://:pa55@ops.test",
    "encoded": "https://ana%40bank:pa55%21@ops.test/base",
    "two at signs": "https://ana:pa55@x@ops.test",
    "a blank before and a tab inside": " ht\ttps://ana:pa55",
    "no scheme": "ana:pa55@ops.test",
    "a port that is no number": "https://ana:pa55@ops.test:abc",
    "a slash in the password": "https://ana:pa55/x@ops.test",
    "no host to read": "https://ana:pa55@[ops.test",
    "a slash missing": "https:/ana:pa55@ops.test",
    "backslashes": "https:\\\\ana:pa55@ops.test",
    "an encoded at sign": "https://ana:pa55%40ops.test",
    "a wide at sign": "https://ana55\uff20ops.test",
    "cut off after the password": "https://ana:pa55",
    "brackets": "https://ana:[pa55]@ops.test",
    "brackets round no address": "https://[pa55]:1",
    "a bracket form only one client could read": "http://[::1%pa55%a]:8700",
    "cut off before a bracketed host": "https://ana:pa55[::1]:8700",
    "a bracketed host inside the port": "https://ana:pa55.[::1]",
    "text after a bracketed host": "http://[::1]pa55",
    "a bracket form no client can call": "https://[v1.pa55]:1",
}


@pytest.mark.parametrize("address", LOGINS.values(), ids=LOGINS)
def test_an_address_that_holds_a_login_is_refused_with_where_the_key_goes_and_never_repeated(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str], address: str
) -> None:
    doors: list[Any] = [
        lambda: OpsAI(api_key="k", base_url=address),
        lambda: AsyncOpsAI(api_key="k", base_url=address),
        lambda: OpsAI(api_key="k", base_url=BASE, services={"agents": address}),
        lambda: OpsAI.anonymous(address),
        lambda: OpsAI.sign_in("ana@bank.example", "pw", base_url=address),
        OpsAI.from_login,
        lambda: _changed(address),
    ]
    monkeypatch.setenv("OPS_CONFIG", str(tmp_path / "config.json"))
    for name in ("OPS_API_KEY", "OPS_TOKEN", "OPS_BASE_URL", "OPS_PROFILE", "OPS_TEAM"):
        monkeypatch.delenv(name, raising=False)
    said: list[str] = []
    for saved in ({"apiKey": "k"}, {"anonymous": True}, {"accessToken": "t", "refreshToken": "s.r"}):
        profiles = {"default": {"baseUrl": address, **saved}}
        (tmp_path / "config.json").write_text(json.dumps({"profiles": profiles}))
        for door in doors:
            with pytest.raises(ValueError) as refused:
                door()
            assert refused.value.__context__ is None, "the reader's own error, which quotes the address, is kept"
            said.append(str(refused.value))
    as_a_dev_person = ["agents", "list", "--as", "admin", "--base-url", address]
    for command in (["agents", "list"], ["logout"], ["login", "--email", "ana@bank.example"], as_a_dev_person):
        assert main(command) == 1
        said.append(capsys.readouterr().err)
    for text in said:
        assert "api_key=" in text and "OPS_API_KEY" in text, text
        assert not [part for part in ("ana", "pa55", "ops.test") if part in text], text
    assert "refreshToken" in (tmp_path / "config.json").read_text(), "a sign-in that is still open was removed"


def test_a_renewal_refuses_an_address_that_holds_a_login_and_does_not_send_the_refresh_token(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    profile = {"baseUrl": BASE, "accessToken": "t", "refreshToken": "s.r"}
    (tmp_path / "config.json").write_text(json.dumps({"profiles": {"default": profile}}))
    monkeypatch.setenv("OPS_CONFIG", str(tmp_path / "config.json"))
    sent: list[str] = []

    def handler(r: httpx.Request) -> httpx.Response:
        sent.append(str(r.url))
        ops.config.services["platform"] = LOGINS["both"]
        return httpx.Response(401, json={})

    ops = OpsAI.from_login(http=httpx.Client(transport=httpx.MockTransport(handler)))
    with pytest.raises(ValueError, match=r"^The address of Ops AI holds a user name"):
        ops.agents.get("ag_1")
    assert sent == [f"{BASE}/api/agents/v1/agents/ag_1"]


@pytest.mark.parametrize(
    "address",
    [
        "https://ops.test",
        "https://ops.test/a@b",
        "https://ops.test?as=ana@bank.example",
        "https://@ops.test",
        "https://:@ops.test",
        "http://[::1]:8700",
        "http://[::1]",
        "http://[fe80::1%eth0]:8700/",
        "HTTP://127.0.0.1:8700/",
        "localhost:8700",
        "/api/agents",
    ],
)
def test_an_address_with_no_login_in_it_is_taken(address: str) -> None:
    assert OpsAI(api_key="k", base_url=address, services={"agents": address}).config.base_url == address
