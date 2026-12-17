"""deploy/fly/connect_model.py, by failure mode: prices sent as zero when none were given (models-service refuses 0/0
and never reaches the catalog price), one price alone accepted, and an uncatalogued model failing with the service's
raw 422 instead of saying which settings to set."""

from __future__ import annotations

import importlib.util
import io
import json
import os
import stat
import subprocess
import sys
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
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


KEY_NAMES = ("OPS_MODELS_KEY_AGENTS", "OPS_MODELS_KEY_KB", "OPS_MODELS_KEY_DOCUMENTS")
REAL_CLIENT = httpx.Client


def keys_only(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    *,
    held: dict[str, str] | None = None,
    works: bool = False,
    exists: bool = False,
    refused: str | None = None,
    secrets: Path | None = None,
    seen: list[tuple[str, dict]] | None = None,
) -> tuple[list[tuple[str, dict]], str, str]:
    """Runs `--keys-only` against a faked models-service. `held` is the machine's OPS_MODELS_KEY_* env and `works`
    whether models-service accepts those; `exists` makes issue answer 409; `refused` names a purpose whose rotation
    answers 500; `secrets` is passed as --secrets-file. Returns the calls, stdout and stderr. A run that exits never
    returns, so a test that expects the exit passes `seen` and reads the requests from it."""
    monkeypatch.syspath_prepend(str(SCRIPT.parent))
    # The module connect_model imports from its own folder, so the probe the test fakes is the one it calls.
    check_model_keys = importlib.import_module("check_model_keys")
    cm = load()
    calls: list[tuple[str, dict]] = seen if seen is not None else []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else {}
        calls.append((request.url.path, body))
        key = body.get("id") or request.url.path.split("/")[-2]
        if key == refused and request.url.path.endswith("/rotate"):
            return httpx.Response(500, json={"success": False, "error": {"code": "internal"}})
        if request.url.path == "/v1/models/keys":
            if exists:
                return httpx.Response(409, json={"success": False, "error": {"code": "key_exists"}})
            return httpx.Response(201, json={"data": {"id": key, "secret": f"mk_issued_{key.split(':')[1]}"}})
        return httpx.Response(200, json={"data": {"id": key, "secret": f"mk_rotated_{key.split(':')[1]}"}})

    transport = httpx.MockTransport(handler)
    # The class as imported, not httpx.Client: a test that runs this twice would otherwise wrap its own earlier fake.
    monkeypatch.setattr(cm.httpx, "Client", lambda **kw: REAL_CLIENT(transport=transport, **kw))
    monkeypatch.setattr(
        cm.httpx, "post", lambda *a, **kw: pytest.fail(f"keys-only signed in or reached the platform: {a}")
    )
    monkeypatch.setattr(cm, "service_signer", lambda settings: None)
    monkeypatch.setattr(cm, "mint_service_token", lambda *a, **kw: "svc")
    monkeypatch.setattr(
        check_model_keys, "probe", lambda base, secret: (400, "tenant_required") if works else (401, "")
    )
    for name in KEY_NAMES:
        monkeypatch.delenv(name, raising=False)
    for name, value in (held or {}).items():
        monkeypatch.setenv(name, value)
    argv = ["connect_model.py", "--keys-only", "--budget", "50", "--models-url", "http://m"]
    monkeypatch.setattr(sys, "argv", [*argv, *(["--secrets-file", str(secrets)] if secrets else [])])
    cm.main()
    out = capsys.readouterr()
    return calls, out.out, out.err


def test_keys_only_issues_each_missing_purpose_key_into_a_private_secrets_file(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """Fails when it signs in or makes a provider or alias (the account's model stays as it is), when kb-service does
    not get agents' value, when another user on the machine can read the file, or when a value reaches stdout or stderr
    (the caller shows both)."""
    secrets = tmp_path / "secrets.env"
    calls, out, err = keys_only(monkeypatch, capsys, secrets=secrets)
    assert [path for path, _ in calls] == ["/v1/models/keys", "/v1/models/keys"]
    assert {body["id"]: (body["kind"], body["budget"]) for _, body in calls} == {
        "purpose:agents": ("purpose", "50"),
        "purpose:documents": ("purpose", "50"),
    }
    assert secrets.read_text().splitlines() == [
        "OPS_MODELS_KEY_AGENTS=mk_issued_agents",
        "OPS_MODELS_KEY_KB=mk_issued_agents",
        "OPS_MODELS_KEY_DOCUMENTS=mk_issued_documents",
    ]
    assert stat.S_IMODE(secrets.stat().st_mode) == 0o600
    assert out == "" and "mk_" not in err and "purpose:agents" in err


def test_keys_only_rotates_a_key_that_exists_but_whose_secret_the_machine_lost(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """Fails when a re-run after a failed import stops at the 409 and leaves the key with a secret nobody holds, or
    when an accepted rotation is not reported as rotated (the check that a refused one is not)."""
    secrets = tmp_path / "secrets.env"
    calls, _, err = keys_only(monkeypatch, capsys, exists=True, secrets=secrets)
    rotated = [(path, body) for path, body in calls if path.endswith("/rotate")]
    assert rotated == [
        ("/v1/models/keys/purpose:agents/rotate", {"overlapSeconds": 0}),
        ("/v1/models/keys/purpose:documents/rotate", {"overlapSeconds": 0}),
    ]
    assert "OPS_MODELS_KEY_KB=mk_rotated_agents" in secrets.read_text().splitlines()
    assert "rotated" in err


def test_keys_only_does_not_say_rotated_for_a_rotation_that_models_service_refused(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """Fails when "rotated" is printed before the answer is checked: the person reads a refused rotation as done and
    the old secret as dead."""
    with pytest.raises(SystemExit) as stopped:
        keys_only(monkeypatch, capsys, exists=True, refused="purpose:agents", secrets=tmp_path / "secrets.env")
    # The exit names the refused request; argparse's exit is the int 2.
    assert isinstance(stopped.value.code, str) and "/v1/models/keys/purpose:agents/rotate: 500" in stopped.value.code
    assert "rotated" not in capsys.readouterr().err


def test_keys_only_leaves_alone_a_purpose_whose_secrets_models_service_accepts(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """Fails when a healthy install has its working keys reissued (a rotation would break the running services)."""
    secrets = tmp_path / "secrets.env"
    held = dict.fromkeys(KEY_NAMES, "mk_working")
    calls, out, _ = keys_only(monkeypatch, capsys, held=held, works=True, secrets=secrets)
    assert calls == [] and out == "" and secrets.read_text() == ""


def test_keys_only_with_a_secrets_file_never_puts_a_value_on_stdout_or_stderr(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """Fails when any outcome of a run writes a key value anywhere but the file: issued, rotated, left alone (the held
    values are not echoed) and refused partway, after the first key's value was already in hand. Every outcome but the
    refused one must also have put the values in the file, so an empty file cannot pass."""
    outcomes: dict[str, dict[str, Any]] = {
        "issued": {},
        "rotated": {"exists": True},
        "left alone": {"held": dict.fromkeys(KEY_NAMES, "mk_working"), "works": True},
        "refused partway": {"exists": True, "refused": "purpose:documents"},
    }
    for name, given in outcomes.items():
        secrets = tmp_path / f"{name}.env"
        if "refused" in given:
            with pytest.raises(SystemExit) as stopped:
                keys_only(monkeypatch, capsys, secrets=secrets, **given)
            # The exit names the refused request; argparse's exit is the int 2.
            assert isinstance(stopped.value.code, str) and "purpose:documents/rotate: 500" in stopped.value.code
            shown = capsys.readouterr()
            out, err = shown.out, shown.err
        else:
            _, out, err = keys_only(monkeypatch, capsys, secrets=secrets, **given)
            assert ("mk_" in secrets.read_text()) == (name != "left alone"), name
        assert "mk_" not in out + err, name


def test_keys_only_without_a_secrets_file_is_refused_before_any_request_and_shows_no_value(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Fails when a run with no --secrets-file reaches models-service (it would issue or rotate keys whose values then
    have no private place to go), exits 0, or puts a value on stdout or stderr, which the caller shows. Naming
    --secrets-file in the message keeps an unrelated argument error from passing for the refusal."""
    requests: list[tuple[str, dict]] = []
    with pytest.raises(SystemExit) as stopped:
        keys_only(monkeypatch, capsys, seen=requests)
    shown = capsys.readouterr()
    assert stopped.value.code == 2 and "--secrets-file" in shown.err
    assert requests == [] and "mk_" not in shown.out + shown.err


@pytest.fixture
def umask_022() -> Iterator[None]:
    """The common umask, under which a file created with mode 666 is 644; restored because it is process-wide."""
    previous = os.umask(0o022)
    yield
    os.umask(previous)


def test_write_private_has_mode_600_before_its_first_byte_over_an_existing_644_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, umask_022: None
) -> None:
    """Fails when a file already at the path keeps its mode while the lines are written: opening it with O_TRUNC leaves
    a 644 file readable by every user until a later chmod, which a check of the final mode cannot see."""
    cm = load()
    path = tmp_path / "secrets.env"
    path.write_text("old\n")
    path.chmod(0o644)
    modes: list[str] = []
    real_fdopen = os.fdopen

    def spy(fd: int, *args: Any, **kwargs: Any) -> Any:
        modes.append(oct(stat.S_IMODE(os.fstat(fd).st_mode)))
        return real_fdopen(fd, *args, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(os, "fdopen", spy)
        cm._write_private(str(path), ["A=1"])
    assert modes == ["0o600"]
    assert path.read_text() == "A=1\n"


def test_write_private_replaces_a_symlink_instead_of_writing_through_it(tmp_path: Path, umask_022: None) -> None:
    """Fails when the lines land in the symlink's target, whose content and mode must stay as they were, or when the
    path is still a symlink afterwards. The path's own mode is read with lstat: stat follows the link and reports the
    target's, which a chmod through the link has already changed."""
    cm = load()
    target = tmp_path / "target.env"
    target.write_text("original\n")
    target.chmod(0o644)
    path = tmp_path / "secrets.env"
    path.symlink_to(target)
    cm._write_private(str(path), ["A=1"])
    assert not path.is_symlink() and stat.S_IMODE(os.lstat(path).st_mode) == 0o600
    assert path.read_text() == "A=1\n"
    assert target.read_text() == "original\n" and stat.S_IMODE(target.stat().st_mode) == 0o644


GATEWAY = ["--gateway-key", "acme-agent", "--rate-limit", "60", "--expires-days", "7", "--alias", "default"]


def gateway(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
    *,
    prices: tuple[str, str] | None = ("0.15", "0.60"),
    exists: bool = False,
    unknown: bool = False,
    seen: list[tuple[str, str, dict]] | None = None,
) -> tuple[list[tuple[str, str, dict]], str, str]:
    """Runs `--keys-only` for a named gateway key against a faked models-service. `prices` are the alias's per-million
    prices (None: the alias does not exist); `exists` makes issue answer 409; `unknown` makes a rotation answer 404."""
    monkeypatch.syspath_prepend(str(SCRIPT.parent))
    cm = load()
    calls: list[tuple[str, str, dict]] = seen if seen is not None else []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else {}
        calls.append((request.method, request.url.path, body))
        if request.url.path == "/v1/models/aliases":
            row = {
                "name": "default",
                "inputPerMillion": (prices or ("0", "0"))[0],
                "outputPerMillion": (prices or ("0", "0"))[1],
            }
            return httpx.Response(200, json={"data": {"data": [] if prices is None else [row]}})
        if request.url.path == "/v1/models/keys":
            if exists:
                return httpx.Response(409, json={"success": False, "error": {"code": "key_exists"}})
            return httpx.Response(201, json={"data": {"id": body["id"], "secret": "mk_issued_for_the_client"}})
        if request.url.path.endswith("/rotate"):
            if unknown:
                return httpx.Response(404, json={"success": False, "error": {"code": "key_not_found"}})
            return httpx.Response(200, json={"data": {"id": "x", "secret": "mk_dropped_replacement"}})
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(cm.httpx, "Client", lambda **kw: REAL_CLIENT(transport=transport, **kw))
    monkeypatch.setattr(cm.httpx, "post", lambda *a, **kw: pytest.fail("a gateway key signed in as a person"))
    monkeypatch.setattr(cm, "service_signer", lambda settings: None)
    monkeypatch.setattr(cm, "mint_service_token", lambda *a, **kw: "svc")
    monkeypatch.setattr(sys, "argv", ["connect_model.py", "--keys-only", "--models-url", "http://m", *argv])
    cm.main()
    shown = capsys.readouterr()
    return calls, shown.out, shown.err


def test_a_gateway_key_is_issued_with_its_cap_rate_and_expiry_into_a_private_file(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """Fails when an outside client's key is made without an expiry (it would live until someone remembers it), with
    the default 600 a minute, as a purpose key the internal services share, or when its value reaches a terminal."""
    secrets = tmp_path / "secrets.env"
    calls, out, err = gateway(monkeypatch, capsys, [*GATEWAY, "--budget", "5", "--secrets-file", str(secrets)])
    (issued,) = [body for method, path, body in calls if (method, path) == ("POST", "/v1/models/keys")]
    assert (issued["id"], issued["kind"], issued["budget"], issued["rateLimitPerMinute"]) == (
        "outside:acme-agent",
        "agent",
        "5",
        60,
    )
    expires = datetime.fromisoformat(issued["expiresAt"])
    assert timedelta(days=6, hours=23) < expires - datetime.now(UTC) <= timedelta(days=7), issued["expiresAt"]
    assert secrets.read_text() == "OPS_MODEL_KEY=mk_issued_for_the_client\n"
    assert stat.S_IMODE(secrets.stat().st_mode) == 0o600
    assert "mk_" not in out + err and "outside:acme-agent: issued" in err, err


@pytest.mark.parametrize("prices", [("0", "0"), None], ids=["zero price", "no such alias"])
def test_a_gateway_key_for_an_alias_with_no_price_is_refused_before_any_key_is_made(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    prices: tuple[str, str] | None,
) -> None:
    """Fails when a key is issued for an alias models-service cannot price: a call on it is charged nothing, so the
    key's cap never fills (the no_price refusal covers the other spend limits, not a key's own budget)."""
    seen: list[tuple[str, str, dict]] = []
    secrets = tmp_path / "secrets.env"
    argv = [*GATEWAY, "--budget", "5", "--secrets-file", str(secrets)]
    with pytest.raises(SystemExit) as stopped:
        gateway(monkeypatch, capsys, argv, prices=prices, seen=seen)
    assert "price" in str(stopped.value) and "default" in str(stopped.value), stopped.value
    assert [(m, p) for m, p, _ in seen if m == "POST"] == [] and not secrets.exists()


def test_a_gateway_key_that_exists_is_not_rotated_by_a_second_make(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """Fails when a second run under the same name rotates the key: the client holding it would be cut off without
    anyone having asked for a revoke."""
    seen: list[tuple[str, str, dict]] = []
    argv = [*GATEWAY, "--budget", "5", "--secrets-file", str(tmp_path / "s.env")]
    with pytest.raises(SystemExit) as stopped:
        gateway(monkeypatch, capsys, argv, exists=True, seen=seen)
    assert "exists" in str(stopped.value) and not any(p.endswith("/rotate") for _, p, _ in seen), seen


def test_revoking_a_gateway_key_ends_its_secret_at_once_and_keeps_no_replacement(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Fails when the old secret keeps working for the overlap window, the replacement's value is printed or written
    anywhere, or an unknown name reads as revoked. models-service has no revoke route; a rotation with no overlap is
    the nearest thing, and its new secret is dropped unseen."""
    calls, out, err = gateway(monkeypatch, capsys, ["--revoke-gateway-key", "acme-agent"])
    assert calls == [("POST", "/v1/models/keys/outside:acme-agent/rotate", {"overlapSeconds": 0})]
    assert "mk_" not in out + err and "outside:acme-agent: revoked" in err, err
    with pytest.raises(SystemExit) as stopped:
        gateway(monkeypatch, capsys, ["--revoke-gateway-key", "nobody"], unknown=True)
    assert "404" in str(stopped.value), stopped.value
