"""The address a limit counts: the forwarded one only through a trusted proxy (F1), and in a dev install a caller on
this machine with no proxy in front is not counted, so local sign-ins and use-case runs never lock each other (F2);
on Fly the platform proxy hop Caddy appends is passed over, so nobody is counted as Fly's proxy (F3); one IPv6
holder counts once for its /64 (F4)."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

import pytest
from starlette.requests import Request

from ops_service_kit.client_address import client_address, counted_address

FLY = Path(__file__).resolve().parents[3] / "deploy" / "fly"

LOOPBACK = ["127.0.0.1/32"]


def _request(peer: str, forwarded: str | None = None) -> Request:
    headers = [(b"x-forwarded-for", forwarded.encode())] if forwarded else []
    return Request({"type": "http", "method": "POST", "path": "/", "headers": headers, "client": (peer, 40000)})


def test_a_forwarded_address_is_read_only_through_a_trusted_proxy() -> None:
    assert client_address(_request("127.0.0.1", "203.0.113.7"), LOOPBACK) == "203.0.113.7"
    assert client_address(_request("198.51.100.9", "203.0.113.7"), LOOPBACK) == "198.51.100.9"


@pytest.mark.parametrize(
    ("config", "peer", "proxy"),
    [
        (FLY / "fly.toml", "127.0.0.1", "172.16.3.2"),
        (FLY / "fly.toml", "127.0.0.1", "fdaa:0:1:a7b::2"),
        (FLY / "staging" / "platform.toml", "fdaa:0:1:a7b::5", "172.16.3.2"),
        (FLY / "staging" / "platform.toml", "fdaa:0:1:a7b::5", "fdaa:0:1:a7b::2"),
    ],
)
def test_a_fly_install_counts_the_person_and_not_flys_proxy(config: Path, peer: str, proxy: str) -> None:
    trusted = json.loads(tomllib.loads(config.read_text())["env"]["OPS_FORMS_TRUSTED_PROXIES"])
    assert client_address(_request(peer, f"203.0.113.9, {proxy}"), trusted) == "203.0.113.9"


def test_an_ipv6_holder_counts_once_for_its_64() -> None:
    one = counted_address(_request("127.0.0.1", "2001:db8:1:2::5"), LOOPBACK, dev=False)
    other = counted_address(_request("127.0.0.1", "2001:db8:1:2:ffff::9"), LOOPBACK, dev=False)
    assert one == other == "2001:db8:1:2::/64"
    assert counted_address(_request("127.0.0.1", "2001:db8:1:3::5"), LOOPBACK, dev=False) != one
    mapped = [counted_address(_request("127.0.0.1", f"::ffff:198.51.100.{n}"), LOOPBACK, dev=False) for n in (7, 8)]
    assert mapped == ["198.51.100.7", "198.51.100.8"]


def test_only_a_dev_install_leaves_a_direct_local_caller_uncounted() -> None:
    assert counted_address(_request("127.0.0.1"), LOOPBACK, dev=True) is None
    assert counted_address(_request("127.0.0.1"), LOOPBACK, dev=False) == "127.0.0.1"
    assert counted_address(_request("127.0.0.1", "203.0.113.7"), LOOPBACK, dev=True) == "203.0.113.7"
