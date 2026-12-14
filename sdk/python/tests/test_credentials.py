"""Credentials are explicit: a client made with none refuses, nothing is read from OPS_* variables or a saved login
unless the caller asks for it (`OpsAI.from_login`), a public-route client sends no credential, and the CLI says how to
sign in when it has no login."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from ops_ai import MissingCredential, OpsAI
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
