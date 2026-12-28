"""Mail out, by failure mode: a provider picked in code instead of settings, a send that reports success with no
provider, a missing secret found at the first send instead of at start-up, each provider not sending what it was
given, and a server that speaks TLS from the first byte (port 465) that is never reached, or trusted under another
name, whose failed connection is not told as a message that never left, or that is spoken to in a TLS older than 1.2."""

from __future__ import annotations

import asyncio
import base64
import json
import socketserver
import ssl
import threading
import uuid
from collections.abc import Generator
from contextlib import contextmanager, suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from ops_email import (
    EmailProviders,
    FolderSender,
    GraphSender,
    GraphToken,
    MailNotConfiguredError,
    MailNotSentError,
    OutboundAttachment,
    OutboundMessage,
    ResendSender,
    SmtpSender,
    UnconfiguredSender,
    send_failure,
)
from ops_email.outbound import mime_message
from ops_service_kit.settings import Settings

from .conftest import MAILPIT_SMTP

MSG = OutboundMessage(
    "run1:send:0:1",
    ("customer@example.com",),
    "Your dispute",
    "We have your claim.",
    (OutboundAttachment("letter.pdf", "application/pdf", b"%PDF-1.4"),),
)


async def test_smtp_delivers_the_message_with_its_attachment_and_a_message_id_from_the_key(mailpit: str) -> None:
    subject = f"Your dispute {uuid.uuid4().hex[:8]}"
    msg = OutboundMessage(MSG.key + subject, MSG.to, subject, MSG.body, MSG.attachments)
    ref = await SmtpSender("127.0.0.1", MAILPIT_SMTP, "ops@bank.example", starttls=False).send(msg)
    async with httpx.AsyncClient(base_url=mailpit) as api:
        found = (await api.get("/api/v1/search", params={"query": f'subject:"{subject}"'})).json()["messages"]
        [summary] = found
        full = (await api.get(f"/api/v1/message/{summary['ID']}")).json()
    assert full["To"][0]["Address"] == "customer@example.com" and full["Subject"] == subject
    # The same key gives the same Message-ID, so a mail sent twice anyway reaches the receiver as one.
    assert f"<{full['MessageID']}>" == ref == str(mime_message(msg, "ops@bank.example")["Message-ID"])
    assert [a["FileName"] for a in full["Attachments"]] == ["letter.pdf"]


async def test_resend_posts_the_key_as_idempotency_key() -> None:
    seen: list[httpx.Request] = []

    def route(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"id": "re_123"})

    http = httpx.AsyncClient(base_url="https://resend.test", transport=httpx.MockTransport(route))
    assert await ResendSender(http, "key", "ops@bank.example").send(MSG) == "re_123"
    [r] = seen
    body = json.loads(r.content)
    assert r.url.path == "/emails" and r.headers["idempotency-key"] == MSG.key
    assert r.headers["authorization"] == "Bearer key"
    assert body["to"] == ["customer@example.com"] and body["attachments"][0]["filename"] == "letter.pdf"


async def test_graph_send_mail_posts_as_the_sending_mailbox() -> None:
    seen: list[httpx.Request] = []

    def route(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.endswith("/token"):
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
        return httpx.Response(202)

    http = httpx.AsyncClient(base_url="https://graph.test", transport=httpx.MockTransport(route))
    token = GraphToken(http, login_url="https://login.test", tenant="t", client_id="c", secret="s", scope="x")
    assert await GraphSender(http, token, "ops@bank.example").send(MSG) == MSG.key
    send = seen[-1]
    assert send.url.path == "/v1.0/users/ops@bank.example/sendMail"
    assert json.loads(send.content)["message"]["toRecipients"] == [
        {"emailAddress": {"address": "customer@example.com"}}
    ]


async def test_no_provider_fails_the_send_instead_of_reporting_sent() -> None:
    with pytest.raises(MailNotConfiguredError):
        await UnconfiguredSender().send(MSG)
    assert isinstance(EmailProviders(Settings(mail_provider="none")).sender(), UnconfiguredSender)


def test_the_provider_comes_from_settings(tmp_path: Path) -> None:
    s = Settings(mail_provider="fake", mail_from="ops@bank.example", mail_fake_out_dir=tmp_path)
    assert isinstance(EmailProviders(s).sender(), FolderSender)
    s = Settings(mail_provider="smtp", mail_from="ops@bank.example", smtp_host="smtp.bank.example")
    assert isinstance(EmailProviders(s).sender(), SmtpSender)
    s = Settings(mail_provider="resend", mail_from="ops@bank.example", resend_api_key="k")  # pyright: ignore[reportArgumentType]
    assert isinstance(EmailProviders(s).sender(), ResendSender)


@pytest.mark.parametrize(
    "settings",
    [
        {"mail_provider": "smtp", "mail_from": "ops@bank.example"},
        {"mail_provider": "resend", "mail_from": "ops@bank.example"},
        {"mail_provider": "graph", "mail_from": "ops@bank.example"},
        {"mail_provider": "smtp", "smtp_host": "h"},
        {
            "mail_provider": "fake",
            "mail_from": "ops@bank.example",
            "environment": "test",
            "auth_mode": "platform",
            "review_key": "r",
            "secrets_key": "ab" * 32,
        },
    ],
)
def test_a_missing_secret_or_a_fake_outside_dev_refuses_at_start_up(settings: dict[str, str]) -> None:
    with pytest.raises(MailNotConfiguredError):
        EmailProviders(Settings(**settings))  # pyright: ignore[reportArgumentType]


async def test_the_dev_fake_writes_what_went_out(tmp_path: Path) -> None:
    ref = await FolderSender(tmp_path, "ops@bank.example").send(MSG)
    record = json.loads((tmp_path / f"{ref}.json").read_text())
    assert record["to"] == ["customer@example.com"] and record["attachments"][0]["size"] == 8


MX, MX_USER, MX_PASSWORD = "mx.demo.test", "ops@demo.test", "mail-pw"


def issue(folder: Path, host: str) -> tuple[Path, Path]:
    """A throwaway CA (`ca.pem`) and a certificate it signed for `host` alone, with its key: (ca, chain)."""
    now, ca_key, key = (
        datetime.now(UTC),
        ec.generate_private_key(ec.SECP256R1()),
        ec.generate_private_key(ec.SECP256R1()),
    )
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Test mail CA")])
    ca_id = x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key())

    def certificate(subject: x509.Name, public: ec.EllipticCurvePublicKey) -> x509.CertificateBuilder:
        return (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(ca_name)
            .public_key(public)
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=1))
            .not_valid_after(now + timedelta(days=1))
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(ca_id), critical=False)
        )

    signs = x509.KeyUsage(False, False, False, False, False, True, True, False, False)
    ca = (
        certificate(ca_name, ca_key.public_key())
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(signs, critical=True)
        .add_extension(ca_id, critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    leaf = (
        certificate(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host)]), key.public_key())
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(host)]), critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    pem = serialization.Encoding.PEM
    (folder / "ca.pem").write_bytes(ca.public_bytes(pem))
    private = key.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    (folder / "mx.pem").write_bytes(private + leaf.public_bytes(pem))
    return folder / "ca.pem", folder / "mx.pem"


def allow_old_tls(context: ssl.SSLContext) -> None:
    """`context` takes TLS from 1.0 on, with the ciphers and signatures that needs, as an older default did."""
    context.minimum_version = ssl.TLSVersion.TLSv1
    context.set_ciphers("ALL:@SECLEVEL=0")


class TlsMailServer(socketserver.ThreadingTCPServer):
    """A submission server that speaks TLS from the first byte, offers no STARTTLS, and takes mail only from the
    account it knows. `heard` is every command that reached it; `mail` is what it accepted. `newest` is the newest TLS
    it speaks."""

    daemon_threads = True

    def __init__(self, chain: Path, newest: ssl.TLSVersion = ssl.TLSVersion.MAXIMUM_SUPPORTED) -> None:
        super().__init__(("127.0.0.1", 0), TlsMailSession)
        self.tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.tls.load_cert_chain(chain)
        if newest is not ssl.TLSVersion.MAXIMUM_SUPPORTED:
            allow_old_tls(self.tls)
            self.tls.maximum_version = newest
        self.heard: list[str] = []
        self.mail: list[str] = []


class TlsMailSession(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        server = self.server
        assert isinstance(server, TlsMailServer)
        self.request.settimeout(10)
        try:
            conn = server.tls.wrap_socket(self.request, server_side=True)
        except OSError:  # the client did not speak TLS, or refused the certificate
            return
        signed_in, account = False, base64.b64encode(f"\0{MX_USER}\0{MX_PASSWORD}".encode()).decode()
        with conn, conn.makefile("rwb") as wire:

            def say(line: str) -> None:
                wire.write(line.encode() + b"\r\n")
                wire.flush()

            say(f"220 {MX} ready")
            while line := wire.readline().decode().strip():
                server.heard.append(line)
                verb = line.split(" ", 1)[0].upper()
                if verb == "EHLO":
                    say(f"250-{MX}")
                    say("250 AUTH PLAIN")
                elif verb == "AUTH":
                    signed_in = line == f"AUTH PLAIN {account}"
                    say("235 signed in" if signed_in else "535 wrong password")
                elif verb == "DATA":
                    say("354 go on")
                    body: list[str] = []
                    while (part := wire.readline().decode()) not in (".\r\n", ""):
                        body.append(part)
                    server.mail.append("".join(body))
                    say("250 taken")
                elif verb == "QUIT":
                    return say("221 bye")
                else:
                    say("250 ok" if signed_in else "530 sign in first")


@contextmanager
def tls_mail_server(chain: Path, newest: ssl.TLSVersion = ssl.TLSVersion.MAXIMUM_SUPPORTED) -> Generator[TlsMailServer]:
    with TlsMailServer(chain, newest) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            yield server
        finally:
            server.shutdown()


async def loopback() -> str:
    return "127.0.0.1"


def implicit_tls_sender(server: socketserver.TCPServer) -> SmtpSender:
    """A sender for `mx.demo.test` that dials the server's address, as an egress check hands it one."""
    return SmtpSender(
        MX,
        server.server_address[1],
        MX_USER,
        username=MX_USER,
        password=MX_PASSWORD,
        timeout=10,
        implicit_tls=True,
        address_source=loopback,
    )


async def test_a_server_that_speaks_tls_from_the_first_byte_takes_the_signed_in_mail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The certificate names mx.demo.test only, so the delivery also shows it was checked against the host and not
    against 127.0.0.1, the address dialled."""
    ca, chain = issue(tmp_path, MX)
    monkeypatch.setenv("SSL_CERT_FILE", str(ca))
    with tls_mail_server(chain) as server:
        ref = await implicit_tls_sender(server).send(MSG)
    [taken] = server.mail
    assert f"Message-ID: {ref}" in taken and "To: customer@example.com" in taken


async def test_a_tls_server_with_another_hosts_certificate_gets_no_password_and_no_mail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ca, chain = issue(tmp_path, "other.demo.test")
    monkeypatch.setenv("SSL_CERT_FILE", str(ca))
    with tls_mail_server(chain) as server, pytest.raises(MailNotSentError, match=r"mx\.demo\.test"):
        await implicit_tls_sender(server).send(MSG)
    assert server.heard == [] and server.mail == []


class PlainMailServer(socketserver.ThreadingTCPServer):
    """A server that greets in the clear, as port 587 does. `closed` is set once its caller has hung up."""

    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), PlainMailSession)
        self.closed = threading.Event()


class PlainMailSession(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        server = self.server
        assert isinstance(server, PlainMailServer)
        self.request.settimeout(10)
        self.request.sendall(b"220 mail.test ready\r\n")
        with suppress(ConnectionError):
            while self.request.recv(4096):
                pass
        server.closed.set()


@pytest.mark.parametrize(("listening", "code"), [(True, "TLS_FAILED"), (False, "CONNECT_FAILED")])
async def test_a_tls_connection_that_fails_is_a_message_that_never_left(listening: bool, code: str) -> None:
    with PlainMailServer() as server:
        if listening:
            threading.Thread(target=server.serve_forever, daemon=True).start()
        else:
            server.socket.close()
        with pytest.raises(MailNotSentError) as failed:
            await implicit_tls_sender(server).send(MSG)
        if listening:
            assert await asyncio.to_thread(server.closed.wait, 10), "the connection was left open"
            server.shutdown()
    assert send_failure(failed.value)["code"] == code


async def test_a_server_that_offers_only_tls_1_1_gets_no_mail(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Whatever the installed Python allows by default: here its default context would take TLS 1.1."""
    ca, chain = issue(tmp_path, MX)
    default = ssl.create_default_context

    def loose(*args: Any, **kwargs: Any) -> ssl.SSLContext:
        context = default(*args, **kwargs)
        allow_old_tls(context)
        return context

    monkeypatch.setenv("SSL_CERT_FILE", str(ca))
    monkeypatch.setattr(ssl, "create_default_context", loose)
    with tls_mail_server(chain, ssl.TLSVersion.TLSv1_1) as server:
        try:
            told = await implicit_tls_sender(server).send(MSG)
        except MailNotSentError as e:
            told = send_failure(e)["code"]
    assert (server.heard, server.mail, told) == ([], [], "TLS_FAILED")
