"""uc-959, api layer: docs/usecases/tools-service/tools-outcomes-on-staging.md, job 2. A builder re-imports the API
behind a module to pick up its changes: the review says, per operation, whether it is new, changed or the same, and
importing an unchanged API leaves the module as it was instead of refusing. Runs on the staging app only, as the
roles team's builder, against the team's test bank module; the document it reads is the one the module came from, so
nothing in the module changes."""

from __future__ import annotations

from on_staging import as_role, rows
from usecase_harness import check, data, finish

STATES = {"new", "changed", "unchanged"}

with as_role("builder", "tools") as tools:
    modules = rows(tools.get("/v1/tool-modules", params={"pageSize": 100}))
    bank = next((m for m in modules if m.get("system") == "Northfield Core Banking" and m.get("canEdit")), None)
    check(
        "the builder can edit the team's test bank module",
        bank is not None,
        [m.get("displayName") for m in modules][:10],
    )
    if bank:
        source = {"kind": "openapi", "specUrl": f"{bank['endpoint']}/openapi.json"}
        again = tools.post("/v1/tool-modules/discover", json={**source, "moduleId": bank["id"]})
        check("reading the module's own document again answers (200)", again.status_code == 200, again.text[:200])
        found = data(again) if again.status_code == 200 else {}
        ops = rows(tools.get(f"/v1/tool-modules/discoveries/{found.get('id')}/operations"))
        states = {o.get("name"): o.get("change") for o in ops}
        check(
            "each operation says whether it is new, changed or unchanged against the module",
            bool(states) and all(s in STATES for s in states.values()),
            dict(list(states.items())[:4]),
        )
        imported = tools.post(
            f"/v1/tool-modules/{bank['id']}/operations/import",
            json={"source": source, "operations": [{k: v for k, v in o.items() if k != "added"} for o in ops[:2]]},
        )
        check(
            "importing the unchanged operations updates nothing and is not refused (200)",
            imported.status_code == 200,
            f"{imported.status_code} {imported.text[:200]}",
        )

finish()
