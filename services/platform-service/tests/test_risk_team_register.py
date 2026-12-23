"""The team-wide risk register (GET /v1/risk/register) and the saved Portfolio's trend and attention list, by failure
mode: a filter, preset count or heat-map cell that disagrees with the rows it counts; a score sort that is not the
residual-else-inherent score or repeats and drops rows between pages; another team's risks in the register or its
counts; a sample install answering the register with rows; a trend that miscounts what was opened and closed this week;
an attention list that misses an overdue or unmitigated high risk or lists one that is closed or has a plan. The
platform app, its store and its database are real; Knowledge and agents are faked at the HTTP edge."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from .conftest import SignInRig
from .test_risk_projects import PROJECTS, _own_team  # pyright: ignore[reportPrivateUsage]
from .test_risk_register import (  # pyright: ignore[reportPrivateUsage]
    _add,  # pyright: ignore[reportPrivateUsage]
    _project,  # pyright: ignore[reportPrivateUsage]
    _rows,  # pyright: ignore[reportPrivateUsage]
    rig,  # noqa: F401  # pyright: ignore[reportUnusedImport]  (a fixture, used by name)
    sample_source,  # noqa: F401  # pyright: ignore[reportUnusedImport]  (a fixture, used by name)
    stored,  # noqa: F401  # pyright: ignore[reportUnusedImport]  (a fixture, used by name)
)

REGISTER = "/v1/risk/register"


async def _close(signin: SignInRig, project_id: str, risk: dict[str, Any]) -> None:
    r = await signin.public.post(
        f"{PROJECTS}/{project_id}/risks/{risk['id']}/close", json={"revision": risk["revision"]}, headers=signin.admin
    )
    assert r.status_code == 200, r.text


async def _filled(signin: SignInRig) -> dict[str, str]:
    """Two projects and five risks: scores 25, 9, 4 (residual 2x2 under inherent 4x5), 3 (closed) and 1, in cells
    5x5, 3x3, 2x2, 1x3 and 1x1, each score different so a sort has one right order."""
    claims, payroll = await _project(signin, "Claims triage"), await _project(signin, "Payroll vendor")
    made = {
        "worst": await _add(
            signin, claims["id"], title="Worst", category="Fairness", origin="third_party", likelihood=5, impact=5
        ),
        "middle": await _add(signin, claims["id"], title="Middle", likelihood=3, impact=3),
        "treated": await _add(
            signin, claims["id"], title="Treated", likelihood=4, impact=5, residualLikelihood=2, residualImpact=2
        ),
        "done": await _add(signin, claims["id"], title="Done", likelihood=1, impact=3),
        "other": await _add(signin, payroll["id"], title="Other", category="Vendor dependency", likelihood=1, impact=1),
    }
    await _close(signin, claims["id"], made["done"])
    return {k: v["title"] for k, v in made.items()}


async def _get(
    signin: SignInRig, params: dict[str, Any] | list[tuple[str, str]], headers: Any = None
) -> httpx.Response:
    return await signin.public.get(REGISTER, params=params, headers=headers or signin.admin)


@pytest.mark.usefixtures("rig")
async def test_the_register_filters_facets_heat_map_and_presets_count_the_rows_they_filter(signin: SignInRig) -> None:
    await _filled(signin)
    everything = await _get(signin, {})
    assert sorted(r["title"] for r in _rows(everything)) == ["Done", "Middle", "Other", "Treated", "Worst"]
    assert {r["title"]: r["projectName"] for r in _rows(everything)}["Other"] == "Payroll vendor"
    facets = everything.json()["data"]["facets"]
    # Presets and the heat map come in the same answer; the treated risk sits in its residual cell, not 4x5.
    assert facets["status"] == {"open": 4, "closed": 1}, facets
    assert facets["band"] == {"high": 1, "medium": 1, "low": 3}, facets
    assert facets["cell"] == {"5x5": 1, "3x3": 1, "2x2": 1, "1x3": 1, "1x1": 1}, facets
    high = await _get(signin, {"band": "high"})
    assert [r["title"] for r in _rows(high)] == ["Worst"], high.text
    # A facet leaves out its own filter, so picking High keeps the other bands' counts, and narrows the heat map.
    assert high.json()["data"]["facets"]["band"] == {"high": 1, "medium": 1, "low": 3}, high.text
    assert high.json()["data"]["facets"]["cell"] == {"5x5": 1}, high.text
    cell = await _get(signin, {"cell": "2x2", "status": "open"})
    assert [r["title"] for r in _rows(cell)] == ["Treated"], cell.text
    several = await _get(signin, [("cell", "3x3"), ("cell", "1x1")])
    assert sorted(r["title"] for r in _rows(several)) == ["Middle", "Other"], several.text
    by_project = await _get(signin, {"search": "payroll"})
    assert [r["title"] for r in _rows(by_project)] == ["Other"], by_project.text
    refused = await _get(signin, {"cell": "6x1"})
    assert (refused.status_code, refused.json()["error"]["code"]) == (400, "validation_failed"), refused.text


@pytest.mark.usefixtures("rig")
async def test_sorting_by_score_orders_on_the_residual_else_inherent_score_and_pages_neither_repeat_nor_drop(
    signin: SignInRig,
) -> None:
    await _filled(signin)
    high_first = await _get(signin, {"sortBy": "score", "sortOrder": "desc"})
    assert [r["title"] for r in _rows(high_first)] == ["Worst", "Middle", "Treated", "Done", "Other"], high_first.text
    low_first = await _get(signin, {"sortBy": "score", "sortOrder": "asc"})
    assert [r["title"] for r in _rows(low_first)] == ["Other", "Done", "Treated", "Middle", "Worst"], low_first.text
    seen: list[str] = []
    for page in (1, 2, 3):
        got = await _get(signin, {"sortBy": "score", "sortOrder": "desc", "page": page, "pageSize": 2})
        seen += [r["title"] for r in _rows(got)]
    assert seen == ["Worst", "Middle", "Treated", "Done", "Other"], seen


@pytest.mark.usefixtures("rig")
async def test_another_teams_risks_are_in_neither_the_register_nor_its_counts(signin: SignInRig) -> None:
    await _filled(signin)
    other = await _own_team(signin, f"risk-register-other@{signin.zone}", "admin")
    theirs = await _get(signin, {}, other)
    assert _rows(theirs) == [] and theirs.json()["data"]["facets"]["status"] == {}, theirs.text
    mine = await _get(signin, {})
    named = await _get(signin, {"projectId": _rows(mine)[0]["projectId"]}, other)
    assert _rows(named) == [], named.text


@pytest.mark.usefixtures("sample_source")
async def test_a_sample_install_refuses_the_register_with_409(signin: SignInRig) -> None:
    r = await _get(signin, {})
    assert (r.status_code, r.json()["error"]["code"]) == (409, "sample_source"), r.text


@pytest.mark.usefixtures("rig")
async def test_the_trend_counts_this_weeks_opened_and_closed_risks_and_attention_lists_what_is_owed(
    signin: SignInRig,
) -> None:
    project = await _project(signin, "Claims triage")
    await _add(signin, project["id"], title="Late plan", likelihood=2, impact=2, dueOn="2020-01-01")
    await _add(signin, project["id"], title="No plan", likelihood=5, impact=5)
    await _add(signin, project["id"], title="Has plan", likelihood=5, impact=5, mitigation="Human review first")
    gone = await _add(signin, project["id"], title="Closed late", likelihood=5, impact=5, dueOn="2020-01-01")
    await _close(signin, project["id"], gone)
    trend = await signin.public.get("/v1/risk/portfolio", params={"weeks": 4}, headers=signin.admin)
    held = trend.json()["data"]
    assert [(w["opened"], w["closed"]) for w in held["weeks"]] == [(0, 0), (0, 0), (0, 0), (4, 1)], held["weeks"]
    owed = {(a["kind"], a["title"]) for a in held["attention"]}
    assert owed == {("mitigation_overdue", "Late plan"), ("high_no_mitigation", "No plan")}, held["attention"]
    overdue = next(a for a in held["attention"] if a["kind"] == "mitigation_overdue")
    assert overdue["projectId"] == project["id"] and "days late" in overdue["detail"], overdue
    assert held["attention"][0]["kind"] == "mitigation_overdue", "overdue mitigations are listed before the rest"
