"""The Workspace app's tools run for an agent's call (draft_agent, invite_people), by failure mode: a call with no
person behind it runs on the calling service's rights, a person's call carries cells their role does not give them,
the person's proof is sent to a service other than the one it was minted for, and a tool asks for a right its service
may not carry. The owning services are faked at the HTTP edge; the runner and the platform tools list are the real
ones."""

from __future__ import annotations

import json
from typing import Any

import httpx

from ops_access.catalogue import Grant, encode_grid
from ops_identity import ActingForPerson, ActingForTokens, dev_service_signer
from ops_policy import verify
from ops_service_kit.settings import Settings
from ops_tools.mcp_tools import INVITE_LINK, OPERATIONS, PROMPTS, RUN_WORKFLOW, PlatformTools
from ops_tools.tools import LocalToolRunner, ToolCaller

TENANT, TEAM = "ten_ws", "team_lending"


def person(role: str, cells: list[Grant], team: str = TEAM) -> ActingForPerson:
    return ActingForPerson(
        sub="usr_ana",
        email="ana@bank.test",
        name="Ana",
        team_id=team,
        access={"roles": {team: role}, "access": {team: [role]}, "grids": {role: encode_grid(cells)}},
    )


def caller(acting: ActingForPerson | None) -> ToolCaller:
    return ToolCaller(tenant_id=TENANT, team_id=TEAM, sub="service:agents", kind="service", acting_for=acting)


class Upstream:
    def __init__(self, data: dict[str, Any] | None = None) -> None:
        self.sent: list[httpx.Request] = []
        self.data = data or {"id": "made"}

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.sent.append(request)
        return httpx.Response(200, json={"success": True, "data": self.data})


def runner(up: Upstream) -> LocalToolRunner:
    signer = dev_service_signer()
    people = {s: ActingForTokens.for_dev(signer, service="tools", audience=s) for s in ("agents", "platform")}
    http = httpx.AsyncClient(transport=httpx.MockTransport(up.handler))
    tools = PlatformTools({"agents": "http://agents", "platform": "http://platform"}, signer, http, people=people)
    return LocalToolRunner([], workspace=tools)  # pyright: ignore[reportArgumentType]


def scopes(r: httpx.Request, audience: str = "agents") -> list[Any]:
    token = r.headers["Authorization"].removeprefix("Bearer ")
    return list(verify(token, dev_service_signer().verifier(audience)).get("scopes") or [])


def claims_of(token: str, audience: str) -> dict[str, Any]:
    return dict(verify(token, dev_service_signer().verifier(audience)))


async def test_a_workspace_tool_with_no_person_or_another_team_runs_nothing() -> None:
    up = Upstream()
    for acting in (None, person("admin", [("agents", "create", "all")], team="team_other")):
        out = await runner(up).run("draft_agent", {"name": "Policy", "role": "Answers"}, key="k", caller=caller(acting))
        assert not out.ok and out.output["error"]["code"] == "acting_for_required", out
    assert up.sent == []


async def test_a_viewers_draft_carries_no_create_cell_and_a_builders_does() -> None:
    up = Upstream()
    args = {"name": "Policy helper", "role": "Answers from the lending policy"}
    await runner(up).run("draft_agent", args, key="k1", caller=caller(person("viewer", [("agents", "view", "all")])))
    builder_cells: list[Grant] = [("agents", "view", "all"), ("agents", "create", "all")]
    await runner(up).run("draft_agent", args, key="k2", caller=caller(person("builder", builder_cells)))
    viewer, builder = up.sent
    # agents-service asks a service for the view cell on every agents route, so the draft carries it with create.
    assert str(viewer.url) == "http://agents/v1/agents" and scopes(viewer) == ["agents:view"], viewer.headers
    assert sorted(scopes(builder)) == ["agents:create", "agents:view"]
    assert claims_of(builder.headers["X-Acting-For"], "agents")["email"] == "ana@bank.test"


async def test_an_invite_goes_to_platform_with_a_proof_for_platform_only() -> None:
    up = Upstream()
    admin = person("admin", [("access", "create", "all")])
    out = await runner(up).run(
        "invite_people", {"emails": ["sam@bank.test"], "role": "viewer"}, key="k", caller=caller(admin)
    )
    assert out.ok, out
    (sent,) = up.sent
    assert str(sent.url) == "http://platform/v1/settings/members/invite" and scopes(sent, "platform") == [
        "access:create"
    ]
    proof = sent.headers["X-Acting-For"]
    assert claims_of(proof, "platform")["sub"] == "dev:ana@bank.test"


async def test_an_invite_as_reviewer_is_sent_as_the_role_the_members_route_takes() -> None:
    up = Upstream({"updated": ["mem_1"], "skipped": [], "invites": []})
    await runner(up).run(
        "invite_people",
        {"emails": ["sam@bank.test"], "role": "reviewer", "renew": True},
        key="k",
        caller=caller(person("admin", [("access", "create", "all")])),
    )
    (sent,) = up.sent
    # The stored name of Reviewer, and nothing an agent added: `renew` would end a link the admin has passed on.
    assert json.loads(sent.content) == {"emails": ["sam@bank.test"], "role": "approver"}


async def test_an_invites_answer_names_who_was_invited_and_who_was_skipped_and_nothing_else() -> None:
    reply = {
        "updated": ["mem_1"],
        "skipped": [
            {"id": "mem_3", "reason": "already_invited", "email": "kim@bank.test"},
            {"id": "mem_2", "reason": "already_member", "email": "ana@bank.test"},
            {"id": "", "reason": "domain_not_allowed", "email": "lee@elsewhere.test"},
        ],
        "invites": [{"memberId": "mem_1", "email": "sam@bank.test", "token": "inv_one_use"}],
    }
    out = await runner(Upstream(reply)).run(
        "invite_people",
        {"emails": ["Sam@bank.test", "kim@bank.test", "ana@bank.test"], "role": "reviewer"},
        key="k",
        caller=caller(person("admin", [("access", "create", "all")])),
    )
    assert out.ok and out.output == {
        "role": "Reviewer",
        "invited": [{"email": "sam@bank.test", "memberId": "mem_1"}],
        "notInvited": [
            {"email": "kim@bank.test", "memberId": "mem_3", "reason": "was invited before and hasn't joined yet"},
            {"email": "ana@bank.test", "memberId": "mem_2", "reason": "is already a member"},
            {"email": "lee@elsewhere.test", "reason": "has an email domain this workspace does not accept"},
        ],
        "link": INVITE_LINK,
    }


async def test_an_invites_answer_says_who_was_invited_when_a_skipped_person_comes_without_an_email() -> None:
    reply = {
        "updated": ["mem_1"],
        "skipped": [{"id": "mem_2", "reason": "already_member"}, {"id": "mem_4", "reason": "on_hold"}],
        "invites": [{"memberId": "mem_1", "email": "sam@bank.test", "token": "inv_one_use"}],
    }
    out = await runner(Upstream(reply)).run(
        "invite_people",
        {"emails": ["sam@bank.test", "ana@bank.test"], "role": "viewer"},
        key="k",
        caller=caller(person("admin", [("access", "create", "all")])),
    )
    assert out.ok and out.output == {
        "role": "Viewer",
        "invited": [{"email": "sam@bank.test", "memberId": "mem_1"}],
        # A reason this version has no sentence for says what is certain, never its code.
        "notInvited": [
            {"memberId": "mem_2", "reason": "is already a member"},
            {"memberId": "mem_4", "reason": "was not invited"},
        ],
        "link": INVITE_LINK,
    }


def test_every_platform_tool_asks_only_for_rights_its_service_may_carry() -> None:
    """The service a tool calls refuses a token that holds a right outside this service's list."""
    asks = {o.name: o.cells for o in (*OPERATIONS, *PROMPTS.values())} | {"start_workflow": RUN_WORKFLOW}
    may_carry = set(Settings().service_scopes["tools"])
    missing = {name: sorted(set(cells) - may_carry) for name, cells in asks.items() if set(cells) - may_carry}
    assert not missing, f"add each to service_scopes['tools'] in ops_service_kit.settings, or do not ask: {missing}"
