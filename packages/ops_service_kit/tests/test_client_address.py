"""The address a limit counts: the forwarded one only through a trusted proxy (F1), and in a dev install a caller on
this machine with no proxy in front is not counted, so local sign-ins and use-case runs never lock each other (F2)."""

from __future__ import annotations

from starlette.requests import Request

from ops_service_kit.client_address import client_address, counted_address

LOOPBACK = ["127.0.0.1/32"]


def _request(peer: str, forwarded: str | None = None) -> Request:
    headers = [(b"x-forwarded-for", forwarded.encode())] if forwarded else []
    return Request({"type": "http", "method": "POST", "path": "/", "headers": headers, "client": (peer, 40000)})


def test_a_forwarded_address_is_read_only_through_a_trusted_proxy() -> None:
    assert client_address(_request("127.0.0.1", "203.0.113.7"), LOOPBACK) == "203.0.113.7"
    assert client_address(_request("198.51.100.9", "203.0.113.7"), LOOPBACK) == "198.51.100.9"


def test_only_a_dev_install_leaves_a_direct_local_caller_uncounted() -> None:
    assert counted_address(_request("127.0.0.1"), LOOPBACK, dev=True) is None
    assert counted_address(_request("127.0.0.1"), LOOPBACK, dev=False) == "127.0.0.1"
    assert counted_address(_request("127.0.0.1", "203.0.113.7"), LOOPBACK, dev=True) == "203.0.113.7"
