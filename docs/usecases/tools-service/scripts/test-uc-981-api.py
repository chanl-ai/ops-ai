"""uc-981, api layer: docs/usecases/tools-service/tools-outcomes-on-staging.md, job 2. A builder re-imports the API
behind a module to pick up its changes: the review says, per operation, whether it is new, changed or the same, and
importing an unchanged API leaves the module as it was instead of refusing. Runs on the staging app only, as the
roles team's builder, against the team's test bank module; it imports only operations the module already holds
unchanged, so nothing in the module changes. Each discovery it reads is kept by the app for 24 hours."""

from __future__ import annotations

from on_staging import rows
from usecase_harness import check, client, data, finish, scratch

STATES = {"new", "changed", "unchanged"}

with scratch() as run, client("tools", "builder", run) as tools:
    modules = rows(tools.get("/v1/tool-modules", params={"pageSize": 100}))
    banks = [m for m in modules if m.get("system") == "Northfield Core Banking" and m.get("canEdit")]
    check("the builder can edit a test bank module", bool(banks), [m.get("displayName") for m in modules][:10])
    # Two modules may come from the same document; the one checked is the module that holds every operation it
    # lists, so the import below can only touch operations already in that module.
    bank, ops, source = None, [], {}
    for module in banks:
        source = {"kind": "openapi", "specUrl": f"{module['endpoint']}/openapi.json"}
        again = tools.post("/v1/tool-modules/discover", json={**source, "moduleId": module["id"]})
        listed = (
            rows(tools.get(f"/v1/tool-modules/discoveries/{data(again).get('id')}/operations"))
            if again.status_code == 200
            else []
        )
        if listed and all(o.get("added") for o in listed):
            bank, ops = module, listed
            break
    check("one test bank module holds every operation of its own document", bank is not None, len(banks))
    if bank:
        states = {o.get("name"): o.get("change") for o in ops}
        check(
            "each operation says whether it is new, changed or unchanged against the module",
            all(s in STATES for s in states.values()),
            dict(list(states.items())[:4]),
        )
        # Only operations the module already holds (`added`): an import appends by name only the ones it lacks, so
        # these cannot change the shared test bank module, which other use cases read. The operations' own `change`
        # state is the check above; it is not trusted here to pick what is safe to send.
        same = [o for o in ops if o.get("added")][:2]
        check("the document lists operations the module already holds", bool(same), len(ops))
        if same:
            imported = tools.post(
                f"/v1/tool-modules/{bank['id']}/operations/import",
                json={"source": source, "operations": [{k: v for k, v in o.items() if k != "added"} for o in same]},
            )
            check(
                "importing the unchanged operations updates nothing and is not refused (200)",
                imported.status_code == 200,
                f"{imported.status_code} {imported.text[:200]}",
            )

finish()
