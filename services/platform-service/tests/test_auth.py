"""Sign-in, session, refresh, sign-out and the published keys (P1 to P3a, P4a), by failure mode."""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta

import httpx
import pytest
import sqlalchemy as sa

from ops_platform.api.app import create_public_app
from ops_platform.auth import Auth
from ops_platform.store.identity import Rotation
from ops_platform.store.tables import audit_entries
from ops_policy import Ed25519Signer, Ed25519Verifier, TokenError, mint, verify
from ops_service_kit.settings import Settings

from .conftest import DEMO_PASSWORD, Person, Platform, rig_address, seed_tx


async def test_sign_in_issues_a_token_any_service_verifies_with_the_published_key(platform: Platform) -> None:
    p = await platform.person(roles=("admin", "viewer"))
    r = await platform.sign_in(p)
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    jwks = (await platform.public.get("/.well-known/jwks.json")).json()
    claims = verify(data["token"], Ed25519Verifier.from_jwk(jwks["keys"][0], "agents"))
    assert claims["tenant_id"] == p.tenant_id and claims["sub"] == p.user_id
    assert sorted(claims["team_ids"]) == sorted(p.teams) and claims["roles"] == p.teams
    assert claims["kind"] == "person" and claims["auth_method"] == "dev"
    with pytest.raises(TokenError) as refused:
        verify(data["token"], Ed25519Verifier.from_jwk(jwks["keys"][0], "billing"))
    assert refused.value.reason == "audience"


async def test_the_published_key_set_holds_no_private_material(platform: Platform) -> None:
    r = await platform.public.get("/.well-known/jwks.json")
    assert r.status_code == 200 and "max-age" in r.headers["cache-control"]
    [key] = r.json()["keys"]
    assert key["kid"] == platform.signer.kid and "d" not in key


@pytest.mark.parametrize("password", ["wrong", ""])
async def test_a_wrong_password_is_401(platform: Platform, password: str) -> None:
    p = await platform.person()
    assert (await platform.sign_in(p, password)).status_code == 401


async def test_an_unknown_email_is_401(platform: Platform) -> None:
    r = await platform.public.post("/v1/auth/sign-in", json={"email": "nobody@bank.test", "password": "x"})
    assert r.status_code == 401


async def test_an_email_in_two_tenants_is_refused_rather_than_guessed(platform: Platform) -> None:
    a = await platform.person()
    await platform.person(email=a.email)
    assert (await platform.sign_in(a)).status_code == 401


async def test_sign_in_is_closed_when_no_demo_password_is_configured(platform: Platform) -> None:
    p = await platform.person()
    app = create_public_app(platform.store, platform.signer, demo_password=None, audiences=["platform"])
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://p") as c:
        r = await c.post("/v1/auth/sign-in", json={"email": p.email, "password": ""})
    assert r.status_code == 401


async def test_session_returns_the_principal_for_the_token(platform: Platform) -> None:
    p = await platform.person(roles=("builder",))
    token = (await platform.sign_in(p)).json()["data"]["token"]
    r = await platform.public.get("/v1/auth/session", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200, r.text
    principal = r.json()["data"]
    assert principal["tenantId"] == p.tenant_id and principal["teamIds"] == list(p.teams)
    assert principal["authMethod"] == "dev" and principal["kind"] == "person"


async def test_session_refuses_no_token_and_a_token_from_another_key(platform: Platform) -> None:
    p = await platform.person()
    assert (await platform.public.get("/v1/auth/session")).status_code == 401
    forged = mint(
        {"sub": p.user_id, "tenant_id": p.tenant_id, "aud": ["platform"]},
        Ed25519Signer.generate(platform.signer.kid),
        ttl_s=60,
    )
    r = await platform.public.get("/v1/auth/session", headers={"Authorization": f"Bearer {forged}"})
    assert r.status_code == 401


# Where the window comes from: the same setting the service reads, so the tests move with it.
GRACE_S = Settings().platform_refresh_grace_seconds
SESSION_TTL_S = Auth.session_ttl_s
# Real time passes between two calls (more on SQL Server); a check meant to be inside the window stays this far from
# its edge.
MARGIN_S = 10


def iso(t: datetime) -> str:
    return t.isoformat(timespec="milliseconds").replace("+00:00", "Z")


async def renew(platform: Platform, refresh_token: str) -> httpx.Response:
    return await platform.public.post("/v1/auth/refresh", json={"refreshToken": refresh_token})


async def is_live(platform: Platform, token: str) -> bool:
    r = await platform.public.get("/v1/auth/session", headers={"Authorization": f"Bearer {token}"})
    return r.status_code == 200


async def audit_actions(platform: Platform, p: Person) -> list[str]:
    async with seed_tx(platform.engine, p.tenant_id) as c:
        rows = await c.execute(sa.select(audit_entries.c.action).where(audit_entries.c.tenant_id == p.tenant_id))
        return list(rows.scalars())


async def reuse_audited(platform: Platform, p: Person) -> bool:
    return "auth.refresh_reuse" in await audit_actions(platform, p)


async def audit_rows(platform: Platform, p: Person, action: str) -> list[tuple[str, str, str]]:
    """(actor, target kind, target id) of each entry of one action in the person's tenant."""
    q = sa.select(audit_entries.c.actor, audit_entries.c.target_kind, audit_entries.c.target_id).where(
        audit_entries.c.tenant_id == p.tenant_id, audit_entries.c.action == action
    )
    async with seed_tx(platform.engine, p.tenant_id) as c:
        return [(str(r[0]), str(r[1]), str(r[2])) for r in (await c.execute(q)).all()]


async def test_refresh_rotates_and_reuse_of_a_rotated_token_after_the_window_ends_the_session(
    platform: Platform,
) -> None:
    p = await platform.person()
    first = (await platform.sign_in(p)).json()["data"]
    r = await renew(platform, first["refreshToken"])
    assert r.status_code == 200, r.text
    second = r.json()["data"]
    assert second["refreshToken"] != first["refreshToken"]

    platform.clock.advance(GRACE_S + 1)
    reused = await renew(platform, first["refreshToken"])
    assert reused.status_code == 401
    # The reuse is treated as theft: the current refresh token and the session both stop working.
    assert (await renew(platform, second["refreshToken"])).status_code == 401
    assert not await is_live(platform, second["token"])
    assert await reuse_audited(platform, p)


async def test_the_previous_refresh_token_renews_inside_the_window_and_the_session_lives(platform: Platform) -> None:
    # A page that unloads before it stores a renewal's reply presents the spent token next.
    p = await platform.person()
    first = (await platform.sign_in(p)).json()["data"]
    assert (await renew(platform, first["refreshToken"])).status_code == 200

    platform.clock.advance(GRACE_S - MARGIN_S)
    again = await renew(platform, first["refreshToken"])
    assert again.status_code == 200, again.text
    third = again.json()["data"]
    assert third["refreshToken"] != first["refreshToken"]
    assert await is_live(platform, third["token"])
    # The retry used the spent token up: only two hashes are kept, so a second retry with it matches nothing.
    assert (await renew(platform, first["refreshToken"])).status_code == 401
    assert (await renew(platform, third["refreshToken"])).status_code == 200
    assert not await reuse_audited(platform, p)
    # The retry is recorded, so a spent token that was used shows in the log; the ordinary renewals write nothing.
    assert (await audit_actions(platform, p)).count("auth.refresh_grace") == 1


async def test_a_stolen_previous_token_used_once_inside_the_window_does_not_leave_its_thief_alone(
    platform: Platform,
) -> None:
    # The owner has renewed once (B current, A previous) and someone holding A renews inside the window, as a page that
    # lost its reply would. The owner's B must still be known afterwards: if it matches nothing the owner is refused
    # while the thief's token keeps renewing, and the session is the thief's alone. Two tabs that renew at once end the
    # same way. A thief who renews a second time before the owner returns leaves B two back, which only two stored
    # hashes cannot tell from a guess.
    p = await platform.person()
    first = (await platform.sign_in(p)).json()["data"]
    second = (await renew(platform, first["refreshToken"])).json()["data"]
    thief = await renew(platform, first["refreshToken"])
    assert thief.status_code == 200, thief.text

    owner = await renew(platform, second["refreshToken"])

    assert owner.status_code == 200 or not await is_live(platform, thief.json()["data"]["token"]), (
        f"the owner was refused ({owner.status_code}) and the thief's session lives"
    )


async def test_the_owners_token_ends_the_session_once_a_stolen_previous_token_was_used(platform: Platform) -> None:
    # Past the window the owner's B is the previous token, spent: the copy it signals is the thief's, so the session
    # ends for both rather than staying with the one who renewed first.
    p = await platform.person()
    first = (await platform.sign_in(p)).json()["data"]
    second = (await renew(platform, first["refreshToken"])).json()["data"]
    thief = (await renew(platform, first["refreshToken"])).json()["data"]
    platform.clock.advance(GRACE_S + 1)

    assert (await renew(platform, second["refreshToken"])).status_code == 401

    assert not await is_live(platform, thief["token"])
    assert (await renew(platform, thief["refreshToken"])).status_code == 401
    assert await reuse_audited(platform, p)


async def test_a_token_two_rotations_back_is_refused_alone_even_inside_the_window(platform: Platform) -> None:
    p = await platform.person()
    first = (await platform.sign_in(p)).json()["data"]
    second = (await renew(platform, first["refreshToken"])).json()["data"]
    third = (await renew(platform, second["refreshToken"])).json()["data"]

    assert (await renew(platform, first["refreshToken"])).status_code == 401
    assert await is_live(platform, third["token"])
    assert (await renew(platform, third["refreshToken"])).status_code == 200
    assert not await reuse_audited(platform, p)


async def test_a_refresh_secret_that_matches_nothing_is_refused_and_the_session_lives(platform: Platform) -> None:
    # Whoever has seen a session id can send any secret under it, so a secret that matches nothing says nothing
    # about the owner: it fails its own request and leaves the session, and the owner's next renewal, alone.
    owner = await platform.person()
    signed = (await platform.sign_in(owner)).json()["data"]
    session_id = signed["refreshToken"].partition(".")[0]

    assert (await renew(platform, f"{session_id}.not-the-secret")).status_code == 401

    assert await is_live(platform, signed["token"])
    assert (await renew(platform, signed["refreshToken"])).status_code == 200
    assert not await reuse_audited(platform, owner)


async def test_each_refused_renewal_under_a_session_is_audited_against_it(platform: Platform) -> None:
    owner = await platform.person()
    signed = (await platform.sign_in(owner)).json()["data"]
    session_id = signed["refreshToken"].partition(".")[0]

    assert (await renew(platform, f"{session_id}.wrong")).status_code == 401
    assert (await renew(platform, f"{session_id}.also-wrong")).status_code == 401
    # No session behind the id: no tenant to write the entry in.
    assert (await renew(platform, "ses_unknown.wrong")).status_code == 401

    rows = await audit_rows(platform, owner, "auth.refresh_refused")
    assert rows == [(owner.user_id, "session", session_id)] * 2


MAX_FAILURES = Settings().signin_max_failures


async def test_refused_renewals_under_one_session_are_limited_and_never_block_its_owner(platform: Platform) -> None:
    owner = await platform.person()
    signed = (await platform.sign_in(owner)).json()["data"]
    session_id = signed["refreshToken"].partition(".")[0]

    for _ in range(MAX_FAILURES - 1):
        assert (await renew(platform, f"{session_id}.wrong")).status_code == 401
    locking = await renew(platform, f"{session_id}.wrong")
    assert (locking.status_code, locking.json()["error"]["code"]) == (429, "refresh_locked"), locking.text
    assert (await renew(platform, f"{session_id}.wrong")).status_code == 429

    # The count turns wrong secrets away; the right one is never counted against its owner.
    assert (await renew(platform, signed["refreshToken"])).status_code == 200
    # Past the limit nothing more is written: the audit holds one entry per counted refusal.
    assert len(await audit_rows(platform, owner, "auth.refresh_refused")) == MAX_FAILURES


@pytest.mark.parametrize("ended", ["expired", "signed_out", "reused"])
async def test_a_session_that_has_ended_answers_its_owners_token_with_a_plain_401_nobody_counts(
    platform: Platform, ended: str
) -> None:
    # A console left open past the session's life keeps presenting its right token: that is no guess, so it is not
    # counted against the session, audited, or turned into a 429.
    owner = await platform.person()
    signed = (await platform.sign_in(owner)).json()["data"]
    current = signed
    if ended == "expired":
        platform.clock.advance(SESSION_TTL_S + MARGIN_S)
    elif ended == "signed_out":
        out = await platform.public.post("/v1/auth/sign-out", headers={"Authorization": f"Bearer {signed['token']}"})
        assert out.status_code == 204
    else:
        current = (await renew(platform, signed["refreshToken"])).json()["data"]
        platform.clock.advance(GRACE_S + 1)
        assert (await renew(platform, signed["refreshToken"])).status_code == 401

    for _ in range(MAX_FAILURES + 1):
        assert (await renew(platform, current["refreshToken"])).status_code == 401
    assert await audit_rows(platform, owner, "auth.refresh_refused") == []


async def test_renewing_with_the_previous_token_does_not_move_the_window(platform: Platform) -> None:
    # Measured from the rotation: a retry that renews does not give the token it let go of a window of its own.
    p = await platform.person()
    first = (await platform.sign_in(p)).json()["data"]
    second = (await renew(platform, first["refreshToken"])).json()["data"]
    platform.clock.advance(GRACE_S - MARGIN_S)
    third = await renew(platform, first["refreshToken"])
    assert third.status_code == 200, third.text

    platform.clock.advance(MARGIN_S + 2)
    assert (await renew(platform, second["refreshToken"])).status_code == 401
    assert not await is_live(platform, third.json()["data"]["token"])


async def test_the_previous_refresh_token_does_not_revive_a_signed_out_session(platform: Platform) -> None:
    p = await platform.person()
    first = (await platform.sign_in(p)).json()["data"]
    second = (await renew(platform, first["refreshToken"])).json()["data"]
    auth = {"Authorization": f"Bearer {second['token']}"}
    assert (await platform.public.post("/v1/auth/sign-out", headers=auth)).status_code == 204

    assert (await renew(platform, first["refreshToken"])).status_code == 401


async def test_the_previous_refresh_token_does_not_renew_a_session_that_expired_inside_the_window(
    platform: Platform,
) -> None:
    p = await platform.person()
    first = (await platform.sign_in(p)).json()["data"]
    platform.clock.advance(SESSION_TTL_S - MARGIN_S)
    assert (await renew(platform, first["refreshToken"])).status_code == 200

    platform.clock.advance(MARGIN_S + 5)
    assert (await renew(platform, first["refreshToken"])).status_code == 401


async def test_the_previous_token_of_a_console_session_does_not_renew_it_as_another_kind(platform: Platform) -> None:
    # Only a console renewal is given a window, so nothing reaches this through a route; the store holds the line.
    p = await platform.person()
    first = (await platform.sign_in(p)).json()["data"]
    assert (await renew(platform, first["refreshToken"])).status_code == 200
    session_id, _, secret = first["refreshToken"].partition(".")
    ref = await platform.store.session(session_id)
    assert ref is not None

    now = platform.clock()
    rotation = await platform.store.rotate(
        ref,
        presented=hashlib.sha256(secret.encode()).hexdigest(),
        replacement=hashlib.sha256(b"replacement").hexdigest(),
        at=iso(now),
        request_id="req_kind",
        kind="mcp",
        grace_since=iso(now - timedelta(seconds=GRACE_S)),
    )

    assert rotation is Rotation.REFUSED
    assert (await renew(platform, first["refreshToken"])).status_code == 200


async def test_a_refresh_secret_under_a_colleagues_session_id_renews_nothing(platform: Platform) -> None:
    # The session id in the token picks the row, and the row's user is who the new token is minted for; the secret
    # alone is not enough to pin the row, so a person's own secret under a colleague's id must match nothing. One
    # colleague session per probe keeps their refusal counts apart.
    viewer = await platform.person(roles=("viewer",))
    admin = await platform.person(roles=("admin",), tenant_id=viewer.tenant_id)
    first = (await platform.sign_in(viewer)).json()["data"]
    current = (await renew(platform, first["refreshToken"])).json()["data"]
    previous_secret = first["refreshToken"].partition(".")[2]
    current_secret = current["refreshToken"].partition(".")[2]

    for secret in (previous_secret, current_secret):
        theirs = (await platform.sign_in(admin)).json()["data"]
        probe = await renew(platform, f"{theirs['refreshToken'].partition('.')[0]}.{secret}")
        assert probe.status_code == 401, "another person's secret renewed the colleague's session"
        # The probe fails alone: the colleague stays signed in and renews with their own token.
        assert await is_live(platform, theirs["token"]), "another person's secret ended the colleague's session"
        assert (await renew(platform, theirs["refreshToken"])).status_code == 200


@pytest.mark.parametrize(("grace_s", "later_s", "renews"), [(60, 30, True), (0, 0, False)])
async def test_the_window_is_the_setting_and_zero_accepts_no_previous_token(
    platform: Platform, monkeypatch: pytest.MonkeyPatch, grace_s: int, later_s: int, renews: bool
) -> None:
    monkeypatch.setenv("OPS_PLATFORM_REFRESH_GRACE_SECONDS", str(grace_s))
    p = await platform.person()
    app = create_public_app(
        platform.store, platform.signer, demo_password=DEMO_PASSWORD, audiences=["platform"], clock=platform.clock
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://p", headers=rig_address()
    ) as c:
        signed = await c.post("/v1/auth/sign-in", json={"email": p.email, "password": DEMO_PASSWORD})
        first = signed.json()["data"]["refreshToken"]
        assert (await c.post("/v1/auth/refresh", json={"refreshToken": first})).status_code == 200
        platform.clock.advance(later_s)
        again = await c.post("/v1/auth/refresh", json={"refreshToken": first})
    assert (again.status_code == 200) is renews


async def test_sign_out_ends_the_session_and_its_refresh_token(platform: Platform) -> None:
    p = await platform.person()
    data = (await platform.sign_in(p)).json()["data"]
    auth = {"Authorization": f"Bearer {data['token']}"}
    assert (await platform.public.post("/v1/auth/sign-out", headers=auth)).status_code == 204
    assert (await platform.public.get("/v1/auth/session", headers=auth)).status_code == 401
    r = await platform.public.post("/v1/auth/refresh", json={"refreshToken": data["refreshToken"]})
    assert r.status_code == 401


async def test_sign_in_and_sign_out_are_audited(platform: Platform) -> None:
    p = await platform.person()
    token = (await platform.sign_in(p)).json()["data"]["token"]
    await platform.public.post("/v1/auth/sign-out", headers={"Authorization": f"Bearer {token}"})
    async with seed_tx(platform.engine, p.tenant_id) as c:
        rows = (
            await c.execute(
                sa.select(audit_entries.c.action, audit_entries.c.actor).where(audit_entries.c.tenant_id == p.tenant_id)
            )
        ).all()
    assert sorted(rows) == [("auth.sign_in", p.user_id), ("auth.sign_out", p.user_id)]


async def test_sign_in_rejects_unknown_fields(platform: Platform) -> None:
    p = await platform.person()
    body = {"email": p.email, "password": "x", "tenantId": p.tenant_id}
    assert (await platform.public.post("/v1/auth/sign-in", json=body)).status_code == 400


async def test_a_refresh_in_the_same_second_still_gives_a_new_access_token(platform: Platform) -> None:
    # Tokens carried only second-resolution times, so a refresh in the same second as sign-in repeated the token
    # byte for byte; each now carries its own id.
    p = await platform.person()
    first = (await platform.sign_in(p)).json()["data"]
    refreshed = await platform.public.post("/v1/auth/refresh", json={"refreshToken": first["refreshToken"]})
    second = refreshed.json()["data"]
    assert second["token"] != first["token"]
