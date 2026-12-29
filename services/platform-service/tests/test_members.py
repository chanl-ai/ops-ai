"""Me, teams, members and invites (P5 to P10, P13), by failure mode: a team the caller is not in, a non-admin writing,
the last admin demoted or removed (I6), a removed member's sessions and keys still working (I10), an invite that is
expired, used, renewed, or from a domain the tenant does not allow, and a body naming a tenant or team (I1, I5)."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
import sqlalchemy as sa

from ops_platform.store.roles import mirror_membership
from ops_platform.store.tables import audit_entries, members, role_assignments, tenants
from ops_platform.store.workspace import security_team_in
from ops_service_kit.ids import now_iso

from .conftest import SERVICE, Person, Platform, seed_tx
from .test_permissions import grant


async def bearer(platform: Platform, p: Person) -> dict[str, str]:
    r = await platform.sign_in(p)
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['data']['token']}"}


def team_of(p: Person, role: str = "admin") -> str:
    return next(t for t, r in p.teams.items() if r == role)


async def as_admin(platform: Platform) -> tuple[Person, dict[str, str]]:
    p = await platform.person(roles=("admin",))
    return p, {**(await bearer(platform, p)), "X-Team-Id": team_of(p)}


async def join(platform: Platform, admin: Person, role: str) -> Person:
    """Another person in the admin's tenant, an active member of the admin's team with `role`."""
    other = await platform.person(roles=(), tenant_id=admin.tenant_id)
    team = team_of(admin)
    async with seed_tx(platform.engine, admin.tenant_id) as c:
        await c.execute(
            members.insert().values(
                id=f"mem_{other.user_id}",
                tenant_id=admin.tenant_id,
                team_id=team,
                user_id=other.user_id,
                email=other.email,
                role=role,
                status="active",
                created_at="2026-01-01T00:00:00.000Z",
                updated_at="2026-01-01T00:00:00.000Z",
            )
        )
        # As every writer of a membership does: its role assignments follow it in the same transaction.
        await mirror_membership(
            c, tenant_id=admin.tenant_id, team_id=team, user_id=other.user_id, member_role=role,
            security_team=await security_team_in(c, admin.tenant_id),
            granted_by="test", at=now_iso(),
        )  # fmt: skip
    other.teams[team] = role
    return other


async def member_rows(platform: Platform, h: dict[str, str], **params: Any) -> list[dict[str, Any]]:
    r = await platform.public.get("/v1/settings/members", headers=h, params=params)
    assert r.status_code == 200, r.text
    return r.json()["data"]["data"]


async def test_me_names_the_user_and_every_team_with_its_role(platform: Platform) -> None:
    p = await platform.person(roles=("admin", "viewer"))
    r = await platform.public.get("/v1/me", headers=await bearer(platform, p))
    assert r.status_code == 200, r.text
    me = r.json()["data"]
    assert me["user"]["id"] == p.user_id and me["tenantId"] == p.tenant_id
    assert {t["id"]: t["role"] for t in me["teams"]} == p.teams


async def test_me_names_the_workspace_by_its_own_name(platform: Platform) -> None:
    # The console's header shows this instead of a sample name.
    p = await platform.person()
    async with seed_tx(platform.engine, p.tenant_id) as c:
        await c.execute(sa.update(tenants).where(tenants.c.id == p.tenant_id).values(name="Northgate Credit Union"))
    me = (await platform.public.get("/v1/me", headers=await bearer(platform, p))).json()["data"]
    assert me["tenantName"] == "Northgate Credit Union", me


async def test_me_names_no_workspace_rather_than_its_id(platform: Platform) -> None:
    # A blank name is null, so the header shows nothing instead of the tenant id.
    p = await platform.person()
    async with seed_tx(platform.engine, p.tenant_id) as c:
        await c.execute(sa.update(tenants).where(tenants.c.id == p.tenant_id).values(name=""))
    me = (await platform.public.get("/v1/me", headers=await bearer(platform, p))).json()["data"]
    assert me["tenantName"] is None, me


async def test_teams_lists_only_the_callers_teams(platform: Platform) -> None:
    p = await platform.person(roles=("builder",))
    await platform.person(roles=("admin",), tenant_id=p.tenant_id)
    r = await platform.public.get("/v1/teams", headers=await bearer(platform, p))
    assert r.status_code == 200, r.text
    listed = r.json()["data"]["data"]
    assert sorted(t["id"] for t in listed) == sorted(p.teams)
    assert listed[0]["memberCount"] == 1


async def test_teams_search_name_ids_and_page_on_the_server(platform: Platform) -> None:
    p = await platform.person(roles=("admin", "viewer"))
    h = await bearer(platform, p)
    by_role = {r: t for t, r in p.teams.items()}

    async def listed(**params: Any) -> dict[str, Any]:
        r = await platform.public.get("/v1/teams", params=params, headers=h)
        assert r.status_code == 200, r.text
        return r.json()["data"]

    assert [t["id"] for t in (await listed(search="viewer"))["data"]] == [by_role["viewer"]], "search reads the name"
    assert [t["id"] for t in (await listed(ids=by_role["admin"]))["data"]] == [by_role["admin"]], "ids names one"
    first, second = await listed(pageSize=1), await listed(pageSize=1, page=2)
    assert first["pagination"]["total"] == 2 and first["pagination"]["hasNext"], first["pagination"]
    assert {first["data"][0]["id"], second["data"][0]["id"]} == set(p.teams)


async def test_a_team_header_outside_the_token_is_403_and_absent_with_several_is_400(platform: Platform) -> None:
    p = await platform.person(roles=("admin", "viewer"))
    stranger = await platform.person(roles=("admin",), tenant_id=p.tenant_id)
    h = await bearer(platform, p)
    r = await platform.public.get("/v1/settings/members", headers={**h, "X-Team-Id": team_of(stranger)})
    assert r.status_code == 403 and r.json()["error"]["code"] == "team_forbidden"
    r = await platform.public.get("/v1/settings/members", headers=h)
    assert r.status_code == 400 and r.json()["error"]["code"] == "team_required"


async def test_one_team_is_selected_without_a_header(platform: Platform) -> None:
    p = await platform.person(roles=("admin",))
    rows = await member_rows(platform, await bearer(platform, p))
    assert [m["email"] for m in rows] == [p.email]


async def test_members_lists_the_current_team_only_and_filters(platform: Platform) -> None:
    admin, h = await as_admin(platform)
    viewer = await join(platform, admin, "viewer")
    await platform.person(roles=("admin",), tenant_id=admin.tenant_id)  # another team, same tenant
    rows = await member_rows(platform, h)
    assert sorted(m["email"] for m in rows) == sorted([admin.email, viewer.email])
    assert [m["email"] for m in await member_rows(platform, h, role="viewer")] == [viewer.email]
    assert all(m["teamId"] == team_of(admin) and m["team"] for m in rows)


async def test_only_an_admin_invites_changes_roles_or_removes(platform: Platform) -> None:
    admin, _ = await as_admin(platform)
    builder = await join(platform, admin, "builder")
    h = {**(await bearer(platform, builder)), "X-Team-Id": team_of(admin)}
    for path, body in (
        ("invite", {"emails": ["a@bank.test"], "role": "viewer"}),
        ("role", {"ids": ["mem_x"], "role": "viewer"}),
        ("delete", {"ids": ["mem_x"]}),
    ):
        r = await platform.public.post(f"/v1/settings/members/{path}", headers=h, json=body)
        assert r.status_code == 403, path


async def test_the_roles_grid_decides_member_changes_not_the_member_row(platform: Platform) -> None:
    """A role assigned in the team that grants access.manage lets a member invite whatever their member row
    says, and the right ends with the assignment."""
    admin, _ = await as_admin(platform)
    builder = await join(platform, admin, "builder")
    h = {**(await bearer(platform, builder)), "X-Team-Id": team_of(admin)}
    body = {"emails": ["granted@bank.test"], "role": "viewer"}
    await grant(platform, builder, team_of(admin), "admin", expires_at="2026-01-01T00:00:00.000Z")
    expired = await platform.public.post("/v1/settings/members/invite", headers=h, json=body)
    assert expired.status_code == 403 and expired.json()["error"]["code"] == "admin_required", expired.text
    async with seed_tx(platform.engine, admin.tenant_id) as c:
        await c.execute(
            role_assignments.update().where(role_assignments.c.subject_id == builder.user_id).values(expires_at=None)
        )
    r = await platform.public.post("/v1/settings/members/invite", headers=h, json=body)
    assert r.status_code == 200, r.text


async def test_invite_creates_invited_members_and_skips_existing_ones(platform: Platform) -> None:
    admin, h = await as_admin(platform)
    body = {"emails": ["zoe@bank.test", admin.email, "Al@bank.test"], "role": "approver"}
    r = await platform.public.post("/v1/settings/members/invite", headers=h, json=body)
    assert r.status_code == 200, r.text
    result = r.json()["data"]
    assert [(s["email"], s["reason"]) for s in result["skipped"]] == [(admin.email, "already_member")]
    # In the order asked, whatever order the rows were locked in.
    assert [i["email"] for i in result["invites"]] == ["zoe@bank.test", "al@bank.test"]
    assert [i["memberId"] for i in result["invites"]] == result["updated"]
    invited = await member_rows(platform, h, status="invited")
    assert sorted(m["email"] for m in invited) == ["al@bank.test", "zoe@bank.test"]
    assert all(m["role"] == "approver" for m in invited)


async def test_the_last_admin_is_skipped_with_a_reason(platform: Platform) -> None:
    admin, h = await as_admin(platform)
    [me] = [m for m in await member_rows(platform, h) if m["email"] == admin.email]
    r = await platform.public.post("/v1/settings/members/role", headers=h, json={"ids": [me["id"]], "role": "viewer"})
    assert r.json()["data"] == {"updated": [], "skipped": [{"id": me["id"], "reason": "last_admin"}]}
    r = await platform.public.post("/v1/settings/members/delete", headers=h, json={"ids": [me["id"]]})
    assert r.json()["data"] == {"updated": [], "skipped": [{"id": me["id"], "reason": "last_admin"}]}


async def test_only_an_active_membership_as_admin_makes_a_team_admin(platform: Platform) -> None:
    # The last-admin guards count a team's admins by membership: Admin given by a grant, an invite as admin and a
    # removed admin each leave the one admin the last, for a role change, a removal and leaving the team alike.
    admin, h = await as_admin(platform)
    team = team_of(admin)
    granted = await join(platform, admin, "viewer")
    await grant(platform, granted, team, "admin")
    r = await platform.public.post(
        "/v1/settings/members/invite", headers=h, json={"emails": [f"inv@{admin.email.split('@')[1]}"], "role": "admin"}
    )
    assert r.status_code == 200 and r.json()["data"]["updated"], r.text
    removed = await join(platform, admin, "admin")
    [gone] = [m["id"] for m in await member_rows(platform, h) if m["email"] == removed.email]
    r = await platform.public.post("/v1/settings/members/delete", headers=h, json={"ids": [gone]})
    assert r.json()["data"] == {"updated": [gone], "skipped": []}, r.text
    [me] = [m["id"] for m in await member_rows(platform, h) if m["email"] == admin.email]
    last = {"updated": [], "skipped": [{"id": me, "reason": "last_admin"}]}
    r = await platform.public.post("/v1/settings/members/role", headers=h, json={"ids": [me], "role": "viewer"})
    assert r.json()["data"] == last, r.text
    r = await platform.public.post("/v1/settings/members/delete", headers=h, json={"ids": [me]})
    assert r.json()["data"] == last, r.text
    r = await platform.public.post(f"/v1/settings/teams/{team}/leave", headers=h)
    assert r.status_code == 409 and r.json()["error"]["code"] == "last_admin", r.text


async def test_demoting_both_of_two_admins_keeps_one(platform: Platform) -> None:
    admin, h = await as_admin(platform)
    await join(platform, admin, "admin")
    ids = [m["id"] for m in await member_rows(platform, h, role="admin")]
    r = await platform.public.post("/v1/settings/members/role", headers=h, json={"ids": ids, "role": "builder"})
    result = r.json()["data"]
    assert len(result["updated"]) == 1 and result["skipped"][0]["reason"] == "last_admin"
    assert len(await member_rows(platform, h, role="admin")) == 1


async def test_a_role_change_applies(platform: Platform) -> None:
    admin, h = await as_admin(platform)
    viewer = await join(platform, admin, "viewer")
    [row] = await member_rows(platform, h, role="viewer")
    r = await platform.public.post(
        "/v1/settings/members/role", headers=h, json={"ids": [row["id"]], "role": "approver"}
    )
    assert r.json()["data"]["updated"] == [row["id"]]
    assert [m["email"] for m in await member_rows(platform, h, role="approver")] == [viewer.email]


async def test_removing_a_member_ends_their_sessions_and_disables_their_keys(platform: Platform) -> None:
    admin, h = await as_admin(platform)
    builder = await join(platform, admin, "builder")
    signed_in = (await platform.sign_in(builder)).json()["data"]
    key = await platform.api_key(builder)
    [row] = await member_rows(platform, h, role="builder")
    r = await platform.public.post("/v1/settings/members/delete", headers=h, json={"ids": [row["id"]]})
    assert r.json()["data"]["updated"] == [row["id"]]
    assert builder.email not in [m["email"] for m in await member_rows(platform, h)]
    auth = {"Authorization": f"Bearer {signed_in['token']}"}
    assert (await platform.public.get("/v1/auth/session", headers=auth)).status_code == 401
    refreshed = await platform.public.post("/v1/auth/refresh", json={"refreshToken": signed_in["refreshToken"]})
    assert refreshed.status_code == 401
    r = await platform.internal.post("/v1/auth/introspect", json={"apiKey": key}, headers=SERVICE)
    assert r.status_code == 401


async def invite_one(platform: Platform, h: dict[str, str], email: str, role: str = "builder") -> str:
    r = await platform.public.post("/v1/settings/members/invite", headers=h, json={"emails": [email], "role": role})
    return r.json()["data"]["invites"][0]["token"]


async def test_an_invite_reads_without_signing_in(platform: Platform) -> None:
    admin, h = await as_admin(platform)
    token = await invite_one(platform, h, "reader@bank.test")
    r = await platform.public.get(f"/v1/invites/{token}")
    assert r.status_code == 200, r.text
    preview = r.json()["data"]
    assert preview["email"] == "reader@bank.test" and preview["role"] == "builder"
    assert preview["teamId"] == team_of(admin) and preview["state"] == "pending"
    assert preview["invitedBy"] and not preview["invitedBy"].startswith("usr_"), "the page names who invited them"
    assert (await platform.public.get("/v1/invites/inv_notarealtokenatall")).status_code == 404


async def test_accepting_returns_a_token_that_already_carries_the_team(platform: Platform) -> None:
    admin, h = await as_admin(platform)
    token = await invite_one(platform, h, "joiner@bank.test")
    r = await platform.public.post(f"/v1/invites/{token}/accept", json={"name": "Jo Iner"})
    assert r.status_code == 200, r.text
    session = r.json()["data"]
    assert session["principal"]["teamIds"] == [team_of(admin)]
    assert session["principal"]["roles"] == {team_of(admin): "builder"}
    joined = [m for m in await member_rows(platform, h) if m["email"] == "joiner@bank.test"]
    assert joined[0]["status"] == "active" and joined[0]["name"] == "Jo Iner"
    again = await platform.public.post(f"/v1/invites/{token}/accept", json={"name": "Jo Iner"})
    assert again.status_code == 409 and again.json()["error"]["code"] == "invite_used"
    assert (await platform.public.get(f"/v1/invites/{token}")).json()["data"]["state"] == "accepted"


async def test_an_invite_to_an_existing_person_never_signs_in_whoever_holds_the_link(platform: Platform) -> None:
    """Takeover (tick 12 B1): an admin of team A invites team B's admin by email and accepts the link himself."""
    _attacker, h = await as_admin(platform)
    victim = await platform.person(roles=("admin",), tenant_id=_attacker.tenant_id)
    token = await invite_one(platform, h, victim.email, role="viewer")
    stolen = await platform.public.post(f"/v1/invites/{token}/accept", json={"name": "Anyone"})
    assert stolen.status_code == 401 and stolen.json()["error"]["code"] == "sign_in_as_invitee", stolen.text
    other = (await platform.sign_in(_attacker)).json()["data"]["token"]
    wrong = await platform.public.post(
        f"/v1/invites/{token}/accept", json={"name": "Anyone"}, headers={"Authorization": f"Bearer {other}"}
    )
    assert wrong.status_code == 403 and wrong.json()["error"]["code"] == "not_the_invitee", wrong.text
    preview = (await platform.public.get(f"/v1/invites/{token}")).json()["data"]
    assert preview["state"] == "pending" and preview["existingAccount"] is True, preview
    own = (await platform.sign_in(victim)).json()["data"]["token"]
    joined = await platform.public.post(
        f"/v1/invites/{token}/accept", json={"name": "Ignored"}, headers={"Authorization": f"Bearer {own}"}
    )
    assert joined.status_code == 200, joined.text
    principal = joined.json()["data"]["principal"]
    assert principal["sub"] == victim.user_id and principal["roles"][team_of(_attacker)] == "viewer", principal


async def test_an_account_made_after_the_check_still_needs_its_own_session(
    platform: Platform, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Race: the account check passes, then the invited email gets an account before the accept writes."""
    admin, h = await as_admin(platform)
    newcomer = await platform.person(roles=("admin",), tenant_id=admin.tenant_id)
    token = await invite_one(platform, h, newcomer.email, role="viewer")

    async def no_account(_self: object, _invite: object) -> None:
        return None

    monkeypatch.setattr("ops_platform.store.members.TeamStore.account_of", no_account)
    stolen = await platform.public.post(f"/v1/invites/{token}/accept", json={"name": "Anyone"})
    assert stolen.status_code == 401 and stolen.json()["error"]["code"] == "sign_in_as_invitee", stolen.text
    rows = [m for m in await member_rows(platform, h) if m["email"] == newcomer.email]
    assert rows and rows[0]["status"] == "invited", rows


async def test_an_expired_invite_reads_as_expired_and_cannot_be_accepted(platform: Platform) -> None:
    admin, h = await as_admin(platform)
    token = await invite_one(platform, h, "late@bank.test")
    async with seed_tx(platform.engine, admin.tenant_id) as c:
        await c.execute(
            members.update()
            .where(members.c.email == "late@bank.test")
            .values(invite_expires_at="2020-01-01T00:00:00.000Z")
        )
    assert (await platform.public.get(f"/v1/invites/{token}")).json()["data"]["state"] == "expired"
    r = await platform.public.post(f"/v1/invites/{token}/accept", json={"name": "Late"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "invite_expired"


async def test_an_address_outside_the_allowed_domains_is_refused_when_invited_and_when_accepting(
    platform: Platform,
) -> None:
    admin, h = await as_admin(platform)
    token = await invite_one(platform, h, "outsider@elsewhere.test")
    async with seed_tx(platform.engine, admin.tenant_id) as c:
        await c.execute(tenants.update().where(tenants.c.id == admin.tenant_id).values(allowed_domains=["bank.test"]))
    r = await platform.public.post(f"/v1/invites/{token}/accept", json={"name": "Out Sider"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "domain_not_allowed"
    body = {"emails": ["new@elsewhere.test", "outsider@elsewhere.test", "in@Bank.test"], "role": "viewer"}
    r = await platform.public.post("/v1/settings/members/invite", headers=h, json=body | {"renew": True})
    result = r.json()["data"]
    assert [(s["id"], s["email"], s["reason"]) for s in result["skipped"]] == [
        ("", "new@elsewhere.test", "domain_not_allowed"),
        ("", "outsider@elsewhere.test", "domain_not_allowed"),
    ]
    assert [i["email"] for i in result["invites"]] == ["in@bank.test"]


async def renew(platform: Platform, h: dict[str, str], email: str, role: str = "viewer") -> httpx.Response:
    """The Access page's invite, which gives a person who has not joined yet a fresh link."""
    body = {"emails": [email], "role": role, "renew": True}
    return await platform.public.post("/v1/settings/members/invite", headers=h, json=body)


async def accept(platform: Platform, token: str) -> httpx.Response:
    return await platform.public.post(f"/v1/invites/{token}/accept", json={"name": "Jo Iner"})


async def test_inviting_again_without_renew_skips_the_person_and_their_link_goes_on_working(platform: Platform) -> None:
    _admin, h = await as_admin(platform)
    first = await invite_one(platform, h, "kept@bank.test")
    body = {"emails": ["kept@bank.test"], "role": "viewer"}
    r = (await platform.public.post("/v1/settings/members/invite", headers=h, json=body)).json()["data"]
    assert [s["reason"] for s in r["skipped"]] == ["already_invited"] and r["invites"] == []
    assert (await accept(platform, first)).status_code == 200


async def test_only_who_may_invite_in_the_team_renews_an_invite(platform: Platform) -> None:
    admin, h = await as_admin(platform)
    first = await invite_one(platform, h, "asked@bank.test")
    builder = await join(platform, admin, "builder")
    other = await platform.person(roles=("admin",), tenant_id=admin.tenant_id)
    for person, code in ((builder, "admin_required"), (other, "team_forbidden")):
        r = await renew(platform, {**(await bearer(platform, person)), "X-Team-Id": team_of(admin)}, "asked@bank.test")
        assert r.status_code == 403 and r.json()["error"]["code"] == code, r.text
    # In their own team the other admin's invite is one of its own; the first team's link is untouched.
    mine = {**(await bearer(platform, other)), "X-Team-Id": team_of(other)}
    assert (await renew(platform, mine, "asked@bank.test")).status_code == 200
    assert (await accept(platform, first)).status_code == 200


async def test_a_body_naming_a_tenant_or_team_is_refused(platform: Platform) -> None:
    admin, h = await as_admin(platform)
    for body in (
        {"emails": ["x@bank.test"], "role": "viewer", "teamId": "team_other"},
        {"emails": ["x@bank.test"], "role": "viewer", "tenantId": admin.tenant_id},
        {"emails": ["x@bank.test"], "role": "owner"},
    ):
        r = await platform.public.post("/v1/settings/members/invite", headers=h, json=body)
        assert r.status_code == 400, body


async def test_member_writes_are_audited(platform: Platform) -> None:
    admin, h = await as_admin(platform)
    token = await invite_one(platform, h, "audited@bank.test")
    await platform.public.post(f"/v1/invites/{token}/accept", json={"name": "Aud Ited"})
    [row] = [m for m in await member_rows(platform, h) if m["email"] == "audited@bank.test"]
    await platform.public.post("/v1/settings/members/role", headers=h, json={"ids": [row["id"]], "role": "viewer"})
    await platform.public.post("/v1/settings/members/delete", headers=h, json={"ids": [row["id"]]})
    async with seed_tx(platform.engine, admin.tenant_id) as c:
        actions = (
            (
                await c.execute(
                    sa.select(audit_entries.c.action)
                    .where(audit_entries.c.target_id == row["id"])
                    .order_by(audit_entries.c.at)
                )
            )
            .scalars()
            .all()
        )
    assert list(actions) == ["member.invite", "member.accept", "member.role", "member.remove"]


async def test_the_member_list_never_shows_another_teams_or_tenants_people(platform: Platform) -> None:
    # A filter, a search, a facet or `ids` naming them each still answers the acting team's rows only.
    admin, h = await as_admin(platform)
    mine = await join(platform, admin, "viewer")
    other_team = await platform.person(roles=("viewer",), tenant_id=admin.tenant_id)
    other_tenant = await platform.person(roles=("viewer",))
    outside = {other_team.email, other_tenant.email}
    ids = [f"mem_{p.user_id}" for p in (mine, other_team, other_tenant)]
    found: list[str] = []
    for p in (other_team, other_tenant):
        async with seed_tx(platform.engine, p.tenant_id) as c:
            found += (await c.execute(sa.select(members.c.id).where(members.c.email == p.email))).scalars().all()
    assert len(found) == 2, found
    for params in ({}, {"role": "viewer"}, {"search": "@"}, {"ids": [*ids, *found]}):
        r = await platform.public.get("/v1/settings/members", headers=h, params=params)
        assert r.status_code == 200, r.text
        emails = {m["email"] for m in r.json()["data"]["data"]}
        assert emails and not emails & outside, (params, emails)
        assert r.json()["data"]["facets"]["role"].get("viewer", 0) == 1


async def test_member_pages_follow_one_another_with_no_row_twice(platform: Platform) -> None:
    # Every joined member shares one created_at, so only the id orders them between pages.
    admin, h = await as_admin(platform)
    for _ in range(4):
        await join(platform, admin, "builder")
    seen: list[str] = []
    for page in (1, 2, 3):
        r = await platform.public.get("/v1/settings/members", headers=h, params={"page": page, "pageSize": 2})
        assert r.status_code == 200, r.text
        seen += [m["id"] for m in r.json()["data"]["data"]]
    assert len(seen) == 5 == len(set(seen)), seen
    assert r.json()["data"]["pagination"]["total"] == 5


async def test_members_sort_by_team_name_then_by_key(platform: Platform) -> None:
    # `sortBy=teamId` is the team's name; the people of one team share it, so the key orders them in its direction.
    admin, h = await as_admin(platform)
    for _ in range(3):
        await join(platform, admin, "builder")
    for order in ("asc", "desc"):
        params = {"sortBy": "teamId", "sortOrder": order}
        r = await platform.public.get("/v1/settings/members", headers=h, params=params)
        assert r.status_code == 200, r.text
        joined = [m["id"] for m in r.json()["data"]["data"] if m["email"] != admin.email]
        assert joined == sorted(joined, reverse=order == "desc"), (order, joined)
