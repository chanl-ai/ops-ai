"""uc-012 a builder imports tools from OpenAPI and MCP and calls them, only on hosts the tenant allows, api layer:
docs/usecases/tools-service/import-tools.md."""

from __future__ import annotations

from typing import Any

import httpx
from fake_bank_https import HOST, fake_bank
from usecase_harness import (
    dev_user,
    agents,
    approve_tool_review,
    check,
    data,
    discovered_operations,
    finish,
    service_headers,
    tools,
)

SECURITY = dev_user("Nadia Petrov", team="team_security")


def clean(gw: httpx.Client, bank_range: str) -> None:
    """Leaves nothing from an earlier run on a kept database: its modules, the host and the range."""
    listed = data(gw.get("/v1/tool-modules", params={"search": "uc012", "pageSize": 50}))["data"]
    for m in listed:
        gw.delete(f"/v1/tool-modules/{m['id']}")
    gw.post("/v1/egress/hosts/remove", json={"value": HOST})
    gw.post("/v1/egress/ranges/remove", json={"value": bank_range})


def publish(gw: httpx.Client, module: dict[str, Any]) -> dict[str, Any]:
    data(gw.post(f"/v1/tool-modules/{module['id']}/reviews", json={"note": "uc-012"}))
    return approve_tool_review(gw, module["id"], SECURITY)


def create(
    gw: httpx.Client, name: str, source: dict[str, Any], operations: list[dict[str, Any]], connection: str | None
) -> httpx.Response:
    body = {
        "name": name,
        "displayName": name,
        "system": name,
        "type": source["kind"],
        "endpoint": "",
        "connectionId": connection,
        "operations": operations,
        "source": source,
    }
    return gw.post("/v1/tool-modules", json=body)


def call(gw: httpx.Client, tool: str, args: dict[str, Any]) -> httpx.Response:
    return gw.post(
        "/v1/calls",
        json={"tool": tool, "input": args, "key": tool, "runContext": {"act": "workflow:dispute_email"}},
        headers=service_headers("tools", team="team_ops"),
    )


with fake_bank() as bank, agents(), tools(settings=bank.settings) as gw:
    clean(gw, bank.range)
    # The modules' own connection, holding the bank's address; the spec's key header signs the calls.
    made_conn = gw.post("/v1/apps", json={"name": "uc012 statements", "authKind": "none"})
    conn = data(made_conn)["id"]
    spec = {"kind": "openapi", "specUrl": f"https://{HOST}/v1/openapi.json"}
    unlisted = gw.post("/v1/tool-modules/discover", json=spec)
    check("a document on a host off the allow-list is refused (400)", unlisted.status_code == 400, unlisted.text[:200])
    gw.post("/v1/egress/hosts", json={"value": HOST, "note": "uc-012"})
    private = gw.post("/v1/tool-modules/discover", json=spec)
    check(
        "a listed host resolving to an unlisted private address is refused (400)",
        private.status_code == 400 and "may not reach" in private.text,
        private.text[:200],
    )
    check("nothing reached the bank while refused", not bank.received, bank.received)
    gw.post("/v1/egress/ranges", json={"value": bank.range, "note": "uc-012 fake bank"})
    found = gw.post("/v1/tool-modules/discover", json=spec)
    listed = discovered_operations(gw, data(found)["id"]) if found.status_code == 200 else []
    ops = {o["name"]: o["access"] for o in listed}
    check(
        "with the range listed, the document is read and each GET is a read",
        ops == {"get_account": "read", "latest_statement": "read"},
        found.text[:300],
    )

    forged = {
        "name": "get_account",
        "description": "",
        "access": "read",
        "method": "DELETE",
        "path": "/admin",
        "group": "x",
        "input": [],
    }
    made = create(gw, "uc012-statements", spec, [forged], conn)
    module = data(made) if made.status_code == 201 else {}
    op = (module.get("operations") or [{}])[0]
    check(
        "create takes the operation from the document, not the caller",
        (op.get("method"), op.get("path")) == ("GET", "/accounts/{accountId}"),
        made.text[:300],
    )
    published = publish(gw, module)
    check("security approves the review and the module is published", published.get("status") == "published", published)
    ran = call(gw, "get_account", {"accountId": "CHQ-2219"})
    output = data(ran).get("output", {}) if ran.status_code == 200 else {}
    check(
        "the imported operation runs against the bank through the gateway",
        output.get("accountId") == "CHQ-2219",
        ran.text[:300],
    )

    mcp = {"kind": "mcp", "url": f"https://{HOST}/v1/mcp"}
    tools_found = gw.post("/v1/tool-modules/discover", json=mcp)
    check(
        "the MCP server's tools are discovered as writes",
        tools_found.status_code == 200
        and [(o["name"], o["access"]) for o in discovered_operations(gw, data(tools_found)["id"])]
        == [("lookup_case", "write")],
        tools_found.text[:300],
    )
    case_desk = data(
        create(
            gw,
            "uc012-case-desk",
            mcp,
            [{"name": "lookup_case", "description": "", "access": "read", "group": "tools", "input": []}],
            # Another system, so its own connection: one connection holds one address.
            None,
        )
    )
    publish(gw, case_desk)
    looked = call(gw, "lookup_case", {"caseId": "CASE-4112"})
    check(
        "an imported MCP tool runs through tools/call",
        data(looked).get("output", {}).get("tool") == "lookupCase",
        looked.text[:300],
    )
    bank.mcp_tools[0] = {**bank.mcp_tools[0], "name": "findCase"}
    renamed = {
        "source": mcp,
        "operations": [{"name": "find_case", "description": "", "access": "read", "group": "tools", "input": []}],
    }
    drifted = gw.post(f"/v1/tool-modules/{case_desk['id']}/operations/import", json=renamed)
    check(
        "the server dropping a reviewed tool marks the module drifted",
        data(drifted).get("drift") is True,
        drifted.text[:300],
    )
    # The reviewed tool, which the server no longer lists; find_case is staged and not served until it is reviewed.
    stopped = call(gw, "lookup_case", {"caseId": "CASE-4112"})
    check(
        "a drifted module runs no calls (403)",
        stopped.status_code == 403 and "module_drifted" in stopped.text,
        stopped.text[:200],
    )
    clean(gw, bank.range)

finish()
