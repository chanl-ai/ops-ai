"""Names the route a setup or demo script called, as the route's OpenAPI document writes it, for its messages.

`scripts/route_name.mjs` holds the same rule for the JavaScript scripts; `scripts/tests/test_route_name.py` runs both on
the same addresses."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import httpx

# The console's page of an invitation, and the platform's routes under one.
INVITATION = re.compile(r"(?<=/)(invites?)/([^/?#\s\"']+)")
TOKEN = "{token}"
# How the services write an error's code: one word.
CODE = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,63}")
NO_CODE = "no error code"


def route(address: str) -> str:
    """The path of `address` with an invitation written `{token}`; its host and its query are left out."""
    path = re.sub(r"^[a-z][a-z0-9+.-]*://[^/?#]*", "", address)
    return INVITATION.sub(rf"\1/{TOKEN}", re.split(r"[?#]", path, maxsplit=1)[0])


def refusal(r: httpx.Response) -> str:
    """What a refused call says: its method, its route, the status and the error's code."""
    try:
        body = r.json()
    except ValueError:
        body = None
    error = body.get("error") if isinstance(body, dict) else None
    code = error.get("code") if isinstance(error, dict) else None
    named = code if isinstance(code, str) and CODE.fullmatch(code) else NO_CODE
    return f"{r.request.method} {route(r.request.url.path)} answered {r.status_code}: {named}"
