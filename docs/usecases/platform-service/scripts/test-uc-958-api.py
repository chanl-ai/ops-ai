"""uc-958 a signed-in role reads its own profile, api layer: docs/usecases/platform-service/a-signed-in-role-reads-its.md.
Reads only, so it runs on a deployed host too."""

from __future__ import annotations

import httpx
from usecase_harness import check, client, data, finish, scratch, service_url

with scratch() as run:
    for step, role in ((1, "viewer"), (2, "builder")):
        with client("platform", role, run) as api:
            r = api.get("/v1/me")
            me = data(r) if r.status_code == 200 else {}
            check(f"{step} the {role} reads their own profile (200)", r.status_code == 200, r.status_code)
            held = [t.get("role") for t in me.get("teams") or []]
            check(f"{step} the profile names the {role} role in a team", role in held, held)

    # No credentials: a call that carries none, to the target's own address.
    r = httpx.get(f"{service_url('platform')}/v1/me", timeout=30)
    check("3 the profile route refuses a call with no credentials (401)", r.status_code == 401, r.status_code)

finish()

# proof run touch
