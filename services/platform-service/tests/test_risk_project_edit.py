"""Editing a saved risk project (GET and PATCH /v1/risk/projects/{id}), by failure mode: a person of another team
reading or editing a project by its id; an edit served with no sign-in, to an API key or to a member without
access.manage, or one that reads its body before the gate; a second save from one revision overwriting the first,
including two that overlap; a rename onto another project's name, or a project's own name or subject refused as
taken; an owner who is not an active member of the team; a kind and subject that disagree, are not the team's or are
held by another project; a save recorded without its audit entry, or the entry without the save; a save that
changes nothing bumping the revision or writing an entry; the project page, the portfolio or the knowledge base
showing something other than what was saved; an edit accepted on a sample install. Knowledge and agents are faked at
the HTTP edge; the platform app, its store and its database are real.

The gate is `risk.manage`; naming a new owner also needs `team.manage`.

Twelve tests where the budget for a change of this size is ten: the first is a guard that create refuses a member and
keeps doing so while the edit reuses its gate, and one is the owner gate's own case."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_platform.store.roles import mirror_membership
from ops_platform.store.tables import members, users
from ops_service_kit.ids import new_id, now_iso

from .conftest import DEMO_PASSWORD, SignInRig, seed_tx
from .test_risk_projects import (  # pyright: ignore[reportPrivateUsage]
    PROJECTS,
    Edge,
    FakeAgents,
    FakeKnowledge,
    _body,  # pyright: ignore[reportPrivateUsage]
    _own_team,  # pyright: ignore[reportPrivateUsage]
    _teammate,  # pyright: ignore[reportPrivateUsage]
    _wire,  # pyright: ignore[reportPrivateUsage]
)
from .test_risk_register import _in_security_team  # pyright: ignore[reportPrivateUsage]

PORTFOLIO = "/v1/risk/portfolio"


@pytest.fixture
def stored(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPS_FLAGS", '["risk_area"]')
    monkeypatch.setenv("OPS_RISK_SOURCE", "stored")


@pytest.fixture
def edge(stored: None, signin: SignInRig) -> Edge:
    return _wire(signin, FakeKnowledge(), FakeAgents())


@pytest.fixture
def sample_on(monkeypatch: pytest.MonkeyPatch) -> None:
    # Named, not left unset: an install with no source set saves projects.
    monkeypatch.setenv("OPS_FLAGS", '["risk_area"]')
    monkeypatch.setenv("OPS_RISK_SOURCE", "sample")


async def _made(signin: SignInRig, name: str, **more: Any) -> dict[str, Any]:
    """A saved project of the rig's admin, as the create answered it (revision 0)."""
    r = await signin.public.post(PROJECTS, json=_body(name, **more), headers=signin.admin)
    assert r.status_code == 201, r.text
    return r.json()["data"]


def _ok(r: httpx.Response) -> dict[str, Any]:
    """The project a 200 answer carries; the status and body are the failure when it is any other answer."""
    assert r.status_code == 200, r.text
    return r.json()["data"]


def _agent(agent_id: str) -> dict[str, str]:
    return {"kind": "agent", "id": agent_id}


async def _read(signin: SignInRig, project: dict[str, Any], headers: dict[str, str] | None = None) -> httpx.Response:
    return await signin.public.get(f"{PROJECTS}/{project['id']}", headers=headers or signin.admin)


async def _save(
    signin: SignInRig, project: dict[str, Any], headers: dict[str, str] | None = None, **changes: Any
) -> httpx.Response:
    """PATCH carrying `project`'s own revision: what the edit form sends."""
    return await signin.public.patch(
        f"{PROJECTS}/{project['id']}",
        json={"revision": project["revision"], **changes},
        headers=headers or signin.admin,
    )


async def _unchanged(signin: SignInRig, project: dict[str, Any]) -> None:
    """The admin reads back exactly `project`: every field and its revision. Also the control that the route exists."""
    r = await _read(signin, project)
    assert (r.status_code, r.json().get("data")) == (200, project), r.text


async def _updates(signin: SignInRig, project: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """The audit entries `risk_project.updated` the team's audit page shows, for one project or every one."""
    r = await signin.public.get("/v1/audit", params={"action": "risk_project.updated"}, headers=signin.admin)
    assert r.status_code == 200, r.text
    return [e for e in r.json()["data"]["data"] if project is None or e["targetId"] == project["id"]]


async def _viewer(signin: SignInRig, email: str) -> dict[str, str]:
    """Headers of a viewer of the rig admin's own team: a member, signed in, holding no cell of the area."""
    user, now = new_id("usr"), now_iso()
    async with seed_tx(signin.engine, signin.tenant) as c:
        await c.execute(
            users.insert().values(
                id=user, tenant_id=signin.tenant, email=email, name=email, status="active", created_at=now
            )
        )
        await c.execute(
            members.insert().values(
                id=new_id("mem"), tenant_id=signin.tenant, team_id=signin.security_team, user_id=user, email=email,
                role="viewer", status="active", created_at=now, updated_at=now,
            )
        )  # fmt: skip
        await mirror_membership(
            c, tenant_id=signin.tenant, team_id=signin.security_team, user_id=user, member_role="viewer",
            security_team=signin.security_team, granted_by="test", at=now,
        )  # fmt: skip
    signed = await signin.public.post("/v1/auth/sign-in", json={"email": email, "password": DEMO_PASSWORD})
    assert signed.status_code == 200, signed.text
    return {"Authorization": f"Bearer {signed.json()['data']['token']}", "X-Team-Id": signin.security_team}


async def _waiting_on_a_row(engine: AsyncEngine, n: int) -> bool:
    """Whether `n` database sessions wait on a row lock within five seconds. Each look is its own transaction: a
    transaction keeps its first reading of pg_stat_activity."""
    for _ in range(200):
        async with engine.connect() as c:
            found = await c.execute(
                sa.text(
                    "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock' "
                    "AND datname = current_database()"
                )
            )
            if found.scalar_one() >= n:
                return True
        await asyncio.sleep(0.025)
    return False


@asynccontextmanager
async def _refusing(engine: AsyncEngine, table: str, event: str, when: str) -> AsyncGenerator[None]:
    """The database refusing one statement of a save: a PostgreSQL trigger on `table` that raises on `event` where
    `when` holds, dropped on exit. Nothing of the application is replaced."""
    name = f"refuse_{table}_{event.rsplit(maxsplit=1)[-1].lower()}"
    async with engine.begin() as c:
        await c.execute(
            sa.text(
                f"CREATE FUNCTION {name}() RETURNS trigger LANGUAGE plpgsql AS "
                "$$ BEGIN RAISE EXCEPTION 'refused by the test'; END $$"
            )
        )
        await c.execute(
            sa.text(f"CREATE TRIGGER {name} {event} ON {table} FOR EACH ROW WHEN ({when}) EXECUTE FUNCTION {name}()")
        )
    try:
        yield
    finally:
        async with engine.begin() as c:
            await c.execute(sa.text(f"DROP TRIGGER IF EXISTS {name} ON {table}"))
            await c.execute(sa.text(f"DROP FUNCTION IF EXISTS {name}()"))


async def test_a_member_without_access_manage_cannot_create_a_project_or_overwrite_one_by_its_id(
    edge: Edge, signin: SignInRig
) -> None:
    # A guard: create is gated already, and the edit reuses that gate. A member who names a saved project's id in a
    # create is refused by the gate, never told by a 409 that the project exists.
    project = await _made(signin, "Fraud alerts model")
    viewer = await _viewer(signin, f"edit-guard@{signin.zone}")
    for body in (_body("Made by a viewer"), _body("Overwritten by a viewer", id=project["id"])):
        refused = await signin.public.post(PROJECTS, json=body, headers=viewer)
        assert (refused.status_code, refused.json()["error"]["code"]) == (403, "admin_required"), refused.text
    assert len(edge.kb.made()) == 1, "only the admin's own create reached Knowledge"
    hub = (await signin.public.get(f"{PROJECTS}/{project['id']}/hub", headers=signin.admin)).json()["data"]
    assert hub["project"]["name"] == "Fraud alerts model", hub
    rows = (await signin.public.get(PORTFOLIO, headers=signin.admin)).json()["data"]["projects"]
    assert [p["name"] for p in rows] == ["Fraud alerts model"], rows


async def test_a_person_of_another_team_cannot_read_or_edit_a_project_by_its_id(edge: Edge, signin: SignInRig) -> None:
    project = await _made(signin, "Claims triage model")
    await _unchanged(signin, project)
    # The workspace admin holds access.manage in the other team too: the acting team alone decides what is shown. The
    # outsider is an admin of a team of their own, so the gate passes and only the team scope can refuse.
    elsewhere = {**signin.admin, "X-Team-Id": signin.ops_team}
    outsider = await _own_team(signin, f"edit-outsider@{signin.zone}", "admin")
    for who, headers in (("the admin acting in another team", elsewhere), ("an admin of another team", outsider)):
        read = await _read(signin, project, headers)
        edit = await _save(signin, project, headers, name="Taken over")
        assert (read.status_code, edit.status_code) == (404, 404), (who, read.text, edit.text)
    ghost = {**project, "id": "rp_nonesuch"}
    assert (await _read(signin, ghost)).status_code == 404
    assert (await _save(signin, ghost, name="Nothing here")).status_code == 404
    await _unchanged(signin, project)
    assert await _updates(signin) == []
    # The same save from the project's own team goes through, so the refusals above were not a missing route.
    assert _ok(await _save(signin, project, name="Claims triage model v2"))["revision"] == 1


async def test_an_edit_is_refused_unsigned_by_key_or_without_access_manage_before_the_body_is_read(
    edge: Edge, signin: SignInRig
) -> None:
    project = await _made(signin, "Payroll vendor")
    await _unchanged(signin, project)
    viewer = await _viewer(signin, f"edit-viewer@{signin.zone}")
    url = f"{PROJECTS}/{project['id']}"
    # No revision: a body checked before the gate would answer 400.
    unsigned = await signin.public.patch(url, json={"name": "Edited"})
    assert unsigned.status_code == 401, unsigned.text
    for key in ({"Authorization": "Bearer ok_abc123.secret"}, {"X-Api-Key": "ok_abc123.secret"}):
        for sent in (
            await signin.public.patch(url, json={"name": "Edited"}, headers=key),
            await signin.public.get(url, headers=key),
        ):
            assert (sent.status_code, sent.json()["error"]["code"]) == (401, "person_sign_in_required"), sent.text
    for sent in (
        await signin.public.patch(url, json={"name": "Edited"}, headers=viewer),
        await signin.public.patch(url, json={"revision": 0, "name": "Edited"}, headers=viewer),
        await signin.public.get(url, headers=viewer),
    ):
        assert (sent.status_code, sent.json()["error"]["code"]) == (403, "admin_required"), sent.text
    await _unchanged(signin, project)
    assert await _updates(signin) == []


@pytest.mark.postgresql_only("the overlap holds a row lock and reads pg_stat_activity")
async def test_two_saves_from_one_revision_the_second_is_told_stale_and_the_first_stays(
    edge: Edge, signin: SignInRig
) -> None:
    project = await _made(signin, "Credit limit model")
    saved = _ok(await _save(signin, project, name="Credit limit model v2"))
    assert saved["revision"] == 1, saved
    stale = await _save(signin, project, name="Written over it")
    err = stale.json()["error"]
    assert (stale.status_code, err["code"], err["details"]["revision"]) == (409, "stale_revision", 1), stale.text
    assert "reload" in err["message"].lower(), stale.text
    await _unchanged(signin, saved)
    assert len(await _updates(signin, project)) == 1
    # Two saves from revision 1 that overlap: each has read revision 1 before either writes. The row is held locked
    # until both wait on it, so one that read then wrote without comparing would save over the other.
    async with seed_tx(signin.engine, signin.tenant) as held:
        await held.execute(sa.text("SELECT 1 FROM risk_projects WHERE id = :id FOR UPDATE"), {"id": saved["id"]})
        racers = [asyncio.create_task(_save(signin, saved, name=name)) for name in ("Left", "Right")]
        both_waiting = await _waiting_on_a_row(signin.engine, 2)
    answers = await asyncio.gather(*racers)
    assert both_waiting, "both saves reached the project's row and waited on it"
    assert sorted(r.status_code for r in answers) == [200, 409], [r.text for r in answers]
    won = _ok(next(r for r in answers if r.status_code == 200))
    lost = next(r for r in answers if r.status_code == 409).json()["error"]
    assert (won["revision"], lost["code"], lost["details"]["revision"]) == (2, "stale_revision", 2), answers
    await _unchanged(signin, won)
    assert len(await _updates(signin, project)) == 2, "one entry for each save that landed"


async def test_a_rename_onto_another_projects_name_in_any_case_is_refused_but_a_projects_own_name_is_not_taken(
    edge: Edge, signin: SignInRig
) -> None:
    first = await _made(signin, "Claims triage model")
    second = await _made(signin, "Payroll vendor")
    await _unchanged(signin, second)
    clash = await _save(signin, second, name="CLAIMS TRIAGE model")
    err = clash.json()["error"]
    assert (clash.status_code, err["code"], err["details"]["field"]) == (409, "name_taken", "name"), clash.text
    await _unchanged(signin, second)
    await _unchanged(signin, first)
    assert await _updates(signin) == []
    # The edit form sends every field, so the project's own name arrives with the one change: it is not taken, whether
    # sent as it is or in another case.
    same = _ok(await _save(signin, second, name="Payroll vendor", usesAi=False))
    assert same["revision"] == 1, same
    recased = _ok(await _save(signin, same, name="payroll VENDOR"))
    assert (recased["name"], recased["revision"]) == ("payroll VENDOR", 2), recased


async def test_an_owner_who_is_not_an_active_member_of_the_team_is_refused_and_nothing_is_saved(
    edge: Edge, signin: SignInRig
) -> None:
    project = await _made(signin, "Treasury forecasting model")
    await _unchanged(signin, project)
    mate = await _teammate(signin, f"edit-owner@{signin.zone}")
    stranger = await signin.person(f"edit-stranger@{signin.zone}")
    left = await _teammate(signin, f"edit-left@{signin.zone}")
    async with seed_tx(signin.engine, signin.tenant) as c:
        await c.execute(members.update().where(members.c.user_id == left).values(status="removed"))
    for who, owner in (
        ("outside the team", stranger),
        ("removed from the team", left),
        ("no such person", "usr_nobody"),
    ):
        r = await _save(signin, project, ownerUserId=owner)
        assert (r.status_code, r.json()["error"]["code"]) == (400, "validation_failed"), (who, r.text)
        assert r.json()["error"]["details"]["field"] == "ownerUserId", (who, r.text)
        assert "in this team" in r.json()["error"]["message"], (
            who,
            "the words say to pick someone in the team",
            r.text,
        )
    await _unchanged(signin, project)
    assert await _updates(signin) == []
    assert _ok(await _save(signin, project, ownerUserId=mate))["ownerUserId"] == mate


async def test_a_risk_manager_without_team_manage_renames_a_project_but_cannot_name_a_new_owner(
    edge: Edge, signin: SignInRig
) -> None:
    project = await _made(signin, "Collections scoring model")
    mate = await _teammate(signin, f"edit-handover@{signin.zone}")
    role = await signin.public.post(
        "/v1/roles",
        json={"name": "Risk only", "permissions": [{"area": "risk", "action": "manage", "scope": "all"}]},
        headers=signin.admin,
    )
    assert role.status_code == 201, role.text
    manager = await _in_security_team(signin, f"edit-manager@{signin.zone}", "viewer", role.json()["data"]["id"])
    refused = await _save(signin, project, manager, ownerUserId=mate)
    assert (refused.status_code, refused.json()["error"]["code"]) == (403, "admin_required"), refused.text
    await _unchanged(signin, project)
    assert await _updates(signin) == []
    # The same person's other edits go through, the owner they send back as it is included.
    renamed = _ok(
        await _save(signin, project, manager, name="Collections scoring v2", ownerUserId=project["ownerUserId"])
    )
    assert (renamed["name"], renamed["revision"], renamed["ownerUserId"]) == (
        "Collections scoring v2",
        1,
        project["ownerUserId"],
    ), renamed


async def test_a_kind_and_subject_that_disagree_or_are_not_free_are_refused_and_a_projects_own_subject_is_not_taken(
    edge: Edge, signin: SignInRig
) -> None:
    edge.agents.agents |= {
        "agt_intake": ("Intake assistant", signin.security_team),
        "agt_claims": ("Claims helper", signin.security_team),
        "agt_theirs": ("Intake twin", signin.ops_team),
    }
    intake = _agent("agt_intake")
    held = await _made(signin, "Intake review", kind="agent", subject=intake)
    plain = await _made(signin, "Vendor chat feature")
    await _unchanged(signin, plain)
    refused: list[tuple[str, dict[str, Any]]] = [
        ("a kind that needs a subject, with none", {"kind": "agent"}),
        ("an agent kind with a workflow subject", {"kind": "agent", "subject": {"kind": "workflow", "id": "agt_x"}}),
        ("a subject on a kind that takes none", {"subject": _agent("agt_claims")}),
        ("an agent the team does not have", {"kind": "agent", "subject": _agent("agt_missing")}),
        ("another team's agent", {"kind": "agent", "subject": _agent("agt_theirs")}),
    ]
    for what, change in refused:
        r = await _save(signin, plain, **change)
        assert (r.status_code, r.json()["error"]["code"]) == (400, "validation_failed"), (what, r.text)
        assert r.json()["error"]["details"]["field"] == "subject", (what, r.text)
    taken = await _save(signin, plain, kind="agent", subject=intake)
    err = taken.json()["error"]
    assert (taken.status_code, err["code"], err["details"]["field"]) == (409, "subject_taken", "subject"), taken.text
    assert err["details"]["projectId"] == held["id"], err
    await _unchanged(signin, plain)
    assert await _updates(signin) == []
    # The edit form sends the project's own agent with every save: it is not taken by the project itself.
    own = _ok(await _save(signin, held, kind="agent", subject=intake, usesAi=False))
    assert own["revision"] == 1, own
    moved = _ok(await _save(signin, plain, kind="agent", subject=_agent("agt_claims")))
    assert moved["subject"] == _agent("agt_claims"), moved


@pytest.mark.postgresql_only("a database fault is injected with a PostgreSQL trigger")
async def test_a_save_and_its_audit_entry_land_together_or_neither(edge: Edge, signin: SignInRig) -> None:
    mate = await _teammate(signin, f"edit-audit@{signin.zone}")
    me = (await signin.public.get("/v1/me", headers=signin.admin)).json()["data"]["user"]["id"]
    project = await _made(signin, "Payroll vendor review")
    saved = _ok(await _save(signin, project, name="Treasury forecasting", ownerUserId=mate))
    # One entry, by the person, on the project, holding each changed field's old and new value.
    [entry] = await _updates(signin, project)
    assert (entry["actor"], entry["targetKind"], entry["targetId"]) == (me, "risk_project", project["id"]), entry
    said = json.dumps(entry["detail"])
    for value in ("Payroll vendor review", "Treasury forecasting", me, mate):
        assert value in said, (value, entry["detail"])
    # The database refuses the audit entry: the save is not kept either.
    async with _refusing(signin.engine, "audit_entries", "BEFORE INSERT", "NEW.action = 'risk_project.updated'"):
        no_entry = await _save(signin, saved, name="Saved without its entry")
    assert no_entry.status_code >= 500, no_entry.text
    await _unchanged(signin, saved)
    assert len(await _updates(signin, project)) == 1
    # The database refuses the save: no entry is kept for it.
    async with _refusing(signin.engine, "risk_projects", "BEFORE UPDATE", "true"):
        no_save = await _save(signin, saved, name="An entry without its save")
    assert no_save.status_code >= 500, no_save.text
    await _unchanged(signin, saved)
    assert len(await _updates(signin, project)) == 1


async def test_a_save_that_changes_nothing_keeps_the_revision_and_writes_no_audit_entry(
    edge: Edge, signin: SignInRig
) -> None:
    project = await _made(signin, "Suitability checker", businessLine="Wealth advisory")
    await _unchanged(signin, project)
    # The whole form again, with the line spaced and cased differently: the team's own spelling is what is saved.
    form: dict[str, Any] = {
        "name": project["name"],
        "ownerUserId": project["ownerUserId"],
        "kind": project["kind"],
        "usesAi": project["usesAi"],
        "businessLine": "WEALTH  advisory",
    }
    sends: list[dict[str, Any]] = [{"name": project["name"]}, form]
    for sent in sends:
        assert _ok(await _save(signin, project, **sent)) == project, sent
    assert await _updates(signin) == []
    changed = _ok(await _save(signin, project, usesAi=not project["usesAi"]))
    assert changed["revision"] == 1, changed
    assert len(await _updates(signin, project)) == 1


async def test_after_a_save_the_page_the_portfolio_and_the_read_show_it_and_the_base_keeps_its_name(
    edge: Edge, signin: SignInRig
) -> None:
    mate = await _teammate(signin, f"edit-shown@{signin.zone}")
    project = await _made(signin, "Payroll vendor review", businessLine="Retail lending")
    added = await signin.public.post("/v1/risk/business-lines", json={"name": "Wealth advisory"}, headers=signin.admin)
    assert added.is_success, added.text
    writes = [c for c in edge.kb.calls if c[0] != "GET"]
    data = _ok(
        await _save(
            signin, project, name="Treasury forecasting", ownerUserId=mate, businessLine="Wealth advisory", usesAi=False
        )
    )
    assert (data["revision"], data["kbId"]) == (1, project["kbId"]), data
    await _unchanged(signin, data)
    shown = (await signin.public.get(f"{PROJECTS}/{project['id']}/hub", headers=signin.admin)).json()["data"]["project"]
    rows = (await signin.public.get(PORTFOLIO, headers=signin.admin)).json()["data"]["projects"]
    listed = next(p for p in rows if p["id"] == project["id"])
    for seen in (shown, listed):
        owner = f"edit-shown@{signin.zone}"
        assert (seen["name"], seen["owner"], seen["businessLine"], seen["usesAi"]) == (
            "Treasury forecasting",
            owner,
            "Wealth advisory",
            False,
        ), seen
    # Renaming a project does not rename its base, and nothing is sent to Knowledge for an edit.
    assert edge.kb.bases[project["kbId"]]["name"] == "Risk: Payroll vendor review"
    assert [c for c in edge.kb.calls if c[0] != "GET"] == writes


async def test_an_edit_on_a_sample_install_is_refused_and_changes_nothing(sample_on: None, signin: SignInRig) -> None:
    # No Knowledge or agents fake is wired: a sample install has no endpoint for either, and the edit needs neither.
    r = await signin.public.patch(
        f"{PROJECTS}/rp_sample", json={"revision": 0, "name": "Sample edit"}, headers=signin.admin
    )
    assert (r.status_code, r.json()["error"]["code"]) == (409, "sample_source"), r.text
