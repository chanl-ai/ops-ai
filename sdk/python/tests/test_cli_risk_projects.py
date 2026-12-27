"""`opsai risk projects send` and `set`, by failure mode: a retry of a send that lost its answer goes out under another
review id and opens a second review; a send whose answer was lost leaves the person no id to retry with; a refused
send or edit exits 0 or hides the service's reason; a rename not sent from the revision it read; an owner change
that the service refuses (no team.manage) looks like a save. The service is faked at the HTTP edge; the parser, the
client and the exit status are real."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from ops_ai import OpsAI
from ops_ai.cli import main

PROJECT = "/api/platform/v1/risk/projects/rp_card"


def _client(seen: list[httpx.Request], answer: Any) -> OpsAI:
    def handler(r: httpx.Request) -> httpx.Response:
        seen.append(r)
        return answer(r)

    return OpsAI(
        api_key="ok_t",
        base_url="https://ops.test",
        team="team_a",
        http=httpx.Client(transport=httpx.MockTransport(handler)),
    )


def _ok(data: Any) -> httpx.Response:
    return httpx.Response(200, json={"success": True, "data": data})


def _refusal(status: int, code: str, message: str) -> httpx.Response:
    return httpx.Response(
        status, json={"success": False, "error": {"code": code, "message": message, "status": status}}
    )


def _use(monkeypatch: pytest.MonkeyPatch, ops: OpsAI) -> None:
    monkeypatch.setattr("ops_ai._cli.risk.client", lambda _ns: ops)


def test_send_again_with_the_same_id_goes_out_as_the_same_review_and_a_send_without_one_makes_its_own(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[httpx.Request] = []
    _use(monkeypatch, _client(seen, lambda _r: _ok({"id": "rp_card", "status": "in_review"})))
    assert main(["risk", "projects", "send", "rp_card", "--id", "rr_abcdef123456"]) == 0
    assert main(["risk", "projects", "send", "rp_card", "--id", "rr_abcdef123456"]) == 0
    assert [(r.method, r.url.path) for r in seen] == [("POST", f"{PROJECT}/sign-off")] * 2
    assert [json.loads(r.content)["id"] for r in seen] == ["rr_abcdef123456"] * 2
    capsys.readouterr()
    assert main(["risk", "projects", "send", "rp_card"]) == 0
    assert json.loads(seen[-1].content)["id"].startswith("rr_")


def test_a_send_whose_answer_is_lost_prints_the_review_id_to_retry_with(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[httpx.Request] = []

    def lost(r: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("no answer", request=r)

    _use(monkeypatch, _client(seen, lost))
    try:
        code = main(["risk", "projects", "send", "rp_card"])
    except SystemExit as stop:
        code = stop.code
    sent = json.loads(seen[0].content)["id"]
    assert code != 0
    # Without the id on screen, the only retry is a send under a new id, which opens a second review.
    assert sent in capsys.readouterr().err


def test_a_refused_send_exits_non_zero_and_prints_the_services_reason(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[httpx.Request] = []
    reason = "A sign-off is already waiting for this project."
    _use(monkeypatch, _client(seen, lambda _r: _refusal(409, "sign_off_waiting", reason)))
    assert main(["risk", "projects", "send", "rp_card"]) != 0
    assert reason in capsys.readouterr().err


def test_set_renames_from_the_revision_it_read_and_an_owner_change_the_service_refuses_is_not_a_save(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[httpx.Request] = []
    reason = "Naming a new owner needs team.manage."

    def answer(r: httpx.Request) -> httpx.Response:
        if "ownerUserId" in json.loads(r.content):
            return _refusal(403, "forbidden", reason)
        return _ok({"id": "rp_card", "name": "Card limits v2", "revision": 4})

    _use(monkeypatch, _client(seen, answer))
    assert main(["risk", "projects", "set", "rp_card", "--revision", "3", "--name", "Card limits v2"]) == 0
    assert (seen[-1].method, seen[-1].url.path) == ("PATCH", PROJECT)
    assert json.loads(seen[-1].content) == {"revision": 3, "name": "Card limits v2"}
    assert "Card limits v2" in capsys.readouterr().out
    assert main(["risk", "projects", "set", "rp_card", "--revision", "4", "--owner", "usr_other"]) != 0
    assert reason in capsys.readouterr().err
