"""send_reply sends through the mail provider settings pick, by failure mode: a call that reports sent while
no provider is configured, a reply that never reaches the provider, a mail server that is down for a moment read
as a final failure, an address the server refuses reported without the reason, a message some of its people were
refused reported as sent to all, and a server that goes silent after taking the message reported as not sent."""

from __future__ import annotations

import asyncio
import socket
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_agents.activities.catalog import load_catalog
from ops_email import MemorySender, UnconfiguredSender
from ops_email.outbound import SmtpSender
from ops_engine.journal import error_of, never_sent, sent_and_unanswered
from ops_tools.tools import LocalToolRunner, ToolCaller

from . import conftest
from .conftest import AGENTS_FIXTURES, service_headers
from .test_calls import serve_gateway

CALLER = ToolCaller(tenant_id="t_a", team_id="team_ops", sub="service:agents", kind="service")
REPLY = {"to": "ana@example.com", "subject": "Re: card dispute", "body": "We have opened a dispute."}


async def test_with_no_provider_send_reply_fails_with_the_reason_instead_of_reporting_sent() -> None:
    out = await LocalToolRunner(load_catalog(AGENTS_FIXTURES), UnconfiguredSender()).run(
        "send_reply", REPLY, key="k1", caller=CALLER
    )
    assert not out.ok
    assert out.output["status"] == "failed" and "No mail provider is configured" in out.output["error"]


async def test_send_reply_hands_the_message_to_the_provider_under_the_call_key() -> None:
    mail = MemorySender()
    out = await LocalToolRunner(load_catalog(AGENTS_FIXTURES), mail).run(
        "send_reply", REPLY, key="run1:reply:0", caller=CALLER
    )
    assert out.ok and out.output["status"] == "sent"
    sent = mail.sent["run1:reply:0"]
    assert (sent.to, sent.subject, sent.body) == (("ana@example.com",), REPLY["subject"], REPLY["body"])


async def test_the_acknowledgement_hands_its_message_to_the_same_provider() -> None:
    mail = MemorySender()
    out = await LocalToolRunner(load_catalog(AGENTS_FIXTURES), mail).run(
        "send_acknowledgement", REPLY, key="run1:ack:0", caller=CALLER
    )
    assert out.ok and out.output["status"] == "sent"
    assert mail.sent["run1:ack:0"].to == ("ana@example.com",)


class FakeSmtp:
    """A mail server that takes every message, or answers a recipient whose address holds `refused` with `refusal`,
    or takes the message and never says so (`silent`), or answers the taken message with `taken`."""

    def __init__(
        self, refusal: str | None = None, *, refused: str = "", silent: bool = False, taken: str = "250 taken"
    ) -> None:
        self.refusal, self.refused, self.silent, self.taken = refusal, refused, silent, taken

    async def serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        def say(line: str) -> None:
            writer.write(line.encode() + b"\r\n")

        say("220 mail.test")
        while line := (await reader.readline()).decode().strip():
            if line.startswith("rcpt") and self.refusal and self.refused in line:
                say(self.refusal)
            elif line == "data":
                say("354 go on")
                while await reader.readline() != b".\r\n":
                    pass
                if self.silent:
                    await reader.read()
                    break
                say(self.taken)
            else:
                say("221 bye" if line == "QUIT" else "250 ok")
        writer.close()


async def _acknowledge(
    server: FakeSmtp | None, monkeypatch: pytest.MonkeyPatch, rig: tuple[Any, ...], to: str = REPLY["to"]
) -> Any:
    """The gateway's error for one acknowledgement sent through `server`, or through a port nothing listens on."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    listening = await asyncio.start_server(server.serve, "127.0.0.1", port) if server else None
    sender = SmtpSender("127.0.0.1", port, "ops@bank.example", starttls=False, timeout=1.0)
    monkeypatch.setattr(conftest, "MemorySender", lambda: sender)
    _, _, tenant, _ = rig
    async with serve_gateway(*rig) as g:
        key = "run1:ack:1:1"
        run = {"thread": g.thread, "step": key, "act": "workflow:claims"}
        body = {"tool": "send_acknowledgement", "input": REPLY | {"to": to}, "key": key, "runContext": run}
        r = await g.client.post("/v1/calls", json=body, headers=service_headers(tenant, team="team_ops"))
    if listening:
        listening.close()
    assert r.status_code == 200 and r.json()["data"]["ok"] is False, r.text
    return error_of(r.json()["data"]["output"])


@pytest.fixture
def rig(engine: AsyncEngine, seed: dict[str, Any], tenant: str, catalog_tools: list[dict[str, Any]]) -> tuple[Any, ...]:
    return engine, seed, tenant, catalog_tools


@pytest.mark.parametrize("server", [None, FakeSmtp("451 4.7.1 Try again later")], ids=["down", "try-later"])
async def test_a_mail_server_down_for_a_moment_is_a_failure_the_run_sends_again(
    server: FakeSmtp | None, monkeypatch: pytest.MonkeyPatch, rig: tuple[Any, ...]
) -> None:
    error = await _acknowledge(server, monkeypatch, rig)
    assert never_sent(error), error


async def test_an_address_the_mail_server_refuses_fails_once_with_the_reason(
    monkeypatch: pytest.MonkeyPatch, rig: tuple[Any, ...]
) -> None:
    error = await _acknowledge(FakeSmtp("550 5.1.1 No such person here"), monkeypatch, rig)
    assert not never_sent(error) and "No such person here" in error["message"], error


async def test_a_message_the_server_took_for_some_of_its_people_names_the_others_and_is_not_sent_again(
    monkeypatch: pytest.MonkeyPatch, rig: tuple[Any, ...]
) -> None:
    server = FakeSmtp("550 5.1.1 No such person here", refused="bo@")
    error = await _acknowledge(server, monkeypatch, rig, to="ana@example.com, bo@example.com")
    assert "bo@example.com" in error["message"] and "No such person here" in error["message"], error
    assert "ana@example.com" not in error["message"] and sent_and_unanswered(error), error


async def test_a_mail_server_silent_after_taking_the_message_leaves_the_send_uncertain(
    monkeypatch: pytest.MonkeyPatch, rig: tuple[Any, ...]
) -> None:
    error = await _acknowledge(FakeSmtp(silent=True), monkeypatch, rig)
    assert sent_and_unanswered(error), error


@pytest.mark.parametrize("taken", ["no reply code", "251 will forward"])
async def test_a_reply_below_400_to_the_taken_message_leaves_the_send_uncertain(
    taken: str, monkeypatch: pytest.MonkeyPatch, rig: tuple[Any, ...]
) -> None:
    error = await _acknowledge(FakeSmtp(taken=taken), monkeypatch, rig)
    assert sent_and_unanswered(error), error
