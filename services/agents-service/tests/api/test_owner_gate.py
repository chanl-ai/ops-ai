"""The team policy "Require an owner to publish", by failure mode: an agent with no owner published while the policy
is on (at the check, the request, or an approval after its owner was cleared), an outage that publishes unchecked or
refuses every team's request, and the platform's own change to an agent stopped by a policy meant for people's
publishes."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from ops_agents.api.agent_registry import seed_agent_version
from ops_agents.store.tenancy import tenant_scope
from ops_service_kit.http import Json

from .test_agent_governance import (
    ADMIN,
    BEA,
    OTHER_TEAM,
    TEAM,
    TENANT,
    Rig,
    _ok,  # pyright: ignore[reportPrivateUsage]
    person,
    rig,
)

# A second admin, who decides what the first asked for; here acting in another of their teams.
REVIEWER = person("kim@harborpine.example", "admin")
REVIEWER_ELSEWHERE = person("kim@harborpine.example", "admin", acting=OTHER_TEAM)
EVERY_CHANGE_WAITS, NOTHING_WAITS = {TEAM: {"agents": "always"}}, {TEAM: {"agents": "never"}}


async def ask(r: Rig, agent_id: str, version: int = 1) -> httpx.Response:
    body = {"version": version, "note": "go"}
    return await r.client.post(f"/v1/agents/{agent_id}/publish-requests", json=body, headers=ADMIN)


async def approve(r: Rig, review_id: str, headers: dict[str, str] = REVIEWER) -> httpx.Response:
    return await r.client.post(
        f"/v1/publish-requests/{review_id}/decision", json={"decision": "approved"}, headers=headers
    )


async def check(r: Rig, agent_id: str) -> Any:
    return _ok(await r.client.get(f"/v1/agents/{agent_id}/publish-check", params={"version": 1}, headers=ADMIN))


async def live(r: Rig, agent_id: str) -> int | None:
    return _ok(await r.client.get(f"/v1/agents/{agent_id}", headers=ADMIN))["publishedVersion"]


def refusal(reply: httpx.Response) -> tuple[int, str, list[str]]:
    error = reply.json()["error"]
    return reply.status_code, error["code"], [p["kind"] for p in error.get("details", {}).get("problems", [])]


async def test_an_agent_with_no_owner_in_its_team_is_refused_at_check_request_and_approval_while_the_policy_is_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with rig(monkeypatch) as r:
        r.platform.policies = {"ownerRequired": {TEAM: True}, "publishReview": EVERY_CHANGE_WAITS}
        owned = await r.agent()
        waiting = _ok(await ask(r, owned), 201)
        assert waiting["status"] == "pending", waiting
        _ok(await r.set(owned, {"owner": None}))  # cleared after the request was made
        # The reviewer acts in another of their teams, where the policy is off: the agent's team decides.
        refused = await approve(r, waiting["id"], REVIEWER_ELSEWHERE)
        assert refusal(refused) == (422, "cannot_publish", ["owner_missing"]), refused.text
        pending = _ok(await r.client.get(f"/v1/publish-requests/{waiting['id']}", headers=REVIEWER))
        assert (pending["status"], await live(r, owned)) == ("pending", None), "a refused approval published"

        unowned = await r.agent(name="Date Checker")
        _ok(await r.set(unowned, {"owner": None}))
        checked = await check(r, unowned)
        assert (checked["canRequest"], [p["kind"] for p in checked["problems"]]) == (False, ["owner_missing"]), checked
        assert refusal(await ask(r, unowned)) == (422, "cannot_publish", ["owner_missing"])

        # An owner the live people read no longer returns, though the agent still names them.
        _ok(await r.set(unowned, {"owner": BEA}))
        assert (await check(r, unowned))["canRequest"] is True
        del r.platform.members[TEAM][BEA]
        checked = await check(r, unowned)
        assert (checked["canRequest"], [p["kind"] for p in checked["problems"]]) == (False, ["owner_left"]), checked
        assert refusal(await ask(r, unowned)) == (422, "cannot_publish", ["owner_left"])

        # On for another team only is off for this agent, whichever team the reviewer acts in.
        r.platform.policies["ownerRequired"] = {OTHER_TEAM: True}
        assert (await check(r, unowned))["canRequest"] is True
        _ok(await approve(r, waiting["id"], REVIEWER_ELSEWHERE))
        assert await live(r, owned) == 1


async def test_a_publish_waits_for_a_reviewer_while_the_owner_rule_cannot_be_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def held(agent_id: str, unread: list[str]) -> list[str]:
        """The agent is held, never refused or published, on the `unread` problems; answers the problems' messages."""
        checked = await check(r, agent_id)
        assert (checked["canRequest"], [p["kind"] for p in checked["problems"]]) == (True, unread), checked
        assert [b["level"] for b in checked["blockers"]] == ["warning"] * len(unread), checked
        # The dialog asks the preview before anyone presses Publish: it must not promise a publish that will wait.
        told = _ok(await r.client.get(f"/v1/agents/{agent_id}/publish-preview", params={"version": 1}, headers=ADMIN))
        assert (told["reviewRequired"], told["reviewReason"]) == (True, "policy_unread"), told
        waiting = _ok(await ask(r, agent_id), 201)
        assert (waiting["status"], waiting["agentPublish"]["reviewReason"]) == ("pending", "policy_unread"), waiting
        refused = await approve(r, waiting["id"])
        assert refusal(refused) == (422, "cannot_publish", unread), refused.text
        assert await live(r, agent_id) is None, "an approval went through on a rule nobody could read"
        return [p["message"] for p in checked["problems"]]

    async with rig(monkeypatch) as r:
        first, second = await r.agent(), await r.agent(name="Date Checker")
        r.platform.policies = {"ownerRequired": {TEAM: False}, "publishReview": NOTHING_WAITS}
        r.platform.unread = {"ownerRequired", "evalsRequired", "publishReview"}
        await held(first, ["eval_setting_unread", "owner_setting_unread"])

        # The rule is read and on, and nothing else asks for a review; who is in the team is what cannot be read.
        r.platform.policies["ownerRequired"], r.platform.unread = {TEAM: True}, set()
        r.platform.people_unread = True
        (message,) = await held(second, ["owner_unread"])
        assert "place in the team" in message, message


async def test_the_platforms_own_change_to_an_agent_with_no_owner_still_publishes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def reworded(spec: Json) -> Json:
        return {**spec, "role": f"{spec['role']} again"}

    async with rig(monkeypatch) as r:
        r.platform.policies = {"ownerRequired": {TEAM: False}, "publishReview": NOTHING_WAITS}
        aid = await r.agent()
        _ok(await ask(r, aid), 201)
        assert await live(r, aid) == 1
        _ok(await r.set(aid, {"owner": None}))
        r.platform.policies["ownerRequired"] = {TEAM: True}

        with tenant_scope(TENANT):
            await seed_agent_version(r.runtime, aid, reworded, "Seed updated")
        assert await live(r, aid) == 2, "a seed change published at once was held to the owner policy"

        r.platform.policies["publishReview"] = EVERY_CHANGE_WAITS
        with tenant_scope(TENANT):
            await seed_agent_version(r.runtime, aid, reworded, "Seed updated")
        queue = _ok(
            await r.client.get("/reviews", params={"view": "open", "page": 1, "pageSize": 50}, headers=REVIEWER)
        )
        (request,) = [q for q in queue["data"] if q["kind"] == "agent_publish"]
        _ok(await approve(r, request["id"]))
        assert await live(r, aid) == 3, "a seed change approved by a reviewer was held to the owner policy"
