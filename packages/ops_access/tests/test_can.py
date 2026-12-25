"""`can` by failure mode: a role a person does not hold in the record's team passing; a record of another
team passing because the person holds the role there; a Security team action passing for an admin of another team, or
refused to a Security admin acting in another team; `own` scope passing on someone else's record; an API key doing
more than start a live run and cancel its own; a service token without the scope; the requester deciding; a token
issued before the `access` claim losing its access; a custom role's grid fetched on every check or kept past a new
version. Principals come from real tokens through `ops_identity`, not built by hand."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

import pytest

from ops_access import (
    ACTIONS,
    AREAS,
    BUILTIN_ROLES,
    INVITE_ROLES,
    MEMBER_ROLES_BY_RANK,
    Access,
    Grant,
    Grids,
    check_value,
    decode_grid,
    encode_grid,
    publish_mode,
    require_provisioner,
)
from ops_access.catalogue import in_catalogue
from ops_identity import Identity, Principal, ServiceAuth, mint_service_token
from ops_identity.testing import TEST_TOKEN_TTL_S
from ops_policy import Ed25519Signer, mint
from ops_service_kit.errors import Forbidden

ISSUER = Ed25519Signer.generate("platform-1")
SERVICES = Ed25519Signer.generate("services-1")
ACCESS = Access()


class _Request:
    method = "POST"


async def person(team: str = "team_a", **claims: Any) -> Principal:
    """What a service gets from a platform token, resolved by ops_identity as every service resolves it."""
    body: dict[str, Any] = {
        "sub": "usr_1",
        "email": "a@bank.test",
        "name": "Ana",
        "tenant_id": "ten_a",
        "team_ids": ["team_a", "team_security"],
        "roles": {"team_a": "builder"},
        "kind": "person",
        "auth_method": "session",
        "aud": ["agents"],
        # The workspace's Security team, which platform-service names in every person's token.
        "security_team": "team_security",
        **claims,
    }
    token = mint(body, ISSUER, ttl_s=TEST_TOKEN_TTL_S)

    async def jwks() -> dict[str, Any]:
        return {"keys": [ISSUER.public_jwk()]}

    async def no_keys(_key: str) -> dict[str, Any] | None:
        return None

    identity = Identity(audience="agents", jwks=jwks, introspect=no_keys)
    return await identity.principal(_Request(), authorization=f"Bearer {token}", x_team_id=team)  # pyright: ignore[reportArgumentType]


def refused(code: str, fn: Any, *args: Any, **kwargs: Any) -> None:
    with pytest.raises(Forbidden) as e:
        fn(*args, **kwargs)
    assert e.value.code == code, e.value.message


async def test_a_role_is_held_in_the_records_team_only() -> None:
    p = await person(access={"team_a": ["builder"]}, perm_version=3)
    assert p.access == {"team_a": ["builder"]} and p.permission_version == 3
    assert ACCESS.can(p, "agents", "edit", team="team_a") == "all"
    refused("role_required", ACCESS.can, p, "access", "edit", team="team_a")
    refused("team_forbidden", ACCESS.can, p, "agents", "edit", team="team_b")


async def test_security_team_actions_are_held_in_the_security_team() -> None:
    admin_elsewhere = await person(access={"team_a": ["admin"]})
    refused("role_required", ACCESS.can, admin_elsewhere, "secrets_egress", "manage")
    security_admin = await person(access={"team_a": ["viewer"], "team_security": ["admin", "security_admin"]})
    # Acting in team_a, the Security admin still changes egress: the action is held in the Security team.
    assert security_admin.team_id == "team_a"
    assert ACCESS.can(security_admin, "secrets_egress", "manage") == "all"
    reviewer_elsewhere = await person(access={"team_a": ["reviewer"]})
    refused("role_required", ACCESS.can, reviewer_elsewhere, "secrets_egress", "decide")


async def test_own_scope_passes_on_the_callers_record_only() -> None:
    p = await person(access={"team_a": ["builder"]})
    # chat.view is own-scope for every built-in role: a person reads the threads they started.
    assert ACCESS.can(p, "chat", "view", team="team_a", owner="A@bank.test") == "own"
    refused("role_required", ACCESS.can, p, "chat", "view", team="team_a", owner="someone@bank.test")


async def test_the_requester_does_not_decide() -> None:
    p = await person(access={"team_a": ["reviewer"]})
    assert ACCESS.can(p, "reviews", "decide", team="team_a", not_by=["b@bank.test"]) == "all"
    refused("own_request", ACCESS.can, p, "reviews", "decide", team="team_a", not_by=[None, "a@bank.test"])


async def test_only_a_holder_of_approvals_decide_decides_their_own_request() -> None:
    """Approve own requests is the Approvals · decide cell, held in the team that decides: a Reviewer decides others'
    reviews and is refused their own, whatever the retired requesterMayDecide says; an Admin, or a custom role ticked
    with the cell, decides their own; the role-less dev caller passes as it passes every role rule."""
    asked = ["a@bank.test"]
    reviewer = await person(access={"team_a": ["reviewer"]}, policies={"requesterMayDecide": True})
    assert ACCESS.can(reviewer, "reviews", "decide", team="team_a", requested_by=["b@bank.test"]) == "all"
    refused("own_request", ACCESS.can, reviewer, "reviews", "decide", team="team_a", requested_by=asked)
    refused("own_request", ACCESS.can, reviewer, "reviews", "decide", team="team_a", requested_by=[None, "usr_1"])
    # A caller with neither email nor subject is recorded under its name (the services' `actor`), and is the requester.
    nameless = await person(access={"team_a": ["reviewer"]}, email="", sub="")
    refused("own_request", ACCESS.can, nameless, "reviews", "decide", team="team_a", requested_by=["Ana"])
    builder = await person(access={"team_a": ["builder"]})
    refused("own_request", ACCESS.can, builder, "agents", "decide", team="team_a", requested_by=asked)
    officer = await person(
        access={"team_a": ["loan_officer"]},
        grids={"loan_officer": encode_grid((("workflows", "run", "all"), ("approvals", "decide", "all")))},
    )
    assert ACCESS.can(officer, "workflows", "run", team="team_a", requested_by=asked) == "all"
    dev = Principal(
        kind="person",
        sub="usr_dev",
        email="dana@bank.test",
        name="Dana",
        tenant_id="local",
        team_id="team_ops",
        team_ids=["team_ops"],
        roles={},
        scopes=[],
        auth_method="dev",
    )
    assert ACCESS.can(dev, "reviews", "decide", requested_by=["dana@bank.test"]) == "all"
    # Separation of duties still binds the dev caller: an earlier approver does not approve twice.
    refused("own_request", ACCESS.can, dev, "reviews", "decide", not_by=["dana@bank.test"])


async def test_approvals_decide_held_only_at_shared_scope_never_lets_the_requester_decide() -> None:
    async def officer(scope: Any) -> Principal:
        cells: list[Grant] = [("reviews", "decide", "all"), ("approvals", "decide", scope)]
        return await person(access={"team_a": ["loan_officer"]}, grids={"loan_officer": encode_grid(cells)})

    asked = ["a@bank.test"]
    assert ACCESS.can(await officer("all"), "reviews", "decide", team="team_a", requested_by=asked) == "all"
    shared = await officer("shared")
    refused("own_request", ACCESS.can, shared, "reviews", "decide", team="team_a", requested_by=asked)


async def test_an_admin_decides_her_own_request_but_not_one_she_already_approved() -> None:
    admin = await person(access={"team_a": ["admin"]}, policies={"approvalsFloor": {"requesterMayDecide": False}})
    assert ACCESS.can(admin, "agents", "decide", team="team_a", requested_by=["a@bank.test"]) == "all"
    # An earlier approver of a two-person decision still does not approve it twice.
    refused("own_request", ACCESS.can, admin, "agents", "decide", team="team_a", not_by=["a@bank.test"])
    # An Admin of another team holds the cell there, not here.
    elsewhere = await person(
        team="team_b", team_ids=["team_a", "team_b"], access={"team_a": ["admin"], "team_b": ["reviewer"]}
    )
    refused("own_request", ACCESS.can, elsewhere, "reviews", "decide", team="team_b", requested_by=["a@bank.test"])


async def test_a_token_without_the_access_claim_maps_its_membership_roles() -> None:
    p = await person(roles={"team_a": "approver"})
    assert p.access == {}
    assert ACCESS.can(p, "reviews", "decide", team="team_a") == "all"
    refused("role_required", ACCESS.can, p, "agents", "edit", team="team_a")
    admin = await person(team="team_security", roles={"team_security": "admin"})
    assert ACCESS.can(admin, "secrets_egress", "manage") == "all"


def key(team: str = "team_a") -> Principal:
    return Principal(
        kind="api_key",
        sub="usr_1",
        email="ci@bank.test",
        name="ci",
        tenant_id="ten_a",
        team_id=team,
        team_ids=[team],
        roles={},
        scopes=["write"],
        auth_method="api_key",
    )


def test_an_api_key_starts_live_runs_and_cancels_its_own_only() -> None:
    k = key()
    assert ACCESS.can(k, "workflows", "run", team="team_a") == "all"
    assert ACCESS.can(k, "cases", "manage", team="team_a", owner="ci@bank.test") == "own"
    refused("role_required", ACCESS.can, k, "cases", "manage", team="team_a", owner="ana@bank.test")
    refused("role_required", ACCESS.can, k, "workflows", "edit", team="team_a")
    refused("role_required", ACCESS.can, k, "reviews", "decide", team="team_a")
    refused("team_forbidden", ACCESS.can, k, "workflows", "run", team="team_b")


def test_an_api_key_never_approves_its_own_write_whatever_roles_it_carries() -> None:
    """A key holds no Approvals · decide cell, even one minted by an Admin whose access it carries."""
    for k in (key(), key().model_copy(update={"access": {"team_a": ["admin"]}})):
        assert ACCESS.can(k, "tools", "run", team="team_a", requested_by=["ana@bank.test"]) == "all"
        refused("own_request", ACCESS.can, k, "tools", "run", team="team_a", requested_by=["ci@bank.test"])


async def test_a_service_needs_the_scope_its_token_lists() -> None:
    auth = ServiceAuth(
        audience="kb",
        verifiers={SERVICES.kid: (SERVICES.verifier("kb"), "agents")},
        scopes={"agents": ["knowledge:view"]},
    )
    token = mint_service_token(
        SERVICES, service="agents", audience="kb", tenant_id="ten_a", scopes=["knowledge:view"], team_id="team_a"
    )
    svc = await auth.principal(authorization=f"Bearer {token}")
    assert svc.scopes == ["knowledge:view"] and svc.team_id == "team_a"
    assert ACCESS.can(svc, "knowledge", "view", team="team_a") == "all"
    refused("scope_required", ACCESS.can, svc, "knowledge", "edit", team="team_a")
    refused("team_forbidden", ACCESS.can, svc, "knowledge", "view", team="team_b")


async def test_a_custom_roles_grid_is_fetched_once_per_version() -> None:
    calls: list[tuple[str, int, list[str]]] = []

    async def fetch(tenant: str, version: int, role_ids: list[str]) -> dict[str, Iterable[Grant]]:
        calls.append((tenant, version, role_ids))
        return {"role_ops_lead": [("agents", "decide", "all")] if version == 1 else []}

    access = Access(grids=Grids(fetch=fetch))
    p1 = await person(access={"team_a": ["role_ops_lead"]}, perm_version=1)
    await access.grids.load(p1.tenant_id, p1.permission_version, access.roles_in(p1, "team_a"))
    await access.grids.load(p1.tenant_id, p1.permission_version, access.roles_in(p1, "team_a"))
    assert access.can(p1, "agents", "decide", team="team_a") == "all"
    assert len(calls) == 1
    p2 = await person(access={"team_a": ["role_ops_lead"]}, perm_version=2)
    refused("role_required", access.can, p2, "agents", "decide", team="team_a")
    await access.grids.load(p2.tenant_id, p2.permission_version, access.roles_in(p2, "team_a"))
    assert len(calls) == 2
    refused("role_required", access.can, p2, "agents", "decide", team="team_a")


def test_an_unknown_area_or_action_is_a_programming_error() -> None:
    with pytest.raises(ValueError):
        ACCESS.can(key(), "agent", "edit")


async def test_a_decision_reads_the_role_in_the_reviewing_team_from_any_team() -> None:
    p = await person(access={"team_a": ["viewer"], "team_security": ["reviewer"]})
    assert p.team_id == "team_a"
    refused("team_forbidden", ACCESS.can, p, "reviews", "decide", team="team_security")
    assert ACCESS.can(p, "reviews", "decide", team="team_security", from_any_team=True) == "all"
    refused("role_required", ACCESS.can, p, "reviews", "decide", team="team_a", from_any_team=True)


async def test_a_service_token_with_no_team_acts_on_no_teams_record() -> None:
    auth = ServiceAuth(
        audience="files",
        verifiers={SERVICES.kid: (SERVICES.verifier("files"), None)},
        scopes={"scanner": ["files:decide"]},
    )
    token = mint_service_token(
        SERVICES, service="scanner", audience="files", tenant_id="ten_a", scopes=["files:decide"]
    )
    scanner = await auth.principal(authorization=f"Bearer {token}")
    assert scanner.team_id is None
    assert ACCESS.can(scanner, "files", "decide") == "all"
    refused("team_required", ACCESS.can, scanner, "files", "decide", team="team_a")


async def _provisioner(scopes: list[str]) -> Principal:
    auth = ServiceAuth(
        audience="agents",
        verifiers={SERVICES.kid: (SERVICES.verifier("agents"), "platform")},
        scopes={"platform": ["agents:provision", "agents:edit", "agents:delete"]},
    )
    token = mint_service_token(
        SERVICES, service="platform", audience="agents", tenant_id="ten_a", scopes=scopes, team_id="team_a"
    )
    return await auth.principal(authorization=f"Bearer {token}")


async def test_a_system_record_is_changed_by_whoever_holds_manage_or_the_provisioner() -> None:
    # A reviewer holds no agents.manage; a builder now does (D59), as an admin does.
    reviewer = await person(access={"team_a": ["reviewer"]})
    refused("system_record", ACCESS.can, reviewer, "agents", "edit", team="team_a", protection="system")
    builder = await person(access={"team_a": ["builder"]})
    assert ACCESS.can(builder, "agents", "edit", team="team_a", protection="system") == "all"
    assert ACCESS.can(builder, "agents", "edit", team="team_a", protection="managed") == "all"
    admin = await person(access={"team_a": ["admin"]})
    assert ACCESS.can(admin, "agents", "edit", team="team_a", protection="system") == "all"
    assert ACCESS.can(admin, "agents", "delete", team="team_a", protection="system") == "all"
    svc = await _provisioner(["agents:edit", "agents:delete"])
    assert ACCESS.can(svc, "agents", "edit", team="team_a", protection="system") == "all"


async def test_a_role_given_through_a_group_still_holds_the_role_a_step_names() -> None:
    group_builder = await person(access={"team_a": ["builder@group"]})
    assert ACCESS.can(group_builder, "agents", "edit", team="team_a", role="builder") == "all"
    refused("role_required", ACCESS.can, group_builder, "agents", "edit", team="team_a", role="approver")


async def test_only_a_provisioner_sets_template_fields() -> None:
    refused("provisioner_only", require_provisioner, await person(access={"team_a": ["admin"]}), "agents")
    refused("provisioner_only", require_provisioner, await _provisioner(["agents:edit"]), "agents")
    require_provisioner(await _provisioner(["agents:provision"]), "agents")


async def test_may_answers_from_the_same_grid_as_can() -> None:
    builder = await person(access={"team_a": ["builder"]})
    assert ACCESS.may(builder, "agents", "edit", team="team_a") is True
    assert ACCESS.may(builder, "access", "manage", team="team_a") is False
    # A role held in every team (`*`) answers in a team where the person holds nothing else.
    admin = await person(access={"*": ["admin"]})
    assert ACCESS.may(admin, "agents", "delete", team="team_a") is True


async def test_security_actions_are_held_in_the_workspaces_own_security_team() -> None:
    """A workspace whose security team is not the deployment's: the token names it, and only a role there
    holds the Security team's actions."""
    teams = {"team_ops": ["admin"], "team_sec2": ["admin"]}
    p = await person("team_ops", team_ids=["team_ops", "team_sec2"], access=teams, security_team="team_sec2")
    assert ACCESS.can(p, "settings", "manage") == "all"
    deployments_team = await person(
        "team_ops",
        team_ids=["team_ops", "team_security"],
        access={"team_ops": ["admin"], "team_security": ["admin"]},
        security_team="team_sec2",
    )
    refused("role_required", ACCESS.can, deployments_team, "settings", "manage")


async def test_a_workspace_that_names_no_security_team_holds_no_security_action() -> None:
    """The Security team is the workspace's record, carried in the token; no install setting stands in for it."""
    p = await person(access={"team_a": ["admin"], "team_security": ["admin", "security_admin"]}, security_team=None)
    refused("no_security_team", ACCESS.can, p, "settings", "manage")


async def test_a_role_that_reads_all_chats_reads_its_own_while_the_workspace_keeps_them_private() -> None:
    """chatThreadsOwnerOnly (on by default) caps a chat read at one's own whatever the grid grants; off, the grid
    decides."""

    async def fetch(_t: str, _v: int, _ids: list[str]) -> dict[str, Iterable[Grant]]:
        return {"chat_reader": [("chat", "view", "all")]}

    access = Access(grids=Grids(fetch=fetch))
    private = await person(access={"team_a": ["chat_reader"]}, perm_version=1)
    await access.grids.load(private.tenant_id, private.permission_version, ["chat_reader"])
    assert access.can(private, "chat", "view", team="team_a", owner="a@bank.test") == "own"
    refused("role_required", access.can, private, "chat", "view", team="team_a", owner="someone@bank.test")
    shared = await person(access={"team_a": ["chat_reader"]}, perm_version=1, policies={"chatThreadsOwnerOnly": False})
    assert access.can(shared, "chat", "view", team="team_a", owner="someone@bank.test") == "all"


def test_a_publish_mode_is_read_per_team_and_defaults_to_major() -> None:
    modes = {"team_a": {"agents": "always"}}
    assert publish_mode(modes, "team_a", "agents") == "always"
    assert publish_mode(modes, "team_a", "skills") == "major"
    assert publish_mode(modes, "team_b", "agents") == "major"
    assert publish_mode({}, "team_a", "agents") == "major"
    assert check_value("publishReview", {"agents": "never"}) == {"agents": "never"}
    for bad in ({"agents": "sometimes"}, {"cases": "always"}, ["always"]):
        with pytest.raises(ValueError, match="publishReview"):
            check_value("publishReview", bad)


def test_a_bad_record_id_policy_value_is_a_validation_error() -> None:
    """A malformed id for a record-id policy is a 400 (ValueError), never a KeyError the route turns into a 500."""
    with pytest.raises(ValueError, match="riskCorpusKbId takes an id"):
        check_value("riskCorpusKbId", "bad id!")


def test_the_security_floor_locks_only_app_changes() -> None:
    """Approve own requests is the Approvals · decide cell, so the floor no longer takes the retired
    requesterMayDecide: a floor saving it is refused rather than kept as a value nothing reads."""
    assert check_value("approvalsFloor", {"appChanges": "reviewer"}) == {"appChanges": "reviewer"}
    for bad in ({"requesterMayDecide": False}, {"requesterMayDecide": False, "appChanges": "person"}):
        with pytest.raises(ValueError, match="approvalsFloor"):
            check_value("approvalsFloor", bad)


async def test_a_builder_holds_every_cell_but_people_access_and_workspace_settings() -> None:
    """D59: builders do everything in their team except people and access and the workspace's settings; connections
    they read and admins change; their own team's secrets they add, change and remove, in that team only."""
    builder = await person(access={"team_a": ["builder"]})
    for area, action in (
        ("tools", "manage"),
        ("connections", "view"),
        ("secrets_egress", "view"),
        ("secrets_egress", "create"),
        ("secrets_egress", "edit"),
        ("secrets_egress", "delete"),
    ):
        assert ACCESS.can(builder, area, action, team="team_a") == "all", (area, action)
    refused("team_forbidden", ACCESS.can, builder, "secrets_egress", "create", team="team_b")
    refused("role_required", ACCESS.can, builder, "secrets_egress", "manage", team="team_a")
    for area, action in (
        ("access", "edit"),
        ("access", "manage"),
        ("settings", "edit"),
        ("workspace", "manage"),
        ("connections", "manage"),
        ("connections", "run"),
    ):
        refused("role_required", ACCESS.can, builder, area, action, team="team_a")


async def test_a_built_in_roles_cells_come_from_the_token_once_it_carries_them() -> None:
    """An admin's edit of a built-in role reaches every service: the token carries the role's stored cells, and they
    decide over the code's defaults, both ways."""
    edited = {"viewer": encode_grid([("agents", "view", "all"), ("agents", "publish", "all")])}
    viewer = await person(access={"team_a": ["viewer"]}, grids=edited)
    assert ACCESS.can(viewer, "agents", "publish", team="team_a") == "all"
    refused("role_required", ACCESS.can, viewer, "workflows", "view", team="team_a")


async def test_a_platform_check_reads_a_built_in_roles_stored_cells() -> None:
    """platform-service decides from the rows it holds now, built-in roles included, so an edit applies at once."""

    async def fetch(tenant: str, version: int, role_ids: list[str]) -> dict[str, Iterable[Grant]]:
        return {r: [("audit", "view", "all")] for r in role_ids}

    access = Access(grids=Grids(fetch=fetch))
    p = await person(access={"team_a": ["builder"]}, perm_version=3)
    await access.grids.load(p.tenant_id, p.permission_version, ["builder"])
    assert access.can(p, "audit", "view", team="team_a") == "all"
    refused("role_required", access.can, p, "agents", "edit", team="team_a")


def test_a_grid_encodes_into_a_short_claim_and_back() -> None:
    grants: list[Grant] = [("agents", "view", "all"), ("memory", "edit", "own"), ("chat", "view", "own")]
    claim = encode_grid(grants)
    assert sorted(decode_grid(claim)) == sorted(grants)
    # Every cell of the catalogue: one more full area adds about 22 characters, a one-action area about 12.
    assert len(str(encode_grid([(a, x, "all") for a in AREAS for x in ACTIONS if in_catalogue(a, x)]))) < 690


def test_a_shared_cell_survives_the_claim_round_trip_under_its_own_key() -> None:
    grants: list[Grant] = [("knowledge", "view", "all"), ("knowledge", "edit", "shared"), ("files", "view", "shared")]
    claim = encode_grid(grants)
    # A service built before the scope skips the area it does not know, so a shared cell is never read as `all`.
    assert set(claim) == {"knowledge", "knowledge~shared", "files~shared"}, claim
    assert sorted(decode_grid(claim)) == sorted(grants)


async def test_a_shared_cell_is_refused_unless_the_record_names_the_caller() -> None:
    shared_only = {"viewer": encode_grid([("knowledge", "view", "shared")])}
    p = await person(access={"team_a": ["viewer"]}, grids=shared_only)
    refused("not_shared", ACCESS.can, p, "knowledge", "view", team="team_a")
    assert ACCESS.can(p, "knowledge", "view", team="team_a", shared=True) == "shared"


async def test_a_refusal_names_the_roles_the_workspaces_edited_grid_gives_the_cell() -> None:
    """An admin unticked Builder's secrets_egress.create: a refusal names who holds it in this workspace now, never the
    seed grid's roles."""
    builder = next(r for r in BUILTIN_ROLES if r.id == "builder")
    edited = [g for g in builder.grants if (g[0], g[1]) != ("secrets_egress", "create")]
    viewer = await person(access={"team_a": ["viewer"]}, grids={"builder": encode_grid(edited)})
    with pytest.raises(Forbidden) as refused:
        ACCESS.can(viewer, "secrets_egress", "create", team="team_a")
    assert "Builder" not in refused.value.message, refused.value.message
    assert "builder" not in (refused.value.details or {})["grantedBy"]


def test_membership_roles_rank_lowest_first() -> None:
    # Sign-in gives the highest role any of a person's group rules names, so this order decides who gets what.
    assert MEMBER_ROLES_BY_RANK == ("chat_user", "viewer", "builder", "approver", "admin")
    assert sorted(MEMBER_ROLES_BY_RANK) == sorted(INVITE_ROLES)
