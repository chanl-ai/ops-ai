"""A person who reaches a new host through a discovery or an MCP server's address asks Security, as adding an
operation does (test_held_hosts): the answer is 202 with the Security task, and a second attempt waits on the same
task. By failure mode: an imported API's spec address, an MCP server's address in a discovery, and an MCP server
added as an app, each refused with no request made."""

from __future__ import annotations

import httpx

from .test_review_decisions import (
    REVIEWS,
    person,
    signed_in,  # noqa: F401  # pyright: ignore[reportUnusedImport]
)

SPEC_HOST = "unlisted-specs.example.com"
MCP_HOST = "unlisted-mcp.example.com"


def held(r: httpx.Response, host: str) -> str:
    """The run key of a 202 that held `host` for Security, after checking the answer says so."""
    assert r.status_code == 202, r.text
    data = r.json()["data"]
    assert (data["heldFor"], data["host"]) == ("security", host), data
    return str(data["runKey"])


async def test_an_api_spec_on_an_unlisted_host_asks_security_once(
    signed_in: tuple[httpx.AsyncClient, dict[str, dict[str, str]]],  # noqa: F811
) -> None:
    c, people = signed_in
    REVIEWS.hosts.clear()
    source = {"kind": "openapi", "specUrl": f"https://{SPEC_HOST}/openapi.json"}
    first = held(await c.post("/v1/tool-modules/discover", json=source, headers=people["james"]), SPEC_HOST)
    again = held(await c.post("/v1/tool-modules/discover", json=source, headers=people["james"]), SPEC_HOST)
    assert again == first, "a second attempt waits on the same task"
    assert [h["host"] for h in REVIEWS.hosts] == [SPEC_HOST]


async def test_an_mcp_server_on_an_unlisted_host_asks_security_from_a_discovery(
    signed_in: tuple[httpx.AsyncClient, dict[str, dict[str, str]]],  # noqa: F811
) -> None:
    c, people = signed_in
    REVIEWS.hosts.clear()
    source = {"kind": "mcp", "url": f"https://{MCP_HOST}/mcp"}
    held(await c.post("/v1/tool-modules/discover", json=source, headers=people["james"]), MCP_HOST)
    assert [h["host"] for h in REVIEWS.hosts] == [MCP_HOST]


async def test_an_mcp_server_added_as_an_app_on_an_unlisted_host_asks_security(
    signed_in: tuple[httpx.AsyncClient, dict[str, dict[str, str]]],  # noqa: F811
    tenant: str,
) -> None:
    c, _ = signed_in
    REVIEWS.hosts.clear()
    admin = person(tenant, "Priya Shah", {"team_platform": "admin"})
    body = {"name": "Docs search", "authKind": "none", "serverUrl": f"https://{MCP_HOST}/mcp"}
    held(await c.post("/v1/apps", json=body, headers=admin), MCP_HOST)
    assert [h["host"] for h in REVIEWS.hosts] == [MCP_HOST]
