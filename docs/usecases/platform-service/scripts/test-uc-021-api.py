"""uc-021 sign in, session, refresh, sign out, api layer: docs/usecases/platform-service/sign-in-and-sessions.md."""

from __future__ import annotations

import time

from usecase_harness import check, data, finish, platform

JAMES = {"email": "j.richardson@harborpine.example", "password": "northfield-demo"}


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# Tokens live two seconds here, so one expires inside the run.
# The refresh grace window is one second here, so a spent token falls outside it within the run.
with platform(token_ttl_s=2, env={"OPS_PLATFORM_REFRESH_GRACE_SECONDS": "1"}) as (api, _):
    r = api.post("/v1/auth/sign-in", json=JAMES)
    first = data(r) if r.status_code == 200 else {}
    check(
        "sign-in returns a token and a refresh token",
        bool(first.get("token") and first.get("refreshToken")),
        r.text[:200],
    )
    r = api.get("/v1/auth/session", headers=bearer(first.get("token", "")))
    check(
        "the session resolves to James on team_ops",
        r.status_code == 200 and data(r)["roles"] == {"team_ops": "builder"},
        r.text[:200],
    )
    time.sleep(3)
    r = api.get("/v1/auth/session", headers=bearer(first.get("token", "")))
    check("the token is 401 past its TTL", r.status_code == 401, r.status_code)
    r = api.post("/v1/auth/refresh", json={"refreshToken": first.get("refreshToken")})
    second = data(r) if r.status_code == 200 else {}
    fresh = api.get("/v1/auth/session", headers=bearer(second.get("token", "")))
    check("refresh returns a fresh token that resolves", fresh.status_code == 200, r.text[:200])
    # The token just spent would still renew for the refresh grace window, so rotate again: the first is then two
    # rotations back, which no window accepts.
    r = api.post("/v1/auth/refresh", json={"refreshToken": second.get("refreshToken")})
    latest = data(r) if r.status_code == 200 else {}
    check("a second refresh rotates again", r.status_code == 200 and latest.get("refreshToken") != second.get("refreshToken"), r.text[:200])
    # A secret that is not the session's current or previous one says nothing about its owner: it fails alone.
    stale = api.post("/v1/auth/refresh", json={"refreshToken": first.get("refreshToken")})
    check("a refresh token two rotations back is refused (401)", stale.status_code == 401, stale.status_code)
    after = api.get("/v1/auth/session", headers=bearer(latest.get("token", "")))
    check("the refusal left the session alive for its current token", after.status_code == 200, after.status_code)
    r = api.post("/v1/auth/refresh", json={"refreshToken": latest.get("refreshToken")})
    newest = data(r) if r.status_code == 200 else {}
    check("and the owner's own refresh token still renews", r.status_code == 200 and bool(newest), r.text[:200])
    # Non-vacuous: the session's own previous token, spent and presented after the window, is theft, so the whole
    # session ends, the current refresh token included.
    time.sleep(2)
    reused = api.post("/v1/auth/refresh", json={"refreshToken": latest.get("refreshToken")})
    check("reusing the previous refresh token after the window is 401", reused.status_code == 401, reused.status_code)
    r = api.post("/v1/auth/refresh", json={"refreshToken": newest.get("refreshToken")})
    check("the reuse ended the session for its current refresh token too", r.status_code == 401, r.status_code)

    third = data(api.post("/v1/auth/sign-in", json=JAMES))
    out = api.post("/v1/auth/sign-out", headers=bearer(third["token"]))
    r = api.get("/v1/auth/session", headers=bearer(third["token"]))
    check(
        "after sign-out the token is 401",
        out.status_code == 204 and r.status_code == 401,
        (out.status_code, r.status_code),
    )
    r = api.post("/v1/auth/refresh", json={"refreshToken": third["refreshToken"]})
    check("after sign-out the refresh token is 401", r.status_code == 401, r.status_code)

finish()
