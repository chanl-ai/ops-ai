"""What a failed send says, by failure mode: a server that answered is not called unreachable, a setting no resend
changes is final, a sign-in put off is sent again, a token answer that is no token is a message not sent, and a message
taken with an unreadable answer may have been sent."""

from __future__ import annotations

import smtplib
from typing import Any

import httpx
import pytest

from ops_email import GraphSender, GraphToken, ResendSender
from ops_email.failures import send_failure
from ops_email.outbound import MailNotSentError
from ops_engine.journal import definitely_not_done, error_of, never_sent, sent_and_unanswered
from ops_tools.tools import LocalToolRunner

from .test_send_reply import CALLER, REPLY


def _before_sending(cause: OSError) -> MailNotSentError:
    e = MailNotSentError(str(cause))
    e.__cause__ = cause
    return e


@pytest.mark.parametrize(
    "cause",
    [
        smtplib.SMTPNotSupportedError("STARTTLS extension not supported by server."),
        smtplib.SMTPException("No suitable authentication method found."),
        smtplib.SMTPConnectError(554, b"5.7.1 No service for this address"),
    ],
    ids=["no-starttls", "no-sign-in-method", "greeting-refused"],
)
def test_a_server_that_answered_is_not_called_unreachable(cause: OSError) -> None:
    error = send_failure(_before_sending(cause))
    assert "could not be reached" not in str(error["message"]) and not never_sent(error), error
    assert definitely_not_done(error), error


def test_a_sign_in_the_mail_server_puts_off_is_sent_again() -> None:
    later = smtplib.SMTPAuthenticationError(454, b"4.7.0 Temporary authentication failure")
    error = send_failure(_before_sending(later))
    assert never_sent(error), error


@pytest.mark.parametrize(
    "answer",
    [lambda: httpx.Response(200, text="<html>maintenance</html>"), lambda: httpx.Response(200, json={})],
    ids=["page", "empty"],
)
async def test_a_mail_service_whose_sign_in_answers_with_a_page_is_a_message_not_sent(
    answer: object, local_catalog: Any
) -> None:
    asked: list[str] = []

    def route(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        return answer()  # pyright: ignore[reportCallIssue, reportUnknownVariableType]

    async with httpx.AsyncClient(transport=httpx.MockTransport(route), base_url="https://graph.test") as http:
        token = GraphToken(http, login_url="https://login.test", tenant="t", client_id="c", secret="s", scope="x")
        sender = GraphSender(http, token, "ops@bank.example")
        out = await LocalToolRunner(local_catalog, sender).run("send_reply", REPLY, key="k1", caller=CALLER)
    assert not out.ok and definitely_not_done(error_of(out.output)), out.output
    assert not [path for path in asked if path.endswith("/sendMail")]


@pytest.mark.parametrize(
    "answer",
    [lambda: httpx.Response(200, text="<html>maintenance</html>"), lambda: httpx.Response(200, json={})],
    ids=["page", "empty"],
)
async def test_a_message_the_mail_service_took_with_an_unreadable_answer_may_have_been_sent(
    answer: object, local_catalog: Any
) -> None:
    def route(_: httpx.Request) -> httpx.Response:
        return answer()  # pyright: ignore[reportCallIssue, reportUnknownVariableType]

    async with httpx.AsyncClient(transport=httpx.MockTransport(route), base_url="https://resend.test") as http:
        sender = ResendSender(http, "key", "ops@bank.example")
        out = await LocalToolRunner(local_catalog, sender).run("send_reply", REPLY, key="k1", caller=CALLER)
    assert not out.ok and sent_and_unanswered(error_of(out.output)), out.output
