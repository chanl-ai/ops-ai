"""An app name exported in the shell wins over staging.env, and each script that signs in on staging takes it only
when it starts with the configured prefix. The names are made up and nothing is sent: each stops while it reads them."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "deploy" / "fly" / "staging")]

import api_as  # noqa: E402
import demo_model  # noqa: E402
import mailbox_demo  # noqa: E402
import stg_env  # noqa: E402


def demo_address() -> str:
    unset = dict.fromkeys(("origin", "bank", "bank_env", "mail_env", "admin_env", "people"))
    a = argparse.Namespace(env="staging", egress_range=[], **unset)
    return mailbox_demo.place_of(a).origin


ADDRESSES: dict[str, Callable[[], str]] = {
    "court-order-demo": demo_address,
    "api": lambda: api_as.addresses("staging")["platform"],
    "demo-model": lambda: demo_model.staging_gateway()[0],
}


@pytest.fixture(autouse=True)
def staging_names(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    names = "STG_APP_PREFIX=desk-stg\nSTG_APP=desk-stg-web\nSTG_DB_APP=desk-stg-db\n"
    (tmp_path / "staging.env").write_text(names)
    (tmp_path / "model-key-staging").write_text("mk_test")
    monkeypatch.setenv("OPS_STAGING_CONFIG", str(tmp_path))
    for name in ("STG_APP", "STG_APP_PREFIX", "STG_DB_APP", "STG_URL"):
        monkeypatch.delenv(name, raising=False)

    def sent(*_a: object, **_k: object) -> None:
        pytest.fail("a request was sent")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", sent)


@pytest.mark.parametrize("command", ADDRESSES)
def test_an_exported_app_outside_the_prefix_is_refused_before_anything_is_sent(
    command: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("STG_APP", "elsewhere-web")
    with pytest.raises(SystemExit) as stopped:
        ADDRESSES[command]()
    said = f"{stopped.value} {getattr(stopped.value, 'message', '')} {capsys.readouterr().err}"
    assert "STG_APP must start with desk-stg" in said, said


@pytest.mark.parametrize("command", ADDRESSES)
def test_an_exported_app_with_the_prefix_is_used(command: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("STG_APP", "desk-stg-try")
    assert ADDRESSES[command]().startswith("https://desk-stg-try.fly.dev")


@pytest.mark.parametrize("line", ["", "STG_APP_PREFIX=\n", "STG_APP_PREFIX=   \n"], ids=["missing", "blank", "spaces"])
@pytest.mark.parametrize("exported", [None, "", "  "], ids=["unset", "exported-blank", "exported-spaces"])
def test_an_app_is_held_to_the_default_prefix_when_none_is_given(
    line: str, exported: str | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "staging.env").write_text(f"{line}STG_APP=elsewhere-web\nSTG_DB_APP=elsewhere-db\n")
    if exported is not None:
        monkeypatch.setenv("STG_APP_PREFIX", exported)
    with pytest.raises(SystemExit) as stopped:
        api_as.addresses("staging")
    assert f"STG_APP must start with {stg_env.DEFAULT_PREFIX}" in str(stopped.value)


def test_a_prefix_set_in_the_environment_wins_over_a_blank_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "staging.env").write_text("STG_APP_PREFIX=\nSTG_APP=desk-stg-web\nSTG_DB_APP=desk-stg-db\n")
    monkeypatch.setenv("STG_APP_PREFIX", "desk-stg")
    assert ADDRESSES["api"]().startswith("https://desk-stg-web.fly.dev")
