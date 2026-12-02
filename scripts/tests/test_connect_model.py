"""deploy/fly/connect_model.py, by failure mode: prices sent as zero when none were given (models-service refuses 0/0
and never reaches the catalog price), one price alone accepted, and an uncatalogued model failing with the service's
raw 422 instead of saying which settings to set."""

from __future__ import annotations

import importlib.util
import io
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "deploy" / "fly" / "connect_model.py"
INSTALL = ROOT / "install.sh"


def load() -> Any:
    spec = importlib.util.spec_from_file_location("connect_model_under_test", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run(
    monkeypatch: pytest.MonkeyPatch,
    *prices: str,
    alias_status: int = 201,
    alias_body: str = "",
    seen: list | None = None,
) -> list[dict]:
    """Runs main() against a faked platform and models-service; returns the bodies posted to /v1/models/aliases."""
    cm = load()
    posted: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request.url.path)
        path = request.url.path
        if path == "/v1/models/providers":
            return httpx.Response(201, json={"data": {"id": "p1"}})
        if path == "/v1/models/aliases":
            posted.append(json.loads(request.content))
            data = {"data": {"name": "default", "version": 1}}
            return (
                httpx.Response(alias_status, json=data)
                if alias_status == 201
                else httpx.Response(alias_status, text=alias_body)
            )
        return httpx.Response(201, json={"data": {"secret": "k"}})

    transport = httpx.MockTransport(handler)
    real_client = httpx.Client
    monkeypatch.setattr(cm.httpx, "Client", lambda **kw: real_client(transport=transport, **kw))
    monkeypatch.setattr(
        cm.httpx,
        "post",
        lambda *a, **kw: httpx.Response(
            200, json={"data": {"token": "t", "principal": {"teamId": "t1"}}}, request=httpx.Request("POST", a[0])
        ),
    )
    monkeypatch.setattr(cm, "service_signer", lambda settings: None)
    monkeypatch.setattr(cm, "mint_service_token", lambda *a, **kw: "svc")
    monkeypatch.setattr(sys, "stdin", io.StringIO("pw\n"))
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "connect_model.py",
            "--base-url",
            "http://m/v1",
            "--alias",
            "default",
            "--model",
            "gpt-x",
            "--budget",
            "5",
            "--admin-email",
            "a@b.c",
            "--password-stdin",
            *prices,
        ],
    )
    cm.main()
    return posted


def test_no_prices_are_sent_when_none_are_given(monkeypatch: pytest.MonkeyPatch) -> None:
    (body,) = run(monkeypatch)
    assert "inputPerMillion" not in body and "outputPerMillion" not in body


def test_both_prices_are_sent_when_given(monkeypatch: pytest.MonkeyPatch) -> None:
    (body,) = run(monkeypatch, "--input-price", "1", "--output-price", "2")
    assert (body["inputPerMillion"], body["outputPerMillion"]) == ("1", "2")


@pytest.mark.parametrize("given", [("--input-price", "1"), ("--input-price", "1", "--output-price", "")])
def test_one_price_alone_is_refused_and_posts_nothing(monkeypatch: pytest.MonkeyPatch, given: tuple[str, ...]) -> None:
    seen: list[str] = []
    with pytest.raises(SystemExit) as stopped:
        run(monkeypatch, *given, seen=seen)
    assert "both --input-price and --output-price" in str(stopped.value)
    assert seen == []


PRICE_REQUIRED = json.dumps({"success": False, "error": {"code": "price_required", "message": "m", "status": 422}})


def test_price_required_tells_the_person_which_settings_to_set(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(SystemExit) as stopped:
        run(monkeypatch, alias_status=422, alias_body=PRICE_REQUIRED)
    message = str(stopped.value)
    assert "no price was given" in message
    assert "MODEL_INPUT_PRICE and MODEL_OUTPUT_PRICE" in message and "--input-price and --output-price" in message


def test_price_required_after_a_zero_price_says_zero_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(SystemExit) as stopped:
        run(monkeypatch, "--input-price", "0", "--output-price", "0", alias_status=422, alias_body=PRICE_REQUIRED)
    assert "a zero price is refused" in str(stopped.value)


@pytest.mark.parametrize("price", ["--model-input-price", "--model-output-price"])
def test_install_sh_refuses_one_price_on_a_re_run_before_preflight(tmp_path: Path, price: str) -> None:
    """A settings file already exists (the resume path of a failed first install), so questions() does not run."""
    docker_calls = tmp_path / "docker-calls"
    fake = tmp_path / "bin" / "docker"
    fake.parent.mkdir()
    fake.write_text(f'#!/bin/sh\necho "$@" >> {docker_calls}\nexit 1\n')
    fake.chmod(0o755)
    env_file = tmp_path / "ops-ai.env"
    env_file.write_text(
        "OPS_INSTALL_PROJECT=ops\nOPS_PUBLIC_PORT=8080\nOPS_INSTALL_DATABASE=builtin\nOPS_IMAGE_TAG=v1\n"
    )
    done = subprocess.run(
        ["bash", str(INSTALL), "--yes", "--env-file", str(env_file), price, "10"],
        capture_output=True,
        text=True,
        env={"PATH": f"{fake.parent}:/usr/bin:/bin", "HOME": str(tmp_path)},
        check=False,
    )
    assert done.returncode != 0 and "set both MODEL_INPUT_PRICE and MODEL_OUTPUT_PRICE" in done.stderr
    assert "Preflight" not in done.stdout and not docker_calls.exists()
