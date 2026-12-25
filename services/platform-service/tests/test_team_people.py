"""GET /v1/team-people: which of the people asked for by email are active members of one team, with each one's name,
role and admin flag, plus the team's admins, so another service can say who may be named for a team's record. By
failure mode: a member of another team, a removed member or an unknown address is answered as the team's; a person,
or a service without the settings:view scope, reads it."""

from __future__ import annotations

from ops_identity import dev_service_signer, mint_service_token
from ops_identity.testing import TEST_TOKEN_TTL_S
from ops_platform.store.roles import mirror_membership
from ops_platform.store.tables import members, users
from ops_service_kit.ids import new_id, now_iso

from .conftest import SignInRig, seed_tx
from .test_policies import _team_admin  # pyright: ignore[reportPrivateUsage]


def service(scopes: list[str], tenant: str) -> dict[str, str]:
    token = mint_service_token(
        dev_service_signer(),
        service="agents",
        audience="platform",
        tenant_id=tenant,
        scopes=scopes,
        ttl_s=TEST_TOKEN_TTL_S,
    )
    return {"Authorization": f"Bearer {token}"}


async def joins(signin: SignInRig, team: str, name: str, *, role: str = "viewer", status: str = "active") -> str:
    """A person of the rig's workspace with a membership of `team` in `status`; returns their address."""
    email, user, now = f"{name}@{signin.zone}", new_id("usr"), now_iso()
    async with seed_tx(signin.engine, signin.tenant) as c:
        await c.execute(
            users.insert().values(
                id=user, tenant_id=signin.tenant, email=email, name=name.title(), status="active", created_at=now
            )
        )
        await c.execute(
            members.insert().values(
                id=new_id("mem"), tenant_id=signin.tenant, team_id=team, user_id=user, email=email, role=role,
                status=status, created_at=now, updated_at=now,
            )
        )  # fmt: skip
        if status == "active":
            await mirror_membership(
                c, tenant_id=signin.tenant, team_id=team, user_id=user, member_role=role,
                security_team=signin.security_team, granted_by="test", at=now,
            )  # fmt: skip
    return email


async def test_only_the_teams_active_members_are_answered_with_role_and_admin_flag(signin: SignInRig) -> None:
    team, admin = await _team_admin(signin, "ana")
    other_team, _ = await _team_admin(signin, "ben")
    viewer = await joins(signin, team, "vic")
    removed = await joins(signin, team, "rae", status="removed")
    elsewhere = await joins(signin, other_team, "bo", role="builder")
    ana = f"ana@{signin.zone}"
    asked = [viewer.upper(), ana, removed, elsewhere, f"nobody@{signin.zone}"]  # any case names the same person
    headers = service(["settings:view"], signin.tenant)

    r = await signin.public.get("/v1/team-people", params={"teamId": team, "emails": asked}, headers=headers)
    assert r.status_code == 200, r.text
    people = {p["email"]: p for p in r.json()["data"]["people"]}
    assert set(people) == {viewer, ana}, "another team's member, a removed member or an unknown address"
    listed = await signin.public.get("/v1/settings/members", headers=admin)
    shown = {m["email"]: m["role"] for m in listed.json()["data"]["data"]}
    assert people[viewer] == {"email": viewer, "name": "Vic", "role": shown[viewer], "admin": False}, people
    assert (people[ana]["role"], people[ana]["admin"]) == (shown[ana], True), people
    assert r.json()["data"]["admins"] == [{"email": ana, "name": people[ana]["name"]}], "the team's admins"

    # The team's admins are answered whoever is asked for, and the same people are not the other team's.
    nobody = await signin.public.get("/v1/team-people", params={"teamId": team}, headers=headers)
    assert (nobody.json()["data"]["people"], [a["email"] for a in nobody.json()["data"]["admins"]]) == ([], [ana])
    theirs = await signin.public.get("/v1/team-people", params={"teamId": other_team, "emails": asked}, headers=headers)
    assert [p["email"] for p in theirs.json()["data"]["people"]] == [elsewhere], theirs.text
    assert [a["email"] for a in theirs.json()["data"]["admins"]] == [f"ben@{signin.zone}"], theirs.text
    abroad = await signin.public.get(
        "/v1/team-people", params={"teamId": team, "emails": asked}, headers=service(["settings:view"], "ten_other")
    )
    assert abroad.json()["data"] == {"people": [], "admins": []}, "another workspace's team"


async def test_a_person_and_a_service_without_the_scope_are_refused_the_teams_people(signin: SignInRig) -> None:
    team, admin = await _team_admin(signin, "ana")
    asked = {"teamId": team, "emails": [f"ana@{signin.zone}"]}
    bare = await signin.public.get("/v1/team-people", params=asked, headers=service([], signin.tenant))
    assert (bare.status_code, bare.json()["error"]["code"]) == (403, "scope_required"), bare.text
    person = await signin.public.get("/v1/team-people", params=asked, headers=admin)
    assert person.status_code == 403, person.text
