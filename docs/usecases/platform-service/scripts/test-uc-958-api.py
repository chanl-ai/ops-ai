"""uc-958 a signed-in role reads its own profile, api layer: docs/usecases/platform-service/a-signed-in-role-reads-its.md.
Reads only, so it runs on a deployed host too."""

from __future__ import annotations

from usecase_harness import as_role, check, data, finish, platform

with platform() as (api, _):
    for step, role in ((1, "viewer"), (2, "builder")):
        r = api.get("/v1/me", headers=as_role(api, role))
        me = data(r) if r.status_code == 200 else {}
        check(f"{step} the {role} reads their own profile (200)", r.status_code == 200, r.status_code)
        held = [t.get("role") for t in me.get("teams") or []]
        check(f"{step} the profile names the {role} role in a team", role in held, held)

    r = api.get("/v1/me")
    check("3 the profile route refuses a call with no credentials (401)", r.status_code == 401, r.status_code)

finish()
