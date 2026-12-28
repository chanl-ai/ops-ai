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


def route(address: str) -> str:
    """The path of `address` with an invitation written `{token}`; its host and its query are left out."""
    path = re.sub(r"^[a-z][a-z0-9+.-]*://[^/?#]*", "", address)
    return INVITATION.sub(rf"\1/{TOKEN}", re.split(r"[?#]", path, maxsplit=1)[0])


def refusal(r: httpx.Response, limit: int = 300) -> str:
    """What a refused call says: its method, its route, the status and the start of the reply, worded the same way."""
    said = r.text
    for _, token in INVITATION.findall(r.request.url.path):
        said = said.replace(token, TOKEN)
    return f"{r.request.method} {route(r.request.url.path)} answered {r.status_code}: {said[:limit]}"
