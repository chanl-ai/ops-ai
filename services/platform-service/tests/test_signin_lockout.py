"""Wrong passwords lock sign-in and step-up, and reset mail is capped, by failure mode: wrong passwords never
lock, or the right one signs in while locked (F1); step-up wrong passwords are not counted with sign-in ones (F2); two
wrong passwords at once count as one (F3); a reset request floods the inbox or answers differently once capped (F4); a
reset, the lock's time passing or a right password does not clear it (F5). The rig's limits are the defaults: five
wrong passwords in fifteen minutes lock for fifteen, and three reset links an hour."""

from __future__ import annotations

import asyncio
import hashlib
import re
import secrets
from dataclasses import replace

import httpx
import pytest
import sqlalchemy as sa

from ops_platform.api.app import create_public_app
from ops_platform.keys import dev_signer
from ops_platform.signin_options import Limits, SignInOptions
from ops_platform.store.roles import ensure_builtin_roles
from ops_platform.store.tables import audit_entries, signin_email_failures, signin_lockouts, tenants
from ops_service_kit.ids import new_id, now_iso
from ops_service_kit.settings import Settings

from .conftest import DEMO_PASSWORD, PUBLIC_URL, SignInRig, seed_tx

WRONG = "not the password at all"
NEW = "a long new password 2"


async def _sign_in(rig: SignInRig, email: str, password: str, *, address: str | None = None) -> httpx.Response:
    """A sign-in, from `address` when given: the rig's peer is a trusted proxy, so the forwarded address counts."""
    headers = {"X-Forwarded-For": address} if address else None
    return await rig.public.post("/v1/auth/sign-in", json={"email": email, "password": password}, headers=headers)


def _an_address() -> str:
    """A documentation-range address of this run's own: counts per address outlive a run in the test database."""
    return f"198.51.{secrets.randbelow(256)}.{secrets.randbelow(254) + 1}"


async def test_five_wrong_passwords_lock_even_the_right_one_out(signin: SignInRig) -> None:
    email = f"lock@{signin.zone}"
    await signin.person(email)
    codes = [(await _sign_in(signin, email, WRONG)).status_code for _ in range(5)]
    assert codes == [401, 401, 401, 401, 429], codes
    right = await _sign_in(signin, email, DEMO_PASSWORD)
    assert right.status_code == 429 and right.json()["error"]["code"] == "signin_locked", right.text
    assert 840 <= int(right.headers["Retry-After"]) <= 900
    assert "Try again in 15 minutes" in right.json()["error"]["message"]
    async with seed_tx(signin.engine, signin.tenant) as c:
        locks = (await c.execute(sa.select(sa.func.count()).where(audit_entries.c.action == "signin.locked"))).scalar()
    assert locks and locks >= 1


async def test_step_up_wrong_passwords_count_with_sign_in_ones(signin: SignInRig) -> None:
    email = f"step@{signin.zone}"
    await signin.person(email)
    auth = {"Authorization": f"Bearer {(await _sign_in(signin, email, DEMO_PASSWORD)).json()['data']['token']}"}
    for _ in range(3):
        assert (await _sign_in(signin, email, WRONG)).status_code == 401
    assert (await signin.public.post("/v1/auth/step-up", json={"password": WRONG}, headers=auth)).status_code == 401
    last = await signin.public.post("/v1/auth/step-up", json={"password": WRONG}, headers=auth)
    assert last.status_code == 429 and last.json()["error"]["code"] == "signin_locked", last.text
    right = await signin.public.post("/v1/auth/step-up", json={"password": DEMO_PASSWORD}, headers=auth)
    assert right.status_code == 429


async def test_wrong_passwords_at_once_each_count(signin: SignInRig) -> None:
    email = f"race@{signin.zone}"
    await signin.person(email)
    await asyncio.gather(*(_sign_in(signin, email, WRONG) for _ in range(5)))
    assert (await _sign_in(signin, email, DEMO_PASSWORD)).status_code == 429


async def test_wrong_passwords_at_once_for_an_unknown_address_each_count(signin: SignInRig) -> None:
    # F3 for the address count alone: an unknown address has no person count to lock it.
    email = f"nobody-race-{signin.zone.split('.')[0]}@{signin.zone}"
    await asyncio.gather(*(_sign_in(signin, email, WRONG) for _ in range(5)))
    assert (await _sign_in(signin, email, WRONG)).status_code == 429


async def test_reset_mail_is_capped_and_answered_the_same(signin: SignInRig) -> None:
    email = f"flood@{signin.zone}"
    await signin.person(email)
    replies = [
        (await signin.public.post("/v1/auth/password/forgot", json={"email": email})).status_code for _ in range(5)
    ]
    assert replies == [204] * 5
    assert len([m for m in signin.mail.sent.values() if m.to == (email,)]) == 3


async def test_a_reset_the_lock_ending_or_a_right_password_clears_it(signin: SignInRig) -> None:
    email = f"clear@{signin.zone}"
    await signin.person(email)
    # A right password before the limit starts the count again.
    for _ in range(4):
        await _sign_in(signin, email, WRONG)
    assert (await _sign_in(signin, email, DEMO_PASSWORD)).status_code == 200
    for _ in range(4):
        assert (await _sign_in(signin, email, WRONG)).status_code == 401
    assert (await _sign_in(signin, email, DEMO_PASSWORD)).status_code == 200
    # Locked, then the lock's time passes.
    for _ in range(5):
        await _sign_in(signin, email, WRONG)
    assert (await _sign_in(signin, email, DEMO_PASSWORD)).status_code == 429
    async with seed_tx(signin.engine, signin.tenant) as c:
        await c.execute(signin_lockouts.update().values(locked_until="2000-01-01T00:00:00.000Z"))
    async with signin.engine.begin() as c:
        await c.execute(signin_email_failures.update().values(locked_until="2000-01-01T00:00:00.000Z"))
    assert (await _sign_in(signin, email, DEMO_PASSWORD)).status_code == 200
    # Locked again, then a reset link sets a new password and ends the lock.
    for _ in range(5):
        await _sign_in(signin, email, WRONG)
    assert (await signin.public.post("/v1/auth/password/forgot", json={"email": email})).status_code == 204
    sent = [m for m in signin.mail.sent.values() if m.to == (email,)]
    token = re.search(r"/reset-password/(prt_[A-Za-z0-9_-]+)", sent[-1].body)
    assert token
    done = await signin.public.post("/v1/auth/password/reset", json={"token": token.group(1), "password": NEW})
    assert done.status_code == 204, done.text
    assert (await _sign_in(signin, email, NEW)).status_code == 200


async def test_an_unknown_email_is_answered_exactly_as_a_known_one(signin: SignInRig) -> None:
    # F6: an unknown address answered 401 forever while a known one locked, which told an attacker
    # which addresses have accounts. Both now get the same answers, wrong password after wrong password.
    known = f"known@{signin.zone}"
    await signin.person(known)
    unknown = f"nobody-{signin.zone.split('.')[0]}@{signin.zone}"
    seen: dict[str, list[tuple[int, str]]] = {}
    for email in (known, unknown):
        replies = [await _sign_in(signin, email, WRONG) for _ in range(6)]
        seen[email] = [(r.status_code, r.json()["error"]["code"]) for r in replies]
    assert seen[known] == seen[unknown], seen
    assert [code for code, _ in seen[unknown]] == [401, 401, 401, 401, 429, 429], seen


async def test_one_address_trying_many_emails_is_locked_whatever_email_it_names(signin: SignInRig) -> None:
    # F9: wrong passwords counted only per email let one address rotate emails, four guesses each, and never lock.
    # They also count per source address now, and a right password does not clear that count: an attacker holding
    # one account of their own would otherwise reset it between guesses.
    mine, other = f"addr-mine@{signin.zone}", f"addr-other@{signin.zone}"
    await signin.person(mine)
    await signin.person(other)
    here, elsewhere = _an_address(), _an_address()
    limit = Limits().address_max_failures
    guesses = [f"guess-{i // 4}@{signin.zone}" for i in range(limit)]
    codes = [(await _sign_in(signin, e, WRONG, address=here)).status_code for e in guesses[:-1]]
    assert codes == [401] * (limit - 1), codes
    assert (await _sign_in(signin, mine, DEMO_PASSWORD, address=here)).status_code == 200
    last = await _sign_in(signin, guesses[-1], WRONG, address=here)
    assert last.status_code == 429 and last.json()["error"]["code"] == "signin_locked", last.text
    refused = await _sign_in(signin, other, DEMO_PASSWORD, address=here)
    assert refused.status_code == 429 and refused.json()["error"]["code"] == "signin_locked", refused.text
    assert (await _sign_in(signin, other, DEMO_PASSWORD, address=elsewhere)).status_code == 200


def _direct(rig: SignInRig, peer: str) -> httpx.AsyncClient:
    """A caller reaching the service directly from `peer`, not through a trusted proxy"""
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=rig.app, client=(peer, 40000)), base_url=PUBLIC_URL)


async def test_a_direct_caller_naming_a_new_address_each_time_is_still_locked(signin: SignInRig) -> None:
    # F10: a forwarded address is taken from the trusted proxy only; a caller that reaches the service directly is
    # counted as the address it connects from, whatever forwarded header it writes.
    limit = Limits().address_max_failures
    async with _direct(signin, _an_address()) as direct:
        codes = [
            (
                await direct.post(
                    "/v1/auth/sign-in",
                    json={"email": f"rotate-{i // 4}@{signin.zone}", "password": WRONG},
                    headers={"X-Forwarded-For": _an_address()},
                )
            ).status_code
            for i in range(limit)
        ]
    assert codes == [401] * (limit - 1) + [429], codes


async def test_a_direct_caller_naming_someone_elses_address_does_not_lock_them(signin: SignInRig) -> None:
    # F11: a direct caller writing another person's address as its forwarded one is counted as itself, so that
    # person still signs in through the proxy from their own address.
    victim = f"victim@{signin.zone}"
    await signin.person(victim)
    theirs = _an_address()
    limit = Limits().address_max_failures
    async with _direct(signin, _an_address()) as direct:
        for i in range(limit):
            await direct.post(
                "/v1/auth/sign-in",
                json={"email": f"aimed-{i // 4}@{signin.zone}", "password": WRONG},
                headers={"X-Forwarded-For": theirs},
            )
    signed = await _sign_in(signin, victim, DEMO_PASSWORD, address=theirs)
    assert signed.status_code == 200, signed.text


async def test_the_table_keeps_no_address_and_no_plain_hash_of_one(signin: SignInRig) -> None:
    # F7: the per-address count is keyed with the service's secret, so the table cannot confirm an address.
    email = f"keyed@{signin.zone}"
    await _sign_in(signin, email, WRONG)
    async with signin.engine.connect() as c:
        keys = [r[0] for r in (await c.execute(sa.select(signin_email_failures.c.email_hash))).all()]
    assert keys and email not in keys and hashlib.sha256(email.encode()).hexdigest() not in keys, keys


async def test_a_count_from_before_the_window_starts_again(signin: SignInRig) -> None:
    # F8: wrong passwords spread past the fifteen-minute window add up to a lock.
    email = f"window@{signin.zone}"
    await signin.person(email)
    for _ in range(4):
        assert (await _sign_in(signin, email, WRONG)).status_code == 401
    async with seed_tx(signin.engine, signin.tenant) as c:
        await c.execute(signin_lockouts.update().values(first_failed_at="2000-01-01T00:00:00.000Z"))
    async with signin.engine.begin() as c:
        await c.execute(signin_email_failures.update().values(first_failed_at="2000-01-01T00:00:00.000Z"))
    codes = [(await _sign_in(signin, email, WRONG)).status_code for _ in range(5)]
    assert codes == [401, 401, 401, 401, 429], codes


async def test_one_address_in_two_workspaces_has_one_count(signin: SignInRig) -> None:
    # F9: sign-in names no workspace, so an address two workspaces hold is refused, and counted once per attempt
    # in one count for the address, not once per workspace; no person is locked, so nothing is audited.
    email = f"twice@{signin.zone}"
    other = new_id("ten")
    async with seed_tx(signin.engine, other) as c:
        await c.execute(
            tenants.insert().values(id=other, name=other, status="active", allowed_domains=[], created_at=now_iso())
        )
        await ensure_builtin_roles(c, other, at=now_iso())
    people = [await signin.person(email), await signin.person(email, tenant=other)]
    f = signin_email_failures.c
    async with signin.engine.connect() as c:
        before = set((await c.execute(sa.select(f.email_hash))).scalars())
    codes = [(await _sign_in(signin, email, DEMO_PASSWORD)).status_code for _ in range(5)]
    assert codes == [401, 401, 401, 401, 429], codes
    async with signin.engine.connect() as c:
        added = (await c.execute(sa.select(f.locked_until).where(f.email_hash.not_in(before)))).scalars().all()
    held = audited = 0
    for tenant in (signin.tenant, other):
        async with seed_tx(signin.engine, tenant) as c:
            held += (
                await c.execute(sa.select(sa.func.count()).where(signin_lockouts.c.user_id.in_(people)))
            ).scalar_one()
            audited += (
                await c.execute(sa.select(sa.func.count()).where(audit_entries.c.target_id.in_(people)))
            ).scalar_one()
    # The email's one row is locked; the rig's source address has a row of its own, counted but under its limit.
    locked = [at for at in added if at]
    assert len(locked) == 1 and locked[0] > now_iso() and len(added) <= 2, added
    assert (held, audited) == (0, 0)


async def test_a_lock_writes_one_audit_entry_naming_the_person(signin: SignInRig) -> None:
    # F10: a lock goes unrecorded, or is recorded once per wrong password after it.
    email = f"audited@{signin.zone}"
    user = await signin.person(email)
    codes = [(await _sign_in(signin, email, WRONG)).status_code for _ in range(7)]
    assert codes == [401, 401, 401, 401, 429, 429, 429], codes
    a = audit_entries.c
    q = sa.select(a.tenant_id, a.team_id, a.actor, a.target_kind, a.detail).where(
        a.action == "signin.locked", a.target_id == user
    )
    async with seed_tx(signin.engine, signin.tenant) as c:
        found = (await c.execute(q)).all()
    assert len(found) == 1, found
    tenant, team, actor, kind, detail = found[0]
    assert (tenant, team, actor, kind) == (signin.tenant, None, user, "user")
    assert sorted(detail) == ["failures", "until"] and detail["failures"] == 5, detail


async def test_an_install_can_turn_the_address_count_off(signin: SignInRig) -> None:
    # F12: an install whose proxy cannot pass the caller's address on sets the per-address limit to 0, and one
    # address then guesses across emails like any other caller of a shared address: held per email only.
    limits = SignInOptions.from_settings(Settings(signin_address_max_failures=0)).limits
    app = create_public_app(
        signin.store, dev_signer(), demo_password=DEMO_PASSWORD, audiences=["platform"],
        signin=replace(signin.options, limits=limits),
    )  # fmt: skip
    here = _an_address()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=PUBLIC_URL) as off:
        codes = [
            (
                await off.post(
                    "/v1/auth/sign-in",
                    json={"email": f"off-{i // 4}@{signin.zone}", "password": WRONG},
                    headers={"X-Forwarded-For": here},
                )
            ).status_code
            for i in range(Limits().address_max_failures + 4)
        ]
    assert set(codes) == {401}, codes


async def test_an_old_count_is_removed_once_its_window_and_lock_have_passed(signin: SignInRig) -> None:
    # F13: counts kept per source address are never cleared by a right password, so ones past their window and
    # lock are removed as later wrong passwords are counted, or the table only grows.
    stale, lapsed = secrets.token_hex(32), secrets.token_hex(32)
    old = "2000-01-01T00:00:00.000Z"
    async with signin.engine.begin() as c:
        await c.execute(
            signin_email_failures.insert(),
            [
                {"email_hash": stale, "failures": 3, "first_failed_at": old, "locked_until": None},
                {"email_hash": lapsed, "failures": 0, "first_failed_at": old, "locked_until": old},
            ],
        )
    await _sign_in(signin, f"sweep@{signin.zone}", WRONG, address=_an_address())
    async with signin.engine.connect() as c:
        q = sa.select(sa.func.count()).where(signin_email_failures.c.email_hash.in_([stale, lapsed]))
        left = (await c.execute(q)).scalar()
    assert left == 0


@pytest.mark.parametrize(("named", "dev"), [({"OPS_ENVIRONMENT": "dev"}, True), ({}, False)])
def test_only_an_install_that_says_it_is_dev_leaves_local_callers_uncounted(
    monkeypatch: pytest.MonkeyPatch, named: dict[str, str], dev: bool
) -> None:
    # F14: the environment defaults to dev, so an install that leaves it unset would skip counting a local caller.
    monkeypatch.delenv("OPS_ENVIRONMENT", raising=False)
    for k, v in named.items():
        monkeypatch.setenv(k, v)
    assert SignInOptions.from_settings(Settings()).dev is dev
