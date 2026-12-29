"""Names every model alias and connection of the local stack that calls somewhere else than this machine, and the
aliases that are not on the stack's fake model. It signs in as the first admin and only reads: no model is called.

Exit status: 0 everything is on this machine, 1 something is not, 2 something could not be read. With --warn, as
`make health` and `make up` run it, the status is always 0.

This machine is a loopback address, `localhost` or `host.docker.internal`; no other name is looked up."""

from __future__ import annotations

import sys
from typing import Any

import httpx
from demo_model import MODELS, SHARED_CONNECTION, SHARED_SCRIPTED, address, admin_headers, free, listed_all, local


def shared_connection(m: httpx.Client) -> dict[str, Any] | None:
    """The install's shared default connection; None when this account is not shown where it calls."""
    r = m.get("/v1/models/providers/shared")
    found: dict[str, Any] = r.json()["data"] if r.status_code == 200 else {}
    return found if found.get("baseUrl") or found.get("type") == "scripted" else None


def check() -> int:
    with httpx.Client(base_url=MODELS, headers=admin_headers(), timeout=20) as m:
        connections = {c["id"]: c for c in listed_all(m, "/v1/models/providers")}
        aliases = listed_all(m, "/v1/models/aliases")
        shared = None
        if any(a["providerId"] == SHARED_CONNECTION for a in aliases):
            shared = shared_connection(m)
    away = [f"connection {c['name']}" for c in connections.values() if not local(c)]
    calls = [c for c in connections.values() if not local(c)]
    unread: list[str] = []
    hidden: list[str] = []
    off_fake: list[str] = []
    for alias in aliases:
        held = connections.get(alias["providerId"])
        if held is None and alias["providerId"] == SHARED_SCRIPTED:
            held = {"type": "scripted"}
        if held is None and alias["providerId"] == SHARED_CONNECTION:
            held = shared
        if held is None:
            (hidden if alias["providerId"] == SHARED_CONNECTION else unread).append(alias["name"])
            continue
        if not free(held):
            off_fake.append(alias["name"])
        if not local(held):
            away.append(f"alias {alias['name']}")
            calls.append(held)
    for name, connection in zip(away, calls, strict=True):
        url = connection.get("baseUrl")
        where = address(url) if url else "its provider's own address"
        print(f"model-check: {name} calls {where}, not on this machine")
    if away:
        print("model-check: those calls may be paid")
    if off_fake:
        print(f"model-check: aliases not on the fake model: {', '.join(off_fake)}")
    if unread:
        print(f"model-check: could not read where these aliases call: {', '.join(unread)}")
    if hidden:
        print(
            f"model-check: could not read where these aliases call: {', '.join(hidden)} (on the install's shared "
            "default, whose address only the workspace Owner is shown)"
        )
    if unread or hidden:
        return 2
    if away:
        return 1
    print(f"model-check: every alias is on this machine ({len(aliases)} aliases, {len(connections)} connections)")
    return 0


def main() -> int:
    warn = sys.argv[1:] == ["--warn"]
    try:
        status = check()
    # Whatever an answer holds: with --warn this is the last line of `make up`, which must not end on it.
    except (SystemExit, Exception) as failed:
        # An error from reading an address can quote its password; a stop's own line quotes none.
        said = str(failed) if isinstance(failed, SystemExit) else type(failed).__name__
        print(f"model-check: could not read the stack's models: {said}"[:300])
        status = 2
    return 0 if warn else status


if __name__ == "__main__":
    raise SystemExit(main())
