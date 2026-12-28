"""Wrong-password counts on PostgreSQL and SQL Server, through the store: five at once for one person, or for one
address, count five and lock once (F3). The address count runs in install scope with no tenant, and both are an
insert of the row at zero then one counting UPDATE, which each database must keep exact under concurrency. And
`/v1/me`'s reads (outer joins, an embedded owner read, a null-ordered team list) answering the same on each. And an
invite renewed, or its role changed, while its link is opened, which each database must settle one way: the member
row's lock and what the accept names decide it. And several members changed at once, whose rows every change must lock
in one order."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import pytest
import sqlalchemy as sa

from ops_access import ANY_TEAM
from ops_platform.store.identity import Client, IdentityStore
from ops_platform.store.me import MeStore, MyTeam
from ops_platform.store.members import Actor, TeamStore
from ops_platform.store.roles import RoleStore, ensure_builtin_roles, mirror_membership
from ops_platform.store.signin import SignInStore
from ops_platform.store.signin_secrets import SignInSecretStore
from ops_platform.store.tables import (
    members,
    role_assignments,
    signin_email_failures,
    signin_grants,
    signin_group_rules,
    signin_providers,
    signin_secrets,
    teams,
    tenants,
    users,
)
from ops_platform.store.tenancy import SIGNIN_LOCKOUT, TenantDb
from ops_service_kit.credentials import credential_store
from ops_service_kit.ids import new_id, now_iso
from ops_service_kit.settings import Settings
from ops_store.dialect import claim, locked
from ops_store.testing import lock_awaited

from .conftest import Person, Platform, seed_tx
from .test_members import accept, as_admin, invite_one, member_rows, renew, team_of

WINDOW, UNTIL = "2000-01-01T00:00:00.000Z", "2999-01-01T00:00:00.000Z"


@pytest.fixture
async def store(store_url: str) -> AsyncIterator[SignInStore]:
    s = SignInStore(TenantDb.open(store_url))
    yield s
    await s.engine.dispose()


async def test_five_wrong_passwords_at_once_for_a_person_lock_once(store: SignInStore) -> None:
    tenant, user, now = new_id("ten"), new_id("usr"), now_iso()
    async with store.tenant_tx(tenant) as c:
        await c.execute(
            tenants.insert().values(id=tenant, name=tenant, status="active", allowed_domains=[], created_at=now)
        )
        await c.execute(
            users.insert().values(
                id=user, tenant_id=tenant, email=f"{user}@bank.test", name="Ana", status="active", created_at=now
            )
        )
    locked = await asyncio.gather(
        *(
            store.count_failure(
                tenant,
                user,
                at=now_iso(),
                request_id=new_id("req"),
                window_start=WINDOW,
                max_failures=5,
                lock_until=UNTIL,
            )
            for _ in range(5)
        )
    )
    assert sorted(locked) == [False, False, False, False, True], locked
    assert await store.locked_until(tenant, user, now=now_iso()) == UNTIL


async def test_five_wrong_passwords_at_once_for_an_address_lock_once(store: SignInStore) -> None:
    address = new_id("hash")
    locked = await asyncio.gather(
        *(
            store.count_email_failure(address, at=now_iso(), window_start=WINDOW, max_failures=5, lock_until=UNTIL)
            for _ in range(5)
        )
    )
    assert sorted(locked) == [False, False, False, False, True], locked
    assert await store.email_locked_until(address, now=now_iso()) == UNTIL
    await store.clear_email_failures(address)
    assert await store.email_locked_until(address, now=now_iso()) is None


async def test_two_counts_restarting_old_rows_at_once_both_count(store: SignInStore) -> None:
    # A count that starts a window removes old rows in its own transaction; one held by another count restarting it
    # at the same moment is skipped, not waited on, or the two wait on each other and one sign-in fails uncounted.
    t, old, start = signin_email_failures, "1999-01-01T00:00:00.000Z", WINDOW
    held, mine = new_id("hash"), new_id("hash")
    async with store.install_tx(SIGNIN_LOCKOUT, tables=(t,)) as c:
        await c.execute(
            t.insert(),
            [{"email_hash": k, "failures": 3, "first_failed_at": old, "locked_until": None} for k in (held, mine)],
        )
    async with store.install_tx(SIGNIN_LOCKOUT, tables=(t,)) as other:
        await other.execute(t.update().where(t.c.email_hash == held).values(failures=1, first_failed_at=now_iso()))
        counted = store.count_email_failure(mine, at=now_iso(), window_start=start, max_failures=5, lock_until=UNTIL)
        assert await asyncio.wait_for(counted, 10) is False
    async with store.install_tx(SIGNIN_LOCKOUT, tables=(t,)) as c:
        rows = dict(
            (await c.execute(sa.select(t.c.email_hash, t.c.failures).where(t.c.email_hash.in_([held, mine])))).all()
        )
    assert rows == {held: 1, mine: 1}, rows
    await store.clear_email_failures(held)
    await store.clear_email_failures(mine)


async def test_me_reads_the_same_on_each_database(store_url: str) -> None:
    db = MeStore(TenantDb.open(store_url))
    tenant, user, mine, other, now = new_id("ten"), new_id("usr"), new_id("team"), new_id("team"), now_iso()
    try:
        async with db.tenant_tx(tenant) as c:
            await c.execute(
                tenants.insert().values(id=tenant, name="Harbor", status="active", allowed_domains=[], created_at=now)
            )
            await ensure_builtin_roles(c, tenant, at=now)
            await c.execute(
                users.insert().values(
                    id=user, tenant_id=tenant, email=f"{user}@bank.test", name="Ana", status="active", created_at=now
                )
            )
            for team in (mine, other):
                await c.execute(
                    teams.insert().values(
                        id=team, tenant_id=tenant, name=team, owner_groups=[], scope="owned", created_at=now
                    )
                )
            await c.execute(
                members.insert().values(
                    id=new_id("mem"), tenant_id=tenant, team_id=mine, user_id=user, email=f"{user}@bank.test",
                    role="builder", status="active", created_at=now, updated_at=now,
                )
            )  # fmt: skip
            for role in ("admin", "owner"):
                await c.execute(
                    role_assignments.insert().values(
                        id=new_id("ras"), tenant_id=tenant, subject_kind="person", subject_id=user, role_id=role,
                        team_id=ANY_TEAM, granted_by="test", reason="test", source="grant", created_at=now,
                    )
                )  # fmt: skip
        found = await db.read(tenant, user)
        assert found is not None
        assert (found.user.email, found.tenant_name, found.workspace.owner) == (f"{user}@bank.test", "Harbor", user)
        assert found.member_teams == [MyTeam(mine, mine, "builder")]
        assert found.other_teams == [MyTeam(other, other, None)]
        assert {a.role_id for a in found.holdings.assignments} == {"admin", "owner"}
        assert "admin" in found.grids and found.policies
        assert await db.read(tenant, new_id("usr")) is None
    finally:
        await db.engine.dispose()


async def test_a_provider_delete_takes_its_group_rules_and_grants(store: SignInStore) -> None:
    """A grant that names a group rule goes with its provider. SQL Server holds the rule key as NO ACTION (two cascade
    paths reach signin_grants), so this is the delete that would be refused there if the order were wrong."""
    tenant, user, team, member, provider, rule, now = (
        new_id("ten"), new_id("usr"), new_id("team"), new_id("mem"), new_id("sp"), new_id("sgr"), now_iso(),
    )  # fmt: skip
    async with store.tenant_tx(tenant) as c:
        await c.execute(
            tenants.insert().values(id=tenant, name=tenant, status="active", allowed_domains=[], created_at=now)
        )
        await c.execute(
            users.insert().values(
                id=user, tenant_id=tenant, email=f"{user}@bank.test", name="Ana", status="active", created_at=now
            )
        )
        await c.execute(
            teams.insert().values(id=team, tenant_id=tenant, name=team, owner_groups=[], scope="owned", created_at=now)
        )
        await c.execute(
            members.insert().values(
                id=member, tenant_id=tenant, team_id=team, user_id=user, email=f"{user}@bank.test", role="builder",
                status="active", created_at=now, updated_at=now,
            )
        )  # fmt: skip
        await c.execute(
            signin_providers.insert().values(
                id=provider, tenant_id=tenant, kind="saml", label="Okta", enabled=True, config={}, created_at=now,
                updated_at=now,
            )
        )  # fmt: skip
        await c.execute(
            signin_group_rules.insert().values(
                id=rule, tenant_id=tenant, provider_id=provider, group_value="ops", team_id=team, role="builder",
                created_at=now, created_by=user,
            )
        )  # fmt: skip
        await c.execute(
            signin_grants.insert().values(
                id=new_id("sgt"), tenant_id=tenant, member_id=member, provider_id=provider, rule_id=rule, why="group",
                granted_at=now,
            )
        )  # fmt: skip
    deleted = await store.delete_provider(tenant, provider, actor=user, at=now, request_id=new_id("req"))
    async with store.tenant_tx(tenant) as c:
        left = [
            (await c.execute(sa.select(sa.func.count()).select_from(t))).scalar_one()
            for t in (signin_providers, signin_group_rules, signin_grants)
        ]
    assert (deleted, left) == (True, [0, 0, 0])


async def test_install_rows_and_deletes_that_return_a_row_on_each_database(store: SignInStore) -> None:
    """The assistant registry and address counts, read and written with no tenant, and the two deletes that read back
    what they removed (a given role, a sign-in secret), which SQL Server writes as OUTPUT."""
    identity, roles = IdentityStore(store), RoleStore(store)
    secrets = SignInSecretStore(store, credential_store(Settings()))
    tenant, user, team, client, now = new_id("ten"), new_id("usr"), new_id("team"), new_id("cli"), now_iso()
    await identity.register_client(
        Client(client, "Desk", ["https://desk.test/cb"], None, None), at=now, stale_before=WINDOW
    )
    found = await identity.client(client)
    assert found is not None
    assert (found.name, found.redirect_uris, found.consented_at) == ("Desk", ["https://desk.test/cb"], None)
    address = new_id("ip")
    counts = [(await identity.count_address("token", address, at=now, window_start=WINDOW))[0] for _ in range(2)]
    assert counts == [1, 2]
    assert await identity.clients_of_tenant(tenant) == 0
    async with store.tenant_tx(tenant) as c:
        await c.execute(
            tenants.insert().values(id=tenant, name=tenant, status="active", allowed_domains=[], created_at=now)
        )
        await ensure_builtin_roles(c, tenant, at=now)
        await c.execute(
            teams.insert().values(id=team, tenant_id=tenant, name=team, owner_groups=[], scope="owned", created_at=now)
        )
        await c.execute(
            signin_secrets.insert().values(
                tenant_id=tenant, name="okta", ciphertext="sealed", version=1, created_by=user, created_at=now
            )
        )
    grant = await roles.grant(tenant, user, "builder", team, by=user, request_id=new_id("req"))
    assert await roles.ungrant(tenant, grant, by=user, request_id=new_id("req")) is True
    assert await roles.ungrant(tenant, grant, by=user, request_id=new_id("req")) is False
    assert await secrets.delete(tenant, "okta", by=user, request_id=new_id("req")) is True
    assert await secrets.delete(tenant, "okta", by=user, request_id=new_id("req")) is False


async def set_expired(platform: Platform, tenant: str, email: str) -> None:
    async with seed_tx(platform.engine, tenant) as c:
        await c.execute(
            members.update().where(members.c.email == email).values(invite_expires_at="2020-01-01T00:00:00.000Z")
        )


@pytest.mark.parametrize("expired", [False, True], ids=["pending", "expired"])
async def test_inviting_again_with_renew_gives_a_fresh_link_with_the_new_role_and_ends_the_old_one(
    platform: Platform, expired: bool
) -> None:
    admin, h = await as_admin(platform)
    email = f"again.{expired}@bank.test".lower()
    old = await invite_one(platform, h, email, role="admin")
    if expired:
        await set_expired(platform, admin.tenant_id, email)
    r = await renew(platform, h, email)
    assert r.status_code == 200 and r.json()["data"]["skipped"] == [], r.text
    fresh = r.json()["data"]["invites"][0]["token"]
    gone = await accept(platform, old)
    assert gone.status_code == 404, gone.text
    joined = await accept(platform, fresh)
    assert joined.status_code == 200, joined.text
    assert joined.json()["data"]["principal"]["roles"] == {team_of(admin): "viewer"}
    # A member is never invited again, whoever asks for it.
    assert [s["reason"] for s in (await renew(platform, h, email)).json()["data"]["skipped"]] == ["already_member"]


async def test_a_link_opened_while_its_invite_is_renewed_does_not_let_in(
    platform: Platform, monkeypatch: pytest.MonkeyPatch
) -> None:
    _admin, h = await as_admin(platform)
    old = await invite_one(platform, h, "race@bank.test", role="admin")
    real, fresh = TeamStore.accept, list[str]()

    async def renewed_first(self: TeamStore, *args: Any, **kwargs: Any) -> str | None:
        # The link was read and found good; the admin's renewal lands before the accept writes.
        if not fresh:
            fresh.append((await renew(platform, h, "race@bank.test")).json()["data"]["invites"][0]["token"])
        return await real(self, *args, **kwargs)

    monkeypatch.setattr(TeamStore, "accept", renewed_first)
    late = await accept(platform, old)
    assert late.status_code == 409, late.text
    [row] = [m for m in await member_rows(platform, h) if m["email"] == "race@bank.test"]
    assert (row["status"], row["role"]) == ("invited", "viewer"), row
    assert (await accept(platform, fresh[0])).status_code == 200


async def test_a_renewal_while_the_person_accepts_leaves_them_a_member(
    platform: Platform, monkeypatch: pytest.MonkeyPatch
) -> None:
    _admin, h = await as_admin(platform)
    token = await invite_one(platform, h, "midway@bank.test")
    accepting, go = asyncio.Event(), asyncio.Event()

    async def held(*args: Any, **kwargs: Any) -> None:
        accepting.set()
        await go.wait()
        await mirror_membership(*args, **kwargs)

    # The accept has written the member row and not yet committed.
    monkeypatch.setattr("ops_platform.store.members.mirror_membership", held)
    joining = asyncio.create_task(accept(platform, token))
    await asyncio.wait_for(accepting.wait(), 10)
    renewing = asyncio.create_task(renew(platform, h, "midway@bank.test"))
    await lock_awaited(platform.engine, "members", by=renewing)
    go.set()
    joined, r = await joining, await renewing
    assert joined.status_code == 200, joined.text
    assert [s["reason"] for s in r.json()["data"]["skipped"]] == ["already_member"], r.text
    [row] = [m for m in await member_rows(platform, h) if m["email"] == "midway@bank.test"]
    assert row["status"] == "active", row


async def member_id_of(platform: Platform, h: dict[str, str], email: str) -> str:
    return next(m["id"] for m in await member_rows(platform, h) if m["email"] == email)


async def rights_of(platform: Platform, admin: Person, email: str) -> list[str]:
    """The roles the person's rights come from in the admin's team, which the members list does not show."""
    async with seed_tx(platform.engine, admin.tenant_id) as c:
        person = sa.select(users.c.id).where(users.c.email == email).scalar_subquery()
        given = sa.select(role_assignments.c.role_id).where(
            role_assignments.c.subject_id == person, role_assignments.c.team_id == team_of(admin)
        )
        return [str(r).rsplit(":", 1)[-1] for r in (await c.execute(given)).scalars()]


async def test_a_role_changed_while_the_link_is_opened_is_the_role_the_person_joins_with(
    platform: Platform, monkeypatch: pytest.MonkeyPatch
) -> None:
    admin, h = await as_admin(platform)
    email = "changed@bank.test"
    token = await invite_one(platform, h, email, role="admin")
    body = {"ids": [await member_id_of(platform, h, email)], "role": "viewer"}
    real = TeamStore.accept

    async def changed_first(self: TeamStore, *args: Any, **kwargs: Any) -> str | None:
        # The invite was read with its first role; the admin's change lands before the accept writes.
        changed = await platform.public.post("/v1/settings/members/role", headers=h, json=body)
        assert changed.json()["data"]["updated"] == body["ids"], changed.text
        return await real(self, *args, **kwargs)

    monkeypatch.setattr(TeamStore, "accept", changed_first)
    joined = await accept(platform, token)
    assert joined.status_code == 200, joined.text
    [row] = [m for m in await member_rows(platform, h) if m["email"] == email]
    assert (row["status"], row["role"]) == ("active", "viewer"), row
    assert await rights_of(platform, admin, email) == ["viewer"]


@pytest.mark.parametrize(("route", "left"), [("role", ["viewer"]), ("delete", [])])
async def test_a_role_change_or_removal_while_the_person_accepts_applies_to_the_member_they_become(
    platform: Platform, monkeypatch: pytest.MonkeyPatch, route: str, left: list[str]
) -> None:
    admin, h = await as_admin(platform)
    email = f"meanwhile.{route}@bank.test"
    token = await invite_one(platform, h, email, role="admin")
    body = {"ids": [await member_id_of(platform, h, email)]} | ({"role": "viewer"} if route == "role" else {})
    accepting, go = asyncio.Event(), asyncio.Event()

    async def held(*args: Any, **kwargs: Any) -> None:
        if not accepting.is_set():
            accepting.set()
            await go.wait()
        await mirror_membership(*args, **kwargs)

    monkeypatch.setattr("ops_platform.store.members.mirror_membership", held)
    joining = asyncio.create_task(accept(platform, token))
    await asyncio.wait_for(accepting.wait(), 10)
    changing = asyncio.create_task(platform.public.post(f"/v1/settings/members/{route}", headers=h, json=body))
    await lock_awaited(platform.engine, "members", by=changing)
    go.set()
    await joining
    changed = await changing
    assert changed.json()["data"]["updated"] == body["ids"], changed.text
    assert await rights_of(platform, admin, email) == left


async def add_invited(platform: Platform, admin: Person, emails: list[str]) -> list[str]:
    """People invited to the admin's team as viewers, one per email: their member ids, which sort as `emails` do not."""
    ids, now = sorted(new_id("mem") for _ in emails), now_iso()
    async with seed_tx(platform.engine, admin.tenant_id) as c:
        for member_id, email in zip(ids, emails, strict=True):
            await c.execute(
                members.insert().values(
                    id=member_id, tenant_id=admin.tenant_id, team_id=team_of(admin), email=email, role="viewer",
                    status="invited", invite_expires_at=UNTIL, created_at=now, updated_at=now,
                )
            )  # fmt: skip
    return ids


@pytest.mark.parametrize("change", ["invite", "reinvite", "role", "remove"])
async def test_every_change_of_several_members_locks_them_in_one_order(
    platform: Platform, store_url: str, change: str
) -> None:
    admin, _h = await as_admin(platform)
    emails = ["c@bank.test", "b@bank.test", "a@bank.test"]
    low, middle, high = ids = await add_invited(platform, admin, emails)
    db, at = TeamStore(TenantDb.open(store_url)), now_iso()
    actor, sent = Actor(admin.tenant_id, team_of(admin), admin.user_id, new_id("req")), [high, middle, low]
    made = {
        "invite": lambda: db.invite(
            actor, invites={e: new_id("h") for e in emails}, role="viewer", expires_at=UNTIL, at=at, renew=True
        ),
        "reinvite": lambda: db.reinvite(actor, sent, tokens={}, expires_at=UNTIL, at=at),
        "role": lambda: db.set_role(actor, sent, "builder", at=at),
        "remove": lambda: db.remove(actor, sent, at=at),
    }[change]
    async with seed_tx(platform.engine, admin.tenant_id) as holding:
        await holding.execute(locked(sa.select(members.c.id).where(members.c.id == middle), members))
        changing = asyncio.create_task(made())
        await lock_awaited(platform.engine, "members", by=changing)
        async with seed_tx(platform.engine, admin.tenant_id) as looking:
            q = sa.select(members.c.id).where(members.c.id.in_(ids)).order_by(members.c.id)
            free = [str(i) for i in (await looking.execute(claim(q, members))).scalars()]
    await changing
    await db.engine.dispose()
    assert free == [high], "the change holds the first by id, waits for the middle one and has not touched the last"
