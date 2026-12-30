"""The `opsai` command, by failure mode: an area it does not know runs anything, `opsai plugin` without the plugin kit
fails with a traceback in place of what to install, and `opsai plugin` loses the verb or the folder on the way to the
kit; a run that ended failed exits 0, or loses the run or the reason; a command sent to an address where nothing answers
prints the system's error number in place of the address it tried; a call that got no whole answer hides the real cause,
advises to repeat a write that may have run, or prints a password or a key; a command that started a run or changed
something and then ended badly, by a broken connection, a refusal, Ctrl-C or a later write, advises to repeat it or
keeps what it did to itself, or tells of a change another command made."""

from __future__ import annotations

import json
import socket
import sys
import types
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from ops_ai import OpsAI
from ops_ai._cli import done
from ops_ai._cli.common import payload
from ops_ai.cli import main, main_ops
from ops_ai.errors import RunFailed


def _answering(handler: Any) -> type[OpsAI]:
    """`OpsAI` as the CLI builds it (constructor, `from_login`, `anonymous`), every call answered by `handler`."""

    class Answering(OpsAI):
        def _setup(self, config: Any, http: Any) -> None:
            super()._setup(config, http or httpx.Client(transport=httpx.MockTransport(handler)))

    return Answering


def test_an_unknown_area_is_a_usage_error(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stop:
        main(["nothing"])
    assert stop.value.code == 2
    assert "invalid choice" in capsys.readouterr().err


def test_version_line_is_what_scripts_probe_for(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stop:
        main(["--version"])
    assert stop.value.code == 0
    assert capsys.readouterr().out.startswith("ops-ai ")


def test_the_ops_alias_says_the_name_is_opsai_and_still_runs(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main_ops(["--version"])
    seen = capsys.readouterr()
    assert "now called opsai" in seen.err and seen.out.startswith("ops-ai ")


def test_ops_plugin_without_the_kit_says_what_to_install(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # None in sys.modules makes the import fail as it does where the kit is not installed.
    monkeypatch.setitem(sys.modules, "ops_plugin_sdk.cli", None)
    assert main(["plugin", "validate", "somewhere"]) == 2
    said = capsys.readouterr().err
    # How to install it is the guide's to say, so no command is given here.
    assert "ops-ai[plugin]" not in said
    assert "https://opsai.chanl.ai/docs/guide/install-cli" in said


def test_ops_plugin_hands_the_verb_and_folder_to_the_kit(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[Any] = []
    kit = types.ModuleType("ops_plugin_sdk.cli")
    kit.main = lambda argv: seen.append(argv) or 1  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "ops_plugin_sdk", types.ModuleType("ops_plugin_sdk"))
    monkeypatch.setitem(sys.modules, "ops_plugin_sdk.cli", kit)
    assert main(["plugin", "test", "plugins/desk"]) == 1
    assert seen == [["plugin", "test", "plugins/desk"]]


@pytest.fixture
def signed_in_by_key(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name in ("OPS_TOKEN", "OPS_BASE_URL", "OPS_PROFILE", "OPS_TEAM"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OPS_CONFIG", str(tmp_path / "config.json"))
    monkeypatch.setenv("OPS_API_KEY", "k")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")


@pytest.mark.usefixtures("signed_in_by_key")
def test_an_address_with_no_http_in_front_is_not_called_unreachable(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["agents", "list", "--base-url", "ops.example.com"]) == 2
    said = capsys.readouterr().err
    assert said == "Request URL is missing an 'http://' or 'https://' protocol.\n"


@pytest.mark.usefixtures("signed_in_by_key")
def test_an_address_nothing_answers_on_is_named_in_plain_words(capsys: pytest.CaptureFixture[str]) -> None:
    # A port held but never listened on refuses every connection, and no other program can take it meanwhile.
    with socket.socket() as held:
        held.bind(("127.0.0.1", 0))
        address = f"http://127.0.0.1:{held.getsockname()[1]}"
        code = main(["agents", "list", "--base-url", address])
    seen = capsys.readouterr()
    assert seen.err.startswith(f"Could not reach {address}: "), seen.err
    assert len(seen.err.splitlines()) == 1 and seen.out == "", "more than the one line was printed"
    assert "Errno" not in seen.err, seen.err
    assert code == 2


READ, WRITE = ["agents", "list"], ["workflows", "pause", "wf_1"]


@pytest.fixture
def answering(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Makes every call fail as httpx does on a real connection, with the request it was sent as."""

    def fail(error: type[httpx.TransportError], cause: str) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise error(cause, request=request)

        real = httpx.Client.__init__
        monkeypatch.setattr(
            httpx.Client, "__init__", lambda self, **kw: real(self, **{**kw, "transport": httpx.MockTransport(handler)})
        )
        monkeypatch.setattr("ops_ai._transport._backoff", lambda _attempt: 0.0)

    return fail


def _said(capsys: pytest.CaptureFixture[str], command: list[str], address: str = "http://ops.example.com") -> str:
    assert main([*command, "--base-url", address]) == 2
    said = capsys.readouterr().err
    assert len(said.splitlines()) == 1, said
    return said


@pytest.mark.usefixtures("signed_in_by_key")
@pytest.mark.parametrize(
    ("error", "cause"),
    [
        (httpx.ProxyError, "407 Proxy Authentication Required"),
        (httpx.UnsupportedProtocol, "Request URL has an unsupported protocol 'htps://'."),
        (httpx.ConnectError, "[SSL: WRONG_VERSION_NUMBER] wrong version number"),
        (httpx.RemoteProtocolError, "illegal status line: bytearray(b'SSH-2.0')"),
    ],
)
def test_a_call_that_failed_says_the_real_cause(
    capsys: pytest.CaptureFixture[str], answering: Any, error: type[httpx.TransportError], cause: str
) -> None:
    answering(error, cause)
    assert cause in _said(capsys, READ)


@pytest.mark.usefixtures("signed_in_by_key")
def test_a_mistyped_https_is_named_and_not_called_an_unfinished_answer(capsys: pytest.CaptureFixture[str]) -> None:
    said = _said(capsys, READ, "htps://ops.example.com")
    assert "unsupported protocol 'htps://'" in said and "Try again" not in said, said


@pytest.mark.usefixtures("signed_in_by_key")
@pytest.mark.parametrize("error", [httpx.ReadTimeout, httpx.WriteTimeout, httpx.ReadError, httpx.RemoteProtocolError])
def test_only_a_read_that_got_no_whole_answer_is_told_to_try_again(
    capsys: pytest.CaptureFixture[str], answering: Any, error: type[httpx.TransportError]
) -> None:
    answering(error, "the line broke")
    assert "Try again" in _said(capsys, READ)
    said = _said(capsys, WRITE)
    assert "Try again" not in said, said
    assert "may have gone through" in said and "Check" in said, said


@pytest.fixture
def breaks_after_a_write(monkeypatch: pytest.MonkeyPatch) -> list[httpx.Request]:
    """A service that answers every write, then answers no question. The requests it got."""
    seen: list[httpx.Request] = []
    made = {"runId": "run_7", "id": "th_7", "threadId": "th_7", "definition": {}, "level": "ok", "checks": []}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.method != "GET":
            return httpx.Response(200, json={"success": True, "data": made})
        if any(r.method != "GET" for r in seen):
            raise httpx.ReadTimeout("the line was cut", request=request)
        return httpx.Response(200, json={"success": True, "data": made})

    monkeypatch.setattr("ops_ai._cli.common.OpsAI", _answering(handler))
    monkeypatch.setattr("ops_ai._transport._backoff", lambda _attempt: 0.0)
    return seen


@pytest.mark.usefixtures("signed_in_by_key")
@pytest.mark.parametrize(
    "command",
    [
        ["runs", "start", "wf_1", "--live", "--wait"],
        ["workflows", "run", "wf_1", "--live", "--wait"],
        ["workflows", "run", "wf_1", "--live", "--wait", "--event", "{}"],
    ],
)
def test_a_run_whose_end_could_not_be_read_is_named_and_never_started_again(
    capsys: pytest.CaptureFixture[str], breaks_after_a_write: list[httpx.Request], command: list[str]
) -> None:
    assert main([*command, "--json", "--base-url", "http://ops.example.com"]) == 2
    seen = capsys.readouterr()
    assert "Run run_7 was started" in seen.err and "opsai runs show run_7" in seen.err, seen.err
    assert "Try again" not in seen.err and "the line was cut" in seen.err, seen.err
    assert seen.out == "", "what a script reads holds something other than the run"
    assert [r.method for r in breaks_after_a_write].count("POST") == 1


@pytest.mark.usefixtures("signed_in_by_key")
def test_a_run_whose_end_the_service_refused_to_tell_is_named_too(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(200, json={"success": True, "data": {"runId": "run_7"}})
        return httpx.Response(403, json={"success": False, "error": {"code": "forbidden", "message": "Not yours."}})

    monkeypatch.setattr("ops_ai._cli.common.OpsAI", _answering(handler))
    assert main(["runs", "start", "wf_1", "--wait", "--base-url", "http://ops.example.com"]) != 0
    said = capsys.readouterr().err
    assert "Not yours." in said and "opsai runs show run_7" in said, said


@pytest.mark.usefixtures("signed_in_by_key", "breaks_after_a_write")
@pytest.mark.parametrize(
    ("command", "change"),
    [
        (["agents", "publish", "ag_1"], "POST /v1/agents/ag_1/eval-runs (th_7) went through. Check it"),
        (["workflows", "test", "FOLDER"], "opsai runs show run_7"),
        (["chat", "start"], "opsai chat show th_7"),
        (["chat", "say", "--thread", "th_7", "-m", "hello"], "opsai chat show th_7"),
    ],
)
def test_a_command_that_broke_after_a_change_went_through_does_not_say_to_repeat_it(
    capsys: pytest.CaptureFixture[str], command: list[str], change: str, tmp_path: Path
) -> None:
    (tmp_path / "fixtures").mkdir()
    (tmp_path / "fixtures" / "one.json").write_text('{"input": {}}')
    (tmp_path / "resources").mkdir()
    (tmp_path / "resources" / "workflow.yaml").write_text("id: wf_1\nname: One\nnodes: []\n")
    words = [str(tmp_path) if word == "FOLDER" else word for word in command]
    assert main([*words, "--base-url", "http://ops.example.com"]) == 2
    said = capsys.readouterr().err
    assert "Try again" not in said, said
    assert change in said, said


@pytest.fixture
def answers(monkeypatch: pytest.MonkeyPatch) -> Any:
    """A service that takes `writes` changes, each run or conversation with an id of its own, then ends the command by
    `end`: an error to raise, or an answer. The person an `--as` names is signed in without a call."""

    def serve(writes: int, end: BaseException | httpx.Response) -> None:
        made: list[int] = []

        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "GET" and len(made) < writes:
                return httpx.Response(200, json={"success": True, "data": {"id": f"th_{len(made)}", "messages": []}})
            if len(made) == writes:
                if isinstance(end, httpx.TransportError):
                    end.request = request
                if isinstance(end, BaseException):
                    raise end
                return end
            made.append(1)
            n = len(made)
            data = {"runId": f"run_{n}", "id": f"th_{n}"}
            return httpx.Response(200, json={"success": True, "data": data})

        monkeypatch.setattr("ops_ai._cli.common.OpsAI", _answering(handler))
        monkeypatch.setattr("ops_ai._transport._backoff", lambda _attempt: 0.0)
        session = {"token": "t", "principal": {"teamId": "team_1"}}
        monkeypatch.setattr("ops_ai._cli.common.dev_sign_in", lambda _ns: ("http://ops.example.com", {}, session, "t"))

    return serve


def _broke(capsys: pytest.CaptureFixture[str], command: list[str], code: int = 2) -> str:
    """What a command that ended badly says on standard error; standard output, which a script reads, holds nothing."""
    assert main([*command, "--json", "--base-url", "http://ops.example.com"]) == code
    seen = capsys.readouterr()
    assert seen.out == "", seen.out
    return seen.err


REFUSED = httpx.Response(503, json={"success": False, "error": {"code": "unavailable", "message": "Not now."}})


@pytest.mark.usefixtures("signed_in_by_key")
def test_a_batch_that_breaks_at_a_row_says_which_runs_were_started(
    capsys: pytest.CaptureFixture[str], answers: Any, tmp_path: Path
) -> None:
    (tmp_path / "rows.json").write_text(json.dumps([{"n": n} for n in range(20)]))
    batch = ["workflows", "batch", "wf_1", "--file", str(tmp_path / "rows.json"), "--live"]
    answers(2, httpx.ReadTimeout("the line was cut"))
    said = _broke(capsys, batch)
    assert "may have gone through" in said, "the row that broke is told as if nothing had been sent"
    assert "opsai runs show run_1" in said and "opsai runs show run_2" in said, said
    answers(12, httpx.ReadTimeout("the line was cut"))
    said = _broke(capsys, batch)
    assert "12 runs were started: run_1, run_2, run_3 and 9 more" in said and "opsai runs list" in said, said


@pytest.mark.usefixtures("signed_in_by_key")
def test_a_refusal_after_a_change_names_the_change(capsys: pytest.CaptureFixture[str], answers: Any) -> None:
    answers(1, REFUSED)
    said = _broke(capsys, ["chat", "say", "-m", "hello"], code=4)
    assert "Not now." in said and said.count("opsai chat show th_1") == 1, said


@pytest.mark.usefixtures("signed_in_by_key")
def test_a_command_stopped_by_hand_names_what_it_started(capsys: pytest.CaptureFixture[str], answers: Any) -> None:
    answers(1, KeyboardInterrupt())
    said = _broke(capsys, ["runs", "start", "wf_1", "--live", "--wait"], code=130)
    assert "opsai runs show run_1" in said and "Traceback" not in said, said


@pytest.mark.usefixtures("signed_in_by_key")
def test_a_command_stopped_while_a_change_waits_for_its_answer_says_it_may_have_gone_through(
    capsys: pytest.CaptureFixture[str], answers: Any, tmp_path: Path
) -> None:
    (tmp_path / "rows.json").write_text(json.dumps([{"n": n} for n in range(3)]))
    answers(1, KeyboardInterrupt())
    said = _broke(capsys, ["workflows", "batch", "wf_1", "--file", str(tmp_path / "rows.json"), "--live"], code=130)
    assert "may have gone through" in said and "Check it" in said, said
    assert "opsai runs show run_1" in said, said
    # Stopped inside a question, nothing is left open.
    answers(1, KeyboardInterrupt())
    assert "may have" not in _broke(capsys, ["runs", "start", "wf_1", "--live", "--wait"], code=130)


@pytest.mark.usefixtures("signed_in_by_key")
def test_a_command_stopped_while_the_answer_to_a_change_is_read_says_it_may_have_gone_through(
    capsys: pytest.CaptureFixture[str], answers: Any
) -> None:
    def stopped() -> Iterator[bytes]:
        yield b'{"success": true, "data": '
        raise KeyboardInterrupt

    answers(0, httpx.Response(200, headers={"content-type": "application/json"}, content=stopped()))
    said = _broke(capsys, ["runs", "start", "wf_1", "--live"], code=130)
    assert said.startswith("Stopped. The change may have gone through. Check it"), said


@pytest.mark.usefixtures("signed_in_by_key")
def test_a_reply_that_ended_in_an_error_names_the_new_conversation_in_a_quiet_command(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    frame = json.dumps({"seq": 1, "data": {"type": "error", "code": "model_failed"}})

    def handler(request: httpx.Request) -> httpx.Response:
        if "/threads" not in request.url.path:
            return httpx.Response(200, json={"success": True, "data": []})
        if request.method == "GET" or request.url.path.endswith("/threads"):
            return httpx.Response(200, json={"success": True, "data": {"id": "th_1"}})
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=f"data: {frame}\n\n")

    monkeypatch.setattr("ops_ai._cli.common.OpsAI", _answering(handler))
    assert main(["chat", "say", "-m", "hello", "--quiet", "--base-url", "http://ops.example.com"]) == 1
    seen = capsys.readouterr()
    assert seen.out == "" and seen.err.count("opsai chat show th_1") == 1, seen


@pytest.mark.usefixtures("signed_in_by_key")
def test_a_command_stopped_while_a_reply_streams_does_not_doubt_the_message(
    capsys: pytest.CaptureFixture[str], answers: Any
) -> None:
    def stopped() -> Iterator[bytes]:
        yield b": open\n\n"
        raise KeyboardInterrupt

    answers(0, httpx.Response(200, headers={"content-type": "text/event-stream"}, content=stopped()))
    said = _broke(capsys, ["chat", "say", "--thread", "th_1", "-m", "hello"], code=130)
    assert "may have" not in said and "opsai chat show th_1" in said, said


@pytest.mark.parametrize(
    ("method", "path", "told"),
    [
        ("POST", "/api/files/v1/watches/w_1/check", True),
        ("DELETE", "/api/kb/v1/sources/search", True),
        ("POST", "/api/platform/v1/access/check", False),
        ("POST", "/api/platform/v1/auth/step-up", False),
        ("POST", "/api/platform/v1/auth/step-up/sso/complete", False),
    ],
)
def test_only_a_call_that_changed_something_is_told(
    capsys: pytest.CaptureFixture[str], method: str, path: str, told: bool
) -> None:
    done.clear()
    ops = done.watch(
        _answering(lambda _r: httpx.Response(200, json={"data": {}}))(api_key="k", base_url="http://ops.example.com")
    )
    ops._t.http.request(method, f"http://ops.example.com{path}")
    done.tell()
    assert ("went through" in capsys.readouterr().err) is told


@pytest.mark.usefixtures("signed_in_by_key")
def test_a_second_sign_in_in_one_command_forgets_nothing_the_first_did(
    capsys: pytest.CaptureFixture[str], answers: Any, tmp_path: Path
) -> None:
    (tmp_path / "one.yaml").write_text("as: [ann, bob]\nturns: []\n")
    answers(2, REFUSED)
    said = _broke(capsys, ["chat", "evals", str(tmp_path)], code=4)
    assert "opsai chat show th_1" in said and "opsai chat show th_2" in said, said


@pytest.mark.usefixtures("signed_in_by_key")
def test_a_command_says_nothing_of_what_the_one_before_it_did(capsys: pytest.CaptureFixture[str], answers: Any) -> None:
    answers(1, REFUSED)
    assert main([*WRITE, "--base-url", "http://ops.example.com"]) == 0
    assert capsys.readouterr().err == "", "a command that went well has nothing to explain"
    answers(0, REFUSED)
    assert _broke(capsys, READ, code=4).splitlines() == ["unavailable: Not now."]


@pytest.mark.usefixtures("signed_in_by_key")
@pytest.mark.parametrize(
    "command",
    [
        ["workflows", "plan", "FILE"],
        ["workflows", "validate", "FILE"],
        ["kb", "search", "kb_1", "refunds"],
        ["kb", "scopes", "--plugin", "p", "--source", "s"],
        ["login", "--email", "ann@example.com", "--password-stdin"],
    ],
)
def test_a_post_that_only_asks_and_gets_no_answer_is_no_reason_to_warn(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    answering: Any,
    command: list[str],
    tmp_path: Path,
) -> None:
    (tmp_path / "workflow.yaml").write_text("id: wf_1\nname: One\nnodes: []\n")
    monkeypatch.setattr("sys.stdin", types.SimpleNamespace(readline=lambda: "pw-123\n"))
    answering(httpx.ReadTimeout, "the line broke")
    said = _said(capsys, [str(tmp_path / "workflow.yaml") if word == "FILE" else word for word in command])
    assert "may have" not in said and "Try again" in said, said


@pytest.mark.usefixtures("signed_in_by_key")
@pytest.mark.parametrize(
    "error",
    [httpx.ConnectError, httpx.ReadTimeout, httpx.ProxyError, httpx.LocalProtocolError, httpx.UnsupportedProtocol],
)
def test_what_a_failed_call_prints_holds_no_password_and_no_key(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    answering: Any,
    error: type[httpx.TransportError],
) -> None:
    monkeypatch.setenv("OPS_API_KEY", "key-in-header")
    answering(error, "bad: http://bob:hunt%40r2@ops.example.com, hunt@r2, b'key-in-header'")
    said = _said(capsys, READ, "http://bob:hunt%40r2@ops.example.com")
    assert "ops.example.com" in said, said
    assert [secret for secret in ("hunt%40r2", "hunt@r2", "key-in-header") if secret in said] == [], said


@pytest.mark.usefixtures("signed_in_by_key")
def test_an_address_that_cannot_be_read_does_not_print_a_part_of_its_password(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # The slash ends the host, so what is before it reads as the port.
    said = _said(capsys, READ, "http://bob:hunt/er2@ops.example.com")
    assert "Invalid port" in said and "hunt" not in said, said


@pytest.mark.usefixtures("signed_in_by_key")
def test_a_proxy_nothing_runs_at_is_not_blamed_on_the_address(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    with socket.socket() as held:
        held.bind(("127.0.0.1", 0))
        for name in ("http_proxy", "HTTP_PROXY"):
            monkeypatch.setenv(name, f"http://bob:hunter2@127.0.0.1:{held.getsockname()[1]}")
        said = _said(capsys, READ)
    assert "through the proxy" in said and "hunter2" not in said, said


def _resources_client(seen: list[httpx.Request]) -> Any:
    rows = [
        {"id": "case-helper", "source": "plugin:test.templates", "kind": "agent", "copy": None},
        {"id": "levy", "source": "plugin:test.templates", "kind": "document_type", "copy": None},
    ]

    def handler(r: httpx.Request) -> httpx.Response:
        seen.append(r)
        if r.method == "GET":
            return httpx.Response(200, json={"success": True, "data": rows})
        return httpx.Response(201, json={"success": True, "data": {"copy": {"recordId": "ag_9"}}})

    return OpsAI(
        api_key="ok_t",
        base_url="https://ops.test",
        team="team_a",
        http=httpx.Client(transport=httpx.MockTransport(handler)),
    )


def test_ops_resources_add_copies_the_resource_the_id_names(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[httpx.Request] = []
    monkeypatch.setattr("ops_ai._cli.resources.client", lambda _ns: _resources_client(seen))
    assert main(["resources", "add", "plugin:test.templates", "levy", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == {"copy": {"recordId": "ag_9"}}
    # A document type is copied by documents-service, under the resource's source and id.
    assert seen[-1].method == "POST" and "/api/documents/" in str(seen[-1].url)
    assert "plugin%3Atest.templates%3Alevy" in str(seen[-1].url) or "plugin:test.templates:levy" in str(seen[-1].url)
    assert main(["resources", "add", "plugin:test.templates", "nothing"]) == 1
    assert "opsai resources list plugin:test.templates" in capsys.readouterr().err


def test_ops_as_signs_in_on_a_local_stack_only(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["resources", "list", "plugin:x", "--as", "a@b.example", "--base-url", "https://ops.bank.example"]) == 1
    assert "local stack only" in capsys.readouterr().err


def test_ops_login_keeps_the_session_in_the_profile_and_prints_no_token(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[httpx.Request] = []

    def handler(r: httpx.Request) -> httpx.Response:
        seen.append(r)
        principal = {"email": "ana@bank.example", "teamId": "team_ops", "teamIds": ["team_ops"]}
        return httpx.Response(
            200, json={"success": True, "data": {"token": "t1", "refreshToken": "r1", "principal": principal}}
        )

    monkeypatch.setattr("ops_ai._cli.common.OpsAI", _answering(handler))
    config = tmp_path / "ops" / "config.json"
    monkeypatch.setenv("OPS_CONFIG", str(config))
    monkeypatch.setattr("sys.stdin", types.SimpleNamespace(readline=lambda: "pw-123\n"))
    code = main(["login", "--base-url", "https://ops.bank.example", "--email", "ana@bank.example", "--password-stdin"])
    assert code == 0
    out = capsys.readouterr().out
    assert "ana@bank.example" in out and "t1" not in out and "r1" not in out
    assert json.loads(seen[0].content) == {"email": "ana@bank.example", "password": "pw-123"}
    saved = json.loads(config.read_text())
    profile = saved["profiles"]["default"]
    assert saved["current"] == "default" and (profile["accessToken"], profile["refreshToken"]) == ("t1", "r1")
    assert (profile["baseUrl"], profile["team"]) == ("https://ops.bank.example", "team_ops")
    assert oct(config.stat().st_mode & 0o777) == "0o600"


def test_json_input_holding_a_slash_or_long_text_is_read_as_data_not_a_file_name() -> None:
    body = {"records": [{"fields": {"Description": "Cash is 18% of the portfolio / target 5%. " + "x" * 400}}]}
    assert payload(json.dumps(body, indent=2)) == body


def test_tasks_approve_asks_for_the_password_each_time_and_ignores_ops_password(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[httpx.Request] = []

    def handler(r: httpx.Request) -> httpx.Response:
        seen.append(r)
        if r.method == "GET":
            # Another approval waits on the task once the password is asked for.
            name = "step2" if any(x.url.path.endswith("/step-up") for x in seen) else "step1"
            return httpx.Response(200, json={"success": True, "data": {"id": "thr_1", "approvalId": name}})
        if r.url.path.endswith("/step-up"):
            return httpx.Response(200, json={"success": True, "data": {"token": "su_1"}})
        if "stepUpToken" in json.loads(r.content or b"{}"):
            return httpx.Response(200, json={"success": True, "data": {"decided": "approve"}})
        return httpx.Response(400, json={"success": False, "error": {"code": "step_up_required", "message": "confirm"}})

    monkeypatch.setattr("ops_ai._cli.common.OpsAI", _answering(handler))
    monkeypatch.setenv("OPS_PASSWORD", "standing-secret")
    monkeypatch.setenv("OPS_API_KEY", "ok_test")
    monkeypatch.setenv("OPS_BASE_URL", "https://ops.test")
    monkeypatch.setattr("getpass.getpass", lambda prompt="": "typed-pw")
    assert main(["tasks", "approve", "thr_1"]) == 0
    step_up = next(r for r in seen if r.url.path.endswith("/step-up"))
    assert json.loads(step_up.content) == {"password": "typed-pw"}
    assert "approve" in capsys.readouterr().out
    # Both calls name the approval read first, from one read.
    decided = [json.loads(r.content) for r in seen if r.url.path.endswith("/decision")]
    assert decided and {b.get("approvalId") for b in decided} == {"step1"}, decided
    assert len([r for r in seen if r.method == "GET"]) == 1


@pytest.mark.parametrize("status", [403, 401, 404, 500])
def test_tasks_approve_goes_on_without_a_name_only_when_the_task_may_not_be_read(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], status: int
) -> None:
    decided: list[dict[str, Any]] = []

    def handler(r: httpx.Request) -> httpx.Response:
        if r.method == "GET":
            refused = {"code": "refused", "message": f"The read answered {status}."}
            return httpx.Response(status, json={"success": False, "error": refused})
        decided.append(json.loads(r.content))
        return httpx.Response(200, json={"success": True, "data": {"decided": "approve"}})

    monkeypatch.setattr("ops_ai._cli.common.OpsAI", _answering(handler))
    monkeypatch.setattr("time.sleep", lambda _: None)
    monkeypatch.setenv("OPS_API_KEY", "ok_test")
    monkeypatch.setenv("OPS_BASE_URL", "https://ops.test")
    code = main(["tasks", "approve", "thr_1"])
    said = capsys.readouterr()
    if status == 403:
        assert code == 0 and decided and "approvalId" not in decided[0], (code, said.err, decided)
    else:
        assert code != 0 and not decided and f"answered {status}" in said.err, (code, said.err, decided)


def _runs_client(failure: dict[str, Any] | None, start_status: int = 201) -> Any:
    def handler(r: httpx.Request) -> httpx.Response:
        if r.method == "POST":
            if start_status >= 400:
                refused = {"code": "forbidden", "message": "You may not start this workflow."}
                return httpx.Response(start_status, json={"success": False, "error": refused})
            return httpx.Response(start_status, json={"success": True, "data": {"runId": "wfrun_1"}})
        run = {"id": "wfrun_1", "status": "failed", "error": "Find customer failed.", "failure": failure}
        return httpx.Response(200, json={"success": True, "data": run})

    http = httpx.Client(transport=httpx.MockTransport(handler))
    return OpsAI(api_key="ok_t", base_url="https://ops.test", team="team_a", http=http)


def test_ops_runs_exit_with_one_status_per_error_kind(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # A run that failed upstream exits 4 with one line naming kind, code, step, attempt and retryable; a refused
    # start exits 3, not the 1 every API error used to share, and keeps its HTTP class in the SDK.
    upstream = {"kind": "upstream", "code": "tool_failed", "message": "Find customer failed after 3 attempts.",
                "userMessage": "An app this step uses returned an error.", "retryable": True,
                "nodeName": "Find customer", "attempt": 3, "of": 3, "traceId": "4f2c"}  # fmt: skip
    monkeypatch.setattr("ops_ai._cli.runs.client", lambda _ns: _runs_client(upstream))
    assert main(["runs", "start", "wf_card", "--wait"]) == 4
    line = capsys.readouterr().err.strip()
    assert line.startswith('failed · upstream/tool_failed at "Find customer" · attempt 3 of 3 · retryable'), line
    # `opsai workflows run --wait` waits on the same run: it exits by the same kind, says the same line on stderr, and
    # still prints the run for a script to read, started from an input or from a test email.
    monkeypatch.setattr("ops_ai._cli.workflows.client", lambda _ns: _runs_client(upstream))
    run = {"id": "wfrun_1", "status": "failed", "error": "Find customer failed.", "failure": upstream}
    for asked in (["--wait", "--json"], ["--wait"], ["--event", "{}", "--wait", "--json"]):
        code, said = main(["workflows", "run", "wf_card", *asked]), capsys.readouterr()
        assert (code, said.err, json.loads(said.out)) == (4, RunFailed(run).line() + "\n", run), asked
    monkeypatch.setattr("ops_ai._cli.runs.client", lambda _ns: _runs_client(None, start_status=403))
    assert main(["runs", "start", "wf_card", "--wait"]) == 3
    assert capsys.readouterr().err.startswith("forbidden: ")
