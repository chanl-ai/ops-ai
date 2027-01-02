"""A script's own calls to a fake served on https: to read what it received, or to play a person's browser at its
sign-in page. It finds and trusts the fake by the settings tools-service is given for it."""

from __future__ import annotations

import json
import ssl
from typing import Any

import httpx


def fake_client(settings: dict[str, str], host: str, **options: Any) -> httpx.Client:
    """A client whose base is the fake's address for `host`. The address is an IP, so the handshake and the Host header
    name `host`, and the certificate is checked for that name against the fake's own."""
    address = json.loads(settings["OPS_EGRESS_RESOLVE"])[host]

    def name_the_host(request: httpx.Request) -> None:
        request.extensions["sni_hostname"] = host

    return httpx.Client(
        base_url=f"https://{address}",
        verify=ssl.create_default_context(cafile=settings["OPS_EGRESS_CA_FILE"]),
        headers={"Host": host} | options.pop("headers", {}),
        event_hooks={"request": [name_the_host]},
        **options,
    )
