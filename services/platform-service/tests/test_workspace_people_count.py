"""What tools-service reads to tell a one-person workspace (R-ACCESS-4), by failure mode: the people count is not
served, or counts a person twice or another workspace's people, so a lone first user's looser tool waits for a review
nobody can give or a second person's arrival is missed; and the admin's opt-in is not a policy, so its read fails and
every workspace counts as opted in."""

from __future__ import annotations

from ops_platform.store.tables import members
from ops_service_kit.ids import new_id, now_iso

from .conftest import SignInRig, seed_tx
from .test_team_names import service

COUNT = "/v1/workspace/people-count"


async def _count(rig: SignInRig, tenant: str | None = None) -> int:
    r = await rig.public.get(COUNT, headers=service(["settings:view"], tenant or rig.tenant))
    assert r.status_code == 200, r.text
    return int(r.json()["data"]["count"])


async def test_the_people_count_rises_once_per_person_who_joins_and_only_in_their_workspace(signin: SignInRig) -> None:
    before = await _count(signin)
    assert before >= 1, "the rig's admin is a person of the workspace"
    email = f"{new_id('second').lower()}@{signin.zone}"
    user = await signin.person(email)
    assert await _count(signin) == before + 1
    # The same person in a second team is still one person.
    now = now_iso()
    async with seed_tx(signin.engine, signin.tenant) as c:
        await c.execute(
            members.insert().values(
                id=new_id("mem"), tenant_id=signin.tenant, team_id=signin.ops_team, user_id=user, email=email,
                role="viewer", status="active", created_at=now, updated_at=now,
            )
        )  # fmt: skip
    assert await _count(signin) == before + 1
    assert await _count(signin, new_id("ten")) == 0, "another workspace's people are not counted"
    bare = await signin.public.get(COUNT, headers=service([], signin.tenant))
    assert (bare.status_code, bare.json()["error"]["code"]) == (403, "scope_required"), bare.text


async def test_the_security_steps_opt_in_is_a_policy_that_starts_off(signin: SignInRig) -> None:
    r = await signin.public.get("/v1/policies/securityStepsAlways", headers=service(["settings:view"], signin.tenant))
    assert r.status_code == 200, r.text
    assert r.json()["data"]["value"] is False, r.json()["data"]
    on = await signin.public.put("/v1/policies/securityStepsAlways", json={"value": True}, headers=signin.admin)
    assert on.status_code == 200 and on.json()["data"]["value"] is True, on.text
