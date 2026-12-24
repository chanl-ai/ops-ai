"""The stored Portfolio and project hub counts, by failure mode: an overdue mitigation judged on the wrong day; a number
the install does not measure shown as measured, or the sample's numbers changed; another team's risks and questions
counted; business lines left at zero. Knowledge and agents are faked at the HTTP edge; the platform app, its store and
its database are real.

Pinned here, because the plan does not fix them: the source takes its clock as the field `today` (a function returning
a `date`); the reply field `notTracked` is a list of camel-case field names; a waiting question review is a `reviews`
item `{kind: "question", status: "waiting", requestedAt}` on an assessment; a business line row carries `openRisks` and
`medianDaysToSignOff`.

Not covered here: sign-off time and open questions on one project (api uc-1001), the open-risk count after a close
(api uc-1010), the console tiles (ui uc-1000), and the read budget (test_statement_budget.py)."""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from typing import Any

import pytest

from ops_platform.risk import SampleRiskSource
from ops_platform.store.tables import risk_assessments, risk_projects
from ops_platform.store.tenancy import TenantDb
from ops_service_kit.ids import new_id
from ops_service_kit.settings import Settings

from .conftest import SignInRig
from .test_risk_corpus import Rig  # pyright: ignore[reportPrivateUsage]
from .test_risk_projects import (  # pyright: ignore[reportPrivateUsage]
    PROJECTS,
    FakeAgents,
    _wire,  # pyright: ignore[reportPrivateUsage]
)
from .test_risk_register import (  # pyright: ignore[reportPrivateUsage]
    Answers,
    _add,  # pyright: ignore[reportPrivateUsage]
    _assess,  # pyright: ignore[reportPrivateUsage]
    _project,  # pyright: ignore[reportPrivateUsage]
    _risk,  # pyright: ignore[reportPrivateUsage]
)

PORTFOLIO = "/v1/risk/portfolio"


@pytest.fixture
def stored(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPS_FLAGS", '["risk_area"]')
    monkeypatch.setenv("OPS_RISK_SOURCE", "stored")


@pytest.fixture
def rig(stored: None, signin: SignInRig) -> Rig:
    kb, agents = Answers(), FakeAgents()
    _wire(signin, kb, agents)
    return Rig(kb, agents)


def _at(day: str) -> str:
    return f"{day}T09:00:00.000Z"


async def _portfolio(signin: SignInRig, headers: dict[str, str]) -> dict[str, Any]:
    r = await signin.public.get(PORTFOLIO, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()["data"]


async def _hub(signin: SignInRig, project_id: str, headers: dict[str, str]) -> dict[str, Any]:
    r = await signin.public.get(f"{PROJECTS}/{project_id}/hub", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()["data"]


async def _set_project(signin: SignInRig, team: str, project_id: str, **columns: Any) -> None:
    async with TenantDb(signin.engine).team_tx(signin.tenant, team) as c:
        await c.execute(risk_projects.update().where(risk_projects.c.id == project_id).values(**columns))


async def _set_reviews(signin: SignInRig, team: str, assessment_id: str, reviews: list[dict[str, Any]]) -> None:
    async with TenantDb(signin.engine).team_tx(signin.tenant, team) as c:
        await c.execute(risk_assessments.update().where(risk_assessments.c.id == assessment_id).values(reviews=reviews))


def _question(status: str, asked_on: str) -> dict[str, Any]:
    return {"id": new_id("rr"), "kind": "question", "status": status, "requestedAt": _at(asked_on), "question": "Why?"}


async def test_a_mitigation_is_overdue_only_after_its_due_day(rig: Rig, signin: SignInRig) -> None:
    project = await _project(signin, "Claims triage")
    for due in ("2026-12-22", "2026-12-21"):
        await _add(signin, project["id"], dueOn=due)
    closed = await _add(signin, project["id"], dueOn="2026-12-01")
    done = await signin.public.post(
        f"{PROJECTS}/{project['id']}/risks/{closed['id']}/close",
        json={"revision": closed["revision"]},
        headers=signin.admin,
    )
    assert done.status_code == 200, done.text

    async def read(day: date) -> tuple[int, int]:
        signin.app.state.risk_source = replace(signin.app.state.risk_source, today=lambda: day)
        summary = (await _portfolio(signin, signin.admin))["summary"]
        return summary["mitigationsOverdue"], summary["projectsWithOverdueMitigations"]

    assert await read(date(2026, 12, 22)) == (1, 1), (
        "due today is not overdue; due yesterday is; a closed risk never is"
    )
    assert await read(date(2026, 12, 23)) == (2, 1), "the day the server reads is the day it is given"


async def test_a_question_is_older_than_a_week_by_the_servers_clock(rig: Rig, signin: SignInRig) -> None:
    project = await _project(signin, "Claims triage")
    assessment = await _assess(signin, project["id"])
    reviews = [
        _question("waiting", "2026-12-14"),  # 8 days before the fixed day
        _question("waiting", "2026-12-16"),  # 6 days
        _question("approved", "2026-12-01"),  # decided, so it is not waiting however old
    ]
    await _set_reviews(signin, signin.security_team, assessment["id"], reviews)
    signin.app.state.risk_source = replace(signin.app.state.risk_source, today=lambda: date(2026, 12, 22))

    summary = (await _portfolio(signin, signin.admin))["summary"]
    assert (summary["openQuestions"], summary["questionsOlderThanAWeek"]) == (2, 1), summary


async def test_saved_replies_name_what_is_not_tracked_and_sample_replies_do_not(rig: Rig, signin: SignInRig) -> None:
    project = await _project(signin, "Claims triage")
    await _add(signin, project["id"], likelihood=5, impact=5)  # in the high band, so the old count would read 1
    untracked = {"aboveAppetite", "documentsApproved", "openRisksChange", "aboveAppetiteChange"}
    untracked |= {"previousMedianDaysToSignOff"}

    portfolio = await _portfolio(signin, signin.admin)
    assert untracked <= set(portfolio.get("notTracked") or []), portfolio.get("notTracked")
    assert portfolio["summary"]["aboveAppetite"] == 0, "the high-band count is not an appetite"
    assert "medianDaysToSignOff" in portfolio["notTracked"], "no project is approved, so there is no median to show"
    hub = await _hub(signin, project["id"], signin.admin)
    # The hub's document counts come from the documents list, so only the appetite is left unmeasured.
    assert set(hub.get("notTracked") or []) == {"aboveAppetite"}, hub.get("notTracked")
    assert hub["stats"]["aboveAppetite"] == 0

    saved = signin.app.state.risk_source
    signin.app.state.risk_source = SampleRiskSource.from_file(Settings().risk_sample_file)
    try:
        sample = await _portfolio(signin, signin.admin)
    finally:
        signin.app.state.risk_source = saved
    assert sample.get("notTracked") is None, sample.get("notTracked")


async def test_counts_never_include_another_teams_rows(rig: Rig, signin: SignInRig) -> None:
    mine = await _project(signin, "Claims triage")
    await _add(signin, mine["id"])
    mine_assessment = await _assess(signin, mine["id"])
    await _set_reviews(signin, signin.security_team, mine_assessment["id"], [_question("waiting", "2026-12-20")])

    ops = {**signin.admin, "X-Team-Id": signin.ops_team}
    theirs = await _project(signin, "Payroll vendor", headers=ops)
    for _ in range(3):
        await _add_as(signin, theirs["id"], ops)
    theirs_assessment = await _assess(signin, theirs["id"], headers=ops)
    await _set_reviews(
        signin,
        signin.ops_team,
        theirs_assessment["id"],
        [_question("waiting", "2026-12-01"), _question("waiting", "2026-12-02")],
    )

    summary = (await _portfolio(signin, signin.admin))["summary"]
    assert (summary["openRisks"], summary["openQuestions"]) == (1, 1), summary
    hub = await _hub(signin, mine["id"], signin.admin)
    assert (hub["stats"]["risks"], hub["stats"]["openQuestions"], hub["stats"]["questionsWaitingOnProject"]) == (
        1,
        1,
        1,
    )
    other = (await _portfolio(signin, ops))["summary"]
    assert (other["openRisks"], other["openQuestions"]) == (3, 2), other


async def _add_as(signin: SignInRig, project_id: str, headers: dict[str, str]) -> None:
    made = await signin.public.post(f"{PROJECTS}/{project_id}/risks", json=_risk(), headers=headers)
    assert made.status_code == 201, made.text


async def test_each_business_line_counts_its_own_projects(rig: Rig, signin: SignInRig) -> None:
    team = signin.security_team
    approved = {  # project -> (line, days from the newest sign-off request to approval); an odd count per line
        "Cards one": ("Cards", 2),
        "Cards two": ("Cards", 5),
        "Cards three": ("Cards", 9),
        "Lending one": ("Lending", 5),
    }
    ids: dict[str, str] = {}
    for name in approved:
        ids[name] = (await _project(signin, name))["id"]
    # The risks go in before the approvals: a risk written to an approved project reopens it.
    for name, count in (("Cards one", 2), ("Lending one", 1)):
        for _ in range(count):
            await _add(signin, ids[name])
    for name, (line, days) in approved.items():
        await _set_project(
            signin, team, ids[name], business_line=line, status="approved",
            sign_off_requested_at=_at("2026-12-01"), approved_at=_at(f"2026-12-{1 + days:02d}"),
        )  # fmt: skip
    reopened = await _project(signin, "Cards reopened")
    await _set_project(
        signin, team, reopened["id"], business_line="Cards", status="changes_needed",
        sign_off_requested_at=_at("2026-12-01"), approved_at=None,
    )  # fmt: skip

    portfolio = await _portfolio(signin, signin.admin)
    lines = {row["name"]: row for row in portfolio["businessLines"]}
    assert {n: (r["projects"], r["openRisks"], r["medianDaysToSignOff"]) for n, r in lines.items()} == {
        "Cards": (4, 2, 5),
        "Lending": (1, 1, 5),
    }, lines
    # Across the four approved projects (2, 5, 5 and 9 days) the median is 5, and a measured median is not listed.
    assert portfolio["summary"]["medianDaysToSignOff"] == 5 and "medianDaysToSignOff" not in (
        portfolio.get("notTracked") or []
    ), portfolio

    # A risk written to an approved project reopens it and clears its approval time, so it leaves the median: Lending
    # has no sign-off left (null, not 0) and the four become three (2, 5 and 9).
    await _add(signin, ids["Lending one"])
    after = await _portfolio(signin, signin.admin)
    lending = next(row for row in after["businessLines"] if row["name"] == "Lending")
    assert (lending["openRisks"], lending["medianDaysToSignOff"]) == (2, None), lending
    assert after["summary"]["medianDaysToSignOff"] == 5, after["summary"]
