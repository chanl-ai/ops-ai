"""The `opsai` command, by failure mode: an area it does not know runs anything, `opsai plugin` without the plugin kit
fails with a traceback in place of what to install, and `opsai plugin` loses the verb or the folder on the way to the
kit; a run that ended failed exits 0, or loses the run or the reason."""

from __future__ import annotations

import json
import sys
import types
from typing import Any

import httpx
import pytest
from ops_ai import OpsAI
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
    assert "install ops-ai[plugin]" in capsys.readouterr().err


def test_ops_plugin_hands_the_verb_and_folder_to_the_kit(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[Any] = []
    kit = types.ModuleType("ops_plugin_sdk.cli")
    kit.main = lambda argv: seen.append(argv) or 1  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "ops_plugin_sdk", types.ModuleType("ops_plugin_sdk"))
    monkeypatch.setitem(sys.modules, "ops_plugin_sdk.cli", kit)
    assert main(["plugin", "test", "plugins/desk"]) == 1
    assert seen == [["plugin", "test", "plugins/desk"]]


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
