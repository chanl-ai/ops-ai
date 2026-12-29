# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""What a send that failed says, the same for SMTP, Resend and Graph, in the codes the workflow engine reads
(ops_engine.journal): the message was not sent, so it may be sent again; the server refused it, with its reason, so
sending it again would not help; or it may have been sent, so nothing sends it again by itself."""

from __future__ import annotations

import smtplib
import ssl

import httpx

from ops_service_kit.http import Json

from .outbound import MailNotSentError, MailPartlySentError

# How much of a provider's own answer is repeated.
_REASON_CHARS = 300


def _said(code: str, message: str, side: str, status: int | None = None) -> Json:
    error: Json = {"code": code, "message": message, "side": side}
    return error | ({"status": status} if status is not None else {})


def _smtp_answer(e: OSError) -> tuple[int, str] | None:
    """The reply code and words of a server that answered and refused."""
    if isinstance(e, smtplib.SMTPRecipientsRefused):
        code, words = next(iter(e.recipients.values()))
    elif isinstance(e, smtplib.SMTPResponseException):
        code, words = e.smtp_code, e.smtp_error
    else:
        return None
    return code, (words.decode(errors="replace") if isinstance(words, bytes) else words)[:_REASON_CHARS]


def _refused_before_sending(cause: OSError) -> Json | None:
    """What a mail server that answered, before it was given the message, said no to; None when it did not answer."""
    answer = _smtp_answer(cause)
    if answer is not None and answer[0] >= 400:
        code, words = answer
        if code < 500:
            message = f"The mail server asked to try again later ({code} {words}); the message was not sent."
            return _said("RATE_LIMITED", message, "upstream")
        if isinstance(cause, smtplib.SMTPAuthenticationError):
            return _said("AUTH_FAILED", "The mail server refused the sign-in; the message was not sent.", "upstream")
        return _said("INVALID_INPUT", f"The mail server refused to take the message: {code} {words}", "upstream")
    # No STARTTLS, or no sign-in method both sides have: the settings ask for what the server does not offer, which
    # smtplib says with these two classes themselves, not with their subclasses for a connection that dropped.
    if isinstance(cause, smtplib.SMTPNotSupportedError) or type(cause) is smtplib.SMTPException:
        return _said("INVALID_INPUT", f"The mail server cannot take the message: {cause}", "upstream")
    return None


def _not_sent(cause: BaseException | None) -> Json:
    if isinstance(cause, OSError) and (refused := _refused_before_sending(cause)) is not None:
        return refused
    if isinstance(cause, httpx.HTTPStatusError):
        status = cause.response.status_code
        if status != 429 and status < 500:
            message = f"The mail service refused the sign-in ({status}); the message was not sent."
            return _said("AUTH_FAILED", message, "upstream", status)
    if isinstance(cause, ValueError | KeyError | TypeError):
        message = "The mail service's sign-in answered with no token; the message was not sent."
        return _said("CONNECT_FAILED", message, "upstream")
    code = "TLS_FAILED" if isinstance(cause, ssl.SSLError) else "CONNECT_FAILED"
    return _said(code, "The mail server could not be reached; the message was not sent.", "ours")


def send_failure(e: OSError | httpx.HTTPError) -> Json:
    """The `error` of a send that raised: {code, message, side, status?}."""
    if isinstance(e, MailNotSentError):
        return _not_sent(e.__cause__)
    if isinstance(e, httpx.ConnectError | httpx.ConnectTimeout | httpx.PoolTimeout):
        return _not_sent(None)
    if isinstance(e, httpx.HTTPStatusError):
        status, words = e.response.status_code, e.response.text[:_REASON_CHARS]
        if status == 429:
            return _said(
                "RATE_LIMITED", "The mail service is rate limiting; the message was not sent.", "upstream", 429
            )
        if status < 500:
            message = f"The mail service refused the message ({status}): {words}"
            return _said("INVALID_ARGUMENTS", message, "upstream", status)
        message = f"The mail service failed ({status}); the message may have been sent."
        return _said("UPSTREAM_ERROR", message, "upstream", status)
    if isinstance(e, MailPartlySentError):
        # Every address is named, so a long answer is cut and never the list.
        most = _REASON_CHARS // len(e.refused)
        each = [f"{who} ({code} {words.decode(errors='replace')[:most]})" for who, (code, words) in e.refused.items()]
        message = f"The mail server sent the message to its other recipients and refused {', '.join(each)}."
        return _said("UPSTREAM_ERROR", message, "upstream")
    if isinstance(e, OSError):
        if (answer := _smtp_answer(e)) is not None:
            code, words = answer
            # Below 400 refuses nothing: a reply nobody could read, or a success other than the one expected.
            if code < 400:
                message = "The mail server gave no clear answer to the message; the message may have been sent."
                return _said("UPSTREAM_ERROR", message, "upstream")
            if code < 500:
                message = f"The mail server asked to try again later ({code} {words}); the message was not sent."
                return _said("RATE_LIMITED", message, "upstream")
            return _said("INVALID_INPUT", f"The mail server refused the message: {code} {words}", "upstream")
        if isinstance(e, smtplib.SMTPNotSupportedError):
            return _said("INVALID_INPUT", f"The mail server cannot take the message: {e}", "upstream")
    message = "The connection to the mail server broke off; the message may have been sent."
    return _said("UPSTREAM_ERROR", message, "upstream")
