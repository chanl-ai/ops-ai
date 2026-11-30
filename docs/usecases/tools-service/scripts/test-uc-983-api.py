"""uc-983, api layer: docs/usecases/tools-service/tools-outcomes-on-staging.md, job 4. A team admin adds an app on an
address the workspace has not allowed yet: the refusal says Security must allow it, and Security has that request
waiting, so nobody has to ask in another channel. Runs on the staging app only, as the roles team's admin; the app
is refused, and is removed if it was made."""

from __future__ import annotations

from on_staging import as_role, rows
from usecase_harness import check, data, finish

HOST = "mcp.tools-outcomes.example"  # a reserved name: no allow-list holds it and a request for it harms nothing

with as_role("admin", "tools") as tools:
    added = tools.post("/v1/apps", json={"name": "Docs search", "authKind": "none", "serverUrl": f"https://{HOST}/mcp"})
    made = data(added).get("id") if added.status_code in (200, 201) else None
    check(
        "the refusal names the address and who allows it",
        added.status_code == 400 and HOST in added.text and "Security" in added.text,
        f"{added.status_code} {added.text[:200]}",
    )
    held = rows(tools.get("/v1/egress/hosts", params={"search": HOST}))
    check(
        "Security has a request to allow the address, made by the refusal",
        any(h.get("host") == HOST and h.get("status") in ("requested", "pending", "held") for h in held),
        held[:3],
    )
    if made:
        tools.delete(f"/v1/apps/{made}")

finish()
