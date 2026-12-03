"""The address of the caller behind the install's proxies, for limits counted per address (hosted form submissions,
assistant registrations and sign-in starts). Behind Caddy or the embed app every request's peer is the proxy, so a
limit keyed on the peer would count everyone as one caller."""

from __future__ import annotations

import ipaddress

from starlette.requests import Request


def client_address(request: Request, trusted: list[str]) -> str:
    """The right-most X-Forwarded-For entry outside the trusted proxies (CIDRs, `forms_trusted_proxies`), read from
    the raw header, when the request came from one of those proxies; otherwise the peer itself, since a header the
    caller wrote is its own word. A left-hand entry a client wrote itself is never reached. A service reading this
    runs uvicorn without proxy headers, so the peer is the connection's own."""
    nets = [ipaddress.ip_network(n, strict=False) for n in trusted]

    def inside(raw: str) -> bool:
        try:
            ip = ipaddress.ip_address(raw)
        except ValueError:
            return False
        return any(ip in n for n in nets)

    peer = request.client.host if request.client else "unknown"
    if not inside(peer):
        return peer
    chain = [p.strip() for p in request.headers.get("x-forwarded-for", "").split(",") if p.strip()]
    for hop in reversed(chain):
        if not inside(hop):
            return hop
    return chain[0] if chain else peer


def counted_address(request: Request, trusted: list[str], *, dev: bool) -> str | None:
    """The address a per-address limit counts, or None for a caller on this machine with no proxy in front in a dev
    install: every local console, script and use-case run is that one address, and one run's wrong passwords would
    lock the rest. An install that is not dev counts it like any other. An IPv6 caller is counted by its /64, the
    block one subscriber is handed, so changing the low bits does not make a new address; an IPv4 address written
    in IPv6 form is counted as itself."""
    address = client_address(request, trusted)
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return address
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if dev and ip.is_loopback:
        return None
    if isinstance(ip, ipaddress.IPv6Address):
        return str(ipaddress.ip_network(f"{ip}/64", strict=False))
    return str(ip)
