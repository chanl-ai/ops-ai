"""AI Risk review decisions, by failure mode: the decision route (`POST /v1/risk/reviews/{id}/decision`, service-only,
called by tools-service's system tool) deciding for an asker who may not decide or a decider without the AI Risk
permission, answering a person or another service, applying a decision twice, approving a project while a review
waits, losing one of two decisions made at once, changing anything for an ended review or a deleted project; and
start-up leaving reviews saved before the build with no id and no event. Knowledge and agents are faked at the HTTP
edge; the platform app, its store and its database are real, and the caller's service token is minted as tools-service
mints it.

Pinned here, because the plan does not fix them: the body `{projectId, assessmentId, decision: approved|rejected,
decider (the deciding person's email, as the approval token names them), reason}`; the reply `{outcome: applied |
not_needed}`; review fields `id`, `kind` (privacy, vendor, sign_off, question), `status` (waiting, approved, rejected,
ended), `decidedBy`, `decidedAt` on `reviews` of the assessment reads; error codes `decider_lacks_risk` and
`asker_may_not_decide` (403); the event `risk_review.requested` on `platform_outbox`, keyed by the review id; and that
the start-up hand-over runs when the public app's lifespan starts."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest
import sqlalchemy as sa

from ops_identity import dev_service_signer, mint_service_token
from ops_identity.testing import TEST_TOKEN_TTL_S
from ops_platform.store.tables import platform_outbox, risk_assessments
from ops_platform.store.tenancy import TenantDb
from ops_service_kit.ids import new_id, now_iso
from ops_service_kit.settings import Settings

from .conftest import SignInRig, seed_tx
from .test_risk_corpus import Rig  # pyright: ignore[reportPrivateUsage]
from .test_risk_projects import (  # pyright: ignore[reportPrivateUsage]
    PROJECTS,
    FakeAgents,
    _body,  # pyright: ignore[reportPrivateUsage]
    _wire,  # pyright: ignore[reportPrivateUsage]
)
from .test_risk_register import (  # pyright: ignore[reportPrivateUsage]
    LOWEST,
    Answers,
    _audited,  # pyright: ignore[reportPrivateUsage]
    _in_security_team,  # pyright: ignore[reportPrivateUsage]
)

DECISION = "/v1/risk/reviews"


@pytest.fixture
def stored(monkeypatch: pytest.MonkeyPatch) -> None:
    """Set before `signin` builds the app, which reads its settings once."""
    monkeypatch.setenv("OPS_FLAGS", '["risk_area"]')
    monkeypatch.setenv("OPS_RISK_SOURCE", "stored")


@pytest.fixture
def rig(stored: None, signin: SignInRig) -> Rig:
    kb, agents = Answers(), FakeAgents()
    _wire(signin, kb, agents)
    return Rig(kb, agents)


async def _project(signin: SignInRig, name: str) -> dict[str, Any]:
    made = await signin.public.post(PROJECTS, json=_body(name), headers=signin.admin)
    assert made.status_code == 201, made.text
    return made.json()["data"]


async def _intake(
    signin: SignInRig, project_id: str, headers: dict[str, str] | None = None, **answers: str
) -> dict[str, Any]:
    r = await signin.public.post(
        f"{PROJECTS}/{project_id}/assessments", json={"answers": {**LOWEST, **answers}}, headers=headers or signin.admin
    )
    assert r.status_code == 201, r.text
    return r.json()["data"]


async def _latest(signin: SignInRig, project_id: str) -> dict[str, Any]:
    r = await signin.public.get(f"{PROJECTS}/{project_id}/assessment", headers=signin.admin)
    assert r.status_code == 200, r.text
    return r.json()["data"]


def _review(assessment: dict[str, Any], kind: str, status: str = "waiting") -> dict[str, Any]:
    found = [r for r in assessment["reviews"] if r["kind"] == kind and r["status"] == status]
    assert len(found) == 1 and found[0].get("id"), f"one {status} {kind} review with an id: {assessment['reviews']}"
    return found[0]


async def _hub_status(signin: SignInRig, project_id: str) -> str:
    hub = await signin.public.get(f"{PROJECTS}/{project_id}/hub", headers=signin.admin)
    assert hub.status_code == 200, hub.text
    return hub.json()["data"]["project"]["status"]


async def _sign_off(signin: SignInRig, project_id: str) -> dict[str, Any]:
    r = await signin.public.post(f"{PROJECTS}/{project_id}/sign-off", json={"id": new_id("rr")}, headers=signin.admin)
    assert r.is_success, r.text
    return _review(await _latest(signin, project_id), "sign_off")


def _tools_token(signin: SignInRig, service: str = "tools") -> dict[str, str]:
    """The service token the system tool calls with: tools-service's, for this tenant and the acting team."""
    token = mint_service_token(
        dev_service_signer(),
        service=service,
        audience="platform",
        tenant_id=signin.tenant,
        team_id=signin.security_team,
        scopes=Settings().service_scopes.get(service, []),
        ttl_s=TEST_TOKEN_TTL_S,
    )
    return {"Authorization": f"Bearer {token}"}


async def _decide(  # noqa: PLR0917  # the call's own arguments, in the order the route reads them
    signin: SignInRig,
    review_id: str,
    project_id: str,
    assessment_id: str,
    decider: str,
    decision: str = "approved",
    *,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    body = {"projectId": project_id, "assessmentId": assessment_id, "decision": decision, "decider": decider}
    path = f"{DECISION}/{review_id}/decision"
    return await signin.public.post(path, json=body, headers=headers or _tools_token(signin))


async def _event_keys(signin: SignInRig) -> list[str]:
    """The review ids of this tenant's `risk_review.requested` events on the outbox, sorted."""
    async with seed_tx(signin.engine, signin.tenant) as c:
        rows = await c.execute(
            sa.select(platform_outbox.c.event_key).where(
                platform_outbox.c.tenant_id == signin.tenant, platform_outbox.c.name == "risk_review.requested"
            )
        )
    return sorted(r[0] for r in rows)


async def _role(signin: SignInRig, role_id: str, cells: list[tuple[str, str]]) -> str:
    """A team's own role holding `cells`, written straight to the tables so a test of the decision route does not
    depend on the permission catalogue."""
    async with seed_tx(signin.engine, signin.tenant) as c:
        await c.execute(
            sa.text(
                "INSERT INTO roles (tenant_id, id, name, builtin, description, created_at) "
                "VALUES (:t, :id, :id, :b, '', :now)"
            ),
            {"t": signin.tenant, "id": role_id, "b": False, "now": now_iso()},
        )
        for area, action in cells:
            await c.execute(
                sa.text(
                    "INSERT INTO role_permissions (tenant_id, role_id, area, action, scope) "
                    "VALUES (:t, :r, :a, :x, 'all')"
                ),
                {"t": signin.tenant, "r": role_id, "a": area, "x": action},
            )
    return role_id


# T3
async def test_the_decision_route_refuses_an_asker_who_may_not_decide_and_a_decider_without_ai_risk(
    rig: Rig, signin: SignInRig
) -> None:
    asks = await _role(signin, "risk_asker", [("access", "manage"), ("risk", "manage")])
    approves = await _role(signin, "approver_only", [("approvals", "decide")])
    asker = await _in_security_team(signin, f"asker@{signin.zone}", "viewer", asks)
    await _in_security_team(signin, f"approver@{signin.zone}", "viewer", approves)
    await _in_security_team(signin, f"other@{signin.zone}", "admin")
    project = await _project(signin, "Claims triage")
    assessment = await _intake(signin, project["id"], asker, personalData="yes")
    review = _review(await _latest(signin, project["id"]), "privacy")
    args = (project["id"], assessment["id"])
    person = await _decide(signin, review["id"], *args, f"other@{signin.zone}", headers=signin.admin)
    kb = _tools_token(signin, "kb")
    other_service = await _decide(signin, review["id"], *args, f"other@{signin.zone}", headers=kb)
    refused = (person.status_code in (401, 403), other_service.status_code in (401, 403))
    assert refused == (True, True), (person.text, other_service.text)
    asked_by_self = await _decide(signin, review["id"], *args, f"asker@{signin.zone}")
    assert (asked_by_self.status_code, asked_by_self.json()["error"]["code"]) == (403, "asker_may_not_decide")
    no_risk = await _decide(signin, review["id"], *args, f"approver@{signin.zone}")
    assert (no_risk.status_code, no_risk.json()["error"]["code"]) == (403, "decider_lacks_risk"), no_risk.text
    # The refusal asks again: the old item is no longer the waiting one, and a fresh one is.
    again = _review(await _latest(signin, project["id"]), "privacy")
    assert again["id"] != review["id"], again
    decided = await _decide(signin, again["id"], *args, f"other@{signin.zone}")
    assert (decided.status_code, decided.json()["data"]["outcome"]) == (200, "applied"), decided.text
    after = _review(await _latest(signin, project["id"]), "privacy", "approved")
    assert after["decidedBy"] and after["decidedAt"], after


# T3, the event half: the queue opens the fresh item only from this event, so a review id that nothing reports waits
# for a decision that no queue item can make.
async def test_a_refused_hand_back_reports_the_fresh_review_under_its_new_id(rig: Rig, signin: SignInRig) -> None:
    approves = await _role(signin, "approver_only", [("approvals", "decide")])
    await _in_security_team(signin, f"approver@{signin.zone}", "viewer", approves)
    project = await _project(signin, "Claims triage")
    assessment = await _intake(signin, project["id"], personalData="yes")
    review = _review(await _latest(signin, project["id"]), "privacy")
    assert await _event_keys(signin) == [review["id"]], "the intake reports the review it asks for"
    no_risk = await _decide(signin, review["id"], project["id"], assessment["id"], f"approver@{signin.zone}")
    assert (no_risk.status_code, no_risk.json()["error"]["code"]) == (403, "decider_lacks_risk"), no_risk.text
    again = _review(await _latest(signin, project["id"]), "privacy")
    assert again["id"] != review["id"], again
    assert await _event_keys(signin) == sorted([review["id"], again["id"]]), "the new review id is never reported"


# T8
async def test_a_decision_repeated_by_the_workflow_changes_nothing_and_writes_no_second_audit_entry(
    rig: Rig, signin: SignInRig
) -> None:
    await _in_security_team(signin, f"other@{signin.zone}", "admin")
    project = await _project(signin, "Claims triage")
    assessment = await _intake(signin, project["id"], personalData="yes")
    review = _review(await _latest(signin, project["id"]), "privacy")
    first = await _decide(signin, review["id"], project["id"], assessment["id"], f"other@{signin.zone}")
    assert (first.status_code, first.json()["data"]["outcome"]) == (200, "applied"), first.text
    seen = await _latest(signin, project["id"])
    again = await _decide(signin, review["id"], project["id"], assessment["id"], f"other@{signin.zone}")
    assert again.status_code == 200, again.text
    assert await _latest(signin, project["id"]) == seen
    assert len(await _audited(signin, "risk_review.decide", project["id"])) == 1


# T9
async def test_a_sign_off_approval_waits_for_every_review_and_two_decisions_at_once_are_both_kept(
    rig: Rig, signin: SignInRig
) -> None:
    decider = f"other@{signin.zone}"
    await _in_security_team(signin, decider, "admin")
    slow = await _project(signin, "Vendor first")
    assessment = await _intake(signin, slow["id"], vendorModel="yes")
    vendor = _review(await _latest(signin, slow["id"]), "vendor")
    sign_off = await _sign_off(signin, slow["id"])
    approved = await _decide(signin, sign_off["id"], slow["id"], assessment["id"], decider)
    assert approved.status_code == 200, approved.text
    assert await _hub_status(signin, slow["id"]) == "in_review", "a review is still waiting"
    assert (await _decide(signin, vendor["id"], slow["id"], assessment["id"], decider)).status_code == 200
    assert await _hub_status(signin, slow["id"]) == "approved"
    fast = await _project(signin, "Both at once")
    second = await _intake(signin, fast["id"], vendorModel="yes")
    vendor, sign_off = _review(await _latest(signin, fast["id"]), "vendor"), await _sign_off(signin, fast["id"])
    both = await asyncio.gather(
        _decide(signin, vendor["id"], fast["id"], second["id"], decider),
        _decide(signin, sign_off["id"], fast["id"], second["id"], decider),
    )
    assert [r.status_code for r in both] == [200, 200], [r.text for r in both]
    kept = {r["kind"]: r["status"] for r in (await _latest(signin, fast["id"]))["reviews"]}
    assert kept == {"vendor": "approved", "sign_off": "approved"}, kept
    assert await _hub_status(signin, fast["id"]) == "approved"


# T14
async def test_a_decision_for_an_ended_review_or_a_deleted_project_is_no_longer_needed_and_changes_nothing(
    rig: Rig, signin: SignInRig
) -> None:
    decider = f"other@{signin.zone}"
    await _in_security_team(signin, decider, "admin")
    project = await _project(signin, "Claims triage")
    first = await _intake(signin, project["id"], personalData="yes", vendorModel="yes")
    old = await _latest(signin, project["id"])
    privacy, vendor = _review(old, "privacy"), _review(old, "vendor")
    assert (await _decide(signin, privacy["id"], project["id"], first["id"], decider)).status_code == 200
    second = await _intake(signin, project["id"], vendorModel="yes")
    fresh = _review(await _latest(signin, project["id"]), "vendor")
    assert fresh["id"] != vendor["id"], "a retake asks afresh for what the new answers call for"
    status = await _hub_status(signin, project["id"])
    late = await _decide(signin, vendor["id"], project["id"], first["id"], decider)
    assert (late.status_code, late.json()["data"]["outcome"]) == (200, "not_needed"), late.text
    earlier = f"{PROJECTS}/{project['id']}/assessments/{first['id']}"
    kept = (await signin.public.get(earlier, headers=signin.admin)).json()
    assert {r["kind"]: r["status"] for r in kept["data"]["reviews"]} == {"privacy": "approved", "vendor": "ended"}
    assert _review(await _latest(signin, project["id"]), "vendor")["id"] == fresh["id"]
    assert await _hub_status(signin, project["id"]) == status
    gone = await signin.public.delete(f"{PROJECTS}/{project['id']}", headers=signin.admin)
    assert gone.is_success, gone.text
    after = await _decide(signin, fresh["id"], project["id"], second["id"], decider)
    assert (after.status_code, after.json()["data"]["outcome"]) == (200, "not_needed"), after.text


# T15
async def test_start_up_gives_each_waiting_review_an_id_and_one_event_and_ends_the_earlier_ones(
    rig: Rig, signin: SignInRig
) -> None:
    project = await _project(signin, "Saved before the build")
    one = await _intake(signin, project["id"], personalData="yes", vendorModel="yes")
    two = await _intake(signin, project["id"], personalData="yes")
    # The intake asks for a privacy review when the data is personal and a vendor review when the model is a vendor's.
    kinds = {one["id"]: ["privacy", "vendor"], two["id"]: ["privacy"]}
    # The rows as an install saved them before the build: reviews waiting, with no id, no event and no hand-over mark
    # (the column did not exist, so such a row reads empty). The assessments belong to the Security team, so the rows
    # are written in that team: SQL Server's team predicate hides them from a transaction with no team.
    async with TenantDb(signin.engine).team_tx(signin.tenant, signin.security_team) as c:
        for aid, ks in kinds.items():
            changed = await c.execute(
                risk_assessments.update()
                .where(risk_assessments.c.id == aid)
                .values(reviews=[{"kind": k, "status": "waiting"} for k in ks], handed_over_at=None)
            )
            assert changed.rowcount == 1, (aid, changed.rowcount)
        await c.execute(platform_outbox.delete().where(platform_outbox.c.tenant_id == signin.tenant))

    async with signin.app.router.lifespan_context(signin.app):
        pass
    latest = await _latest(signin, project["id"])
    waiting = [r for r in latest["reviews"] if r["status"] == "waiting"]
    assert len(waiting) == len(kinds[two["id"]]) and all(r.get("id") for r in waiting), latest["reviews"]
    ids = sorted(r["id"] for r in waiting)
    assert await _event_keys(signin) == ids
    earlier = await signin.public.get(f"{PROJECTS}/{project['id']}/assessments/{one['id']}", headers=signin.admin)
    assert {r["status"] for r in earlier.json()["data"]["reviews"]} == {"ended"}, earlier.text
    async with signin.app.router.lifespan_context(signin.app):
        pass
    assert await _event_keys(signin) == ids, "a second start adds none"
