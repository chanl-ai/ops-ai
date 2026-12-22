"""AI Risk list paging, by failure mode: a page of a project's risks, assessments or activity repeating or skipping a
row of the page before it, or naming the wrong total; a paged request reaching an unknown project or another team's; a
caller loading a whole list by asking for a page larger than the install allows; a member without audit view reading
the project's activity because it is now a list; the register sorted by status listing a closed risk before an open one,
or a group out of newest-first order, once the page boundary falls inside it. Knowledge and agents are faked at the HTTP
edge; the platform app, its store and its database are real.

Pinned here, because the plan does not fix them: the page sits at `data.data` and its `Pagination` at
`data.pagination`, as on every ListQuery route. Not covered: activity past ACTIVITY_LIMIT entries."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from ops_service_kit import listing
from ops_service_kit.ids import new_id

from .conftest import SignInRig
from .test_risk_corpus import Kb, Rig  # pyright: ignore[reportPrivateUsage]
from .test_risk_projects import (  # pyright: ignore[reportPrivateUsage]
    PROJECTS,
    FakeAgents,
    _own_team,  # pyright: ignore[reportPrivateUsage]
    _wire,  # pyright: ignore[reportPrivateUsage]
)
from .test_risk_register import (  # pyright: ignore[reportPrivateUsage]
    _add,  # pyright: ignore[reportPrivateUsage]
    _assess,  # pyright: ignore[reportPrivateUsage]
    _in_security_team,  # pyright: ignore[reportPrivateUsage]
    _project,  # pyright: ignore[reportPrivateUsage]
)

LISTS = ("risks", "assessments", "activity")


@pytest.fixture
def stored(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPS_FLAGS", '["risk_area"]')
    monkeypatch.setenv("OPS_RISK_SOURCE", "stored")


@pytest.fixture
def rig(stored: None, signin: SignInRig) -> Rig:
    kb, agents = Kb(), FakeAgents()
    _wire(signin, kb, agents)
    return Rig(kb, agents)


@pytest.fixture
def max_two(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """An install whose largest page is 2. The sizes are read once per process, so the cache is cleared before the app
    is built (list this fixture before `rig`) and again after, so later tests see the defaults."""
    monkeypatch.setenv("OPS_PAGE_SIZE_MAX", "2")
    listing.page_sizes.cache_clear()
    yield
    listing.page_sizes.cache_clear()


async def _page(
    signin: SignInRig, project_id: str, tail: str, page: int, size: int, *, order: dict[str, str] | None = None
) -> dict[str, Any]:
    r = await signin.public.get(
        f"{PROJECTS}/{project_id}/{tail}",
        params={"page": page, "pageSize": size, **(order or {})},
        headers=signin.admin,
    )
    assert r.status_code == 200, (tail, r.text)
    body = r.json()["data"]
    assert "pagination" in body, (tail, "no pagination on the page", sorted(body))
    return body


async def _activity_ids(signin: SignInRig, project_id: str) -> list[str]:
    """The project's audit entries, newest first, read from the Audit page rather than the route under test. Every page
    is walked, because under `max_two` the Audit page is capped as well."""
    ids: list[str] = []
    for page in range(1, 100):
        r = await signin.public.get("/v1/audit", params={"page": page, "pageSize": 50}, headers=signin.admin)
        assert r.status_code == 200, r.text
        body = r.json()["data"]
        ids += [e["id"] for e in body["data"] if e.get("targetId") == project_id]
        if not body["pagination"]["hasNext"]:
            return ids
    raise AssertionError("the Audit page never reached its last page")


async def _seeded(signin: SignInRig, rows: int) -> tuple[str, dict[str, list[str]]]:
    """A project with `rows` risks and `rows` assessments, and the ids each list should show, newest first."""
    project = await _project(signin, "Claims triage")
    risks = [(await _add(signin, project["id"], title=f"Risk {n}"))["id"] for n in range(rows)]
    assessments = [(await _assess(signin, project["id"]))["id"] for _ in range(rows)]
    expected = {
        "risks": risks[::-1],
        "assessments": assessments[::-1],
        "activity": await _activity_ids(signin, project["id"]),
    }
    return project["id"], expected


async def test_each_page_follows_the_one_before_with_no_row_twice_or_missed_and_the_right_total(
    rig: Rig, signin: SignInRig
) -> None:
    project_id, expected = await _seeded(signin, 5)
    for tail in LISTS:
        want = expected[tail]
        assert len(want) >= 5, (tail, want)
        pages = -(-len(want) // 2)
        seen: list[str] = []
        for page in range(1, pages + 1):
            body = await _page(signin, project_id, tail, page, 2)
            assert len(body["data"]) <= 2, (tail, page, len(body["data"]))
            assert body["pagination"]["total"] == len(want), (tail, body["pagination"])
            seen += [row["id"] for row in body["data"]]
        assert seen == want, (tail, seen, want)


async def test_the_register_lists_open_risks_before_closed_newest_first_in_each_across_pages(
    rig: Rig, signin: SignInRig
) -> None:
    project = await _project(signin, "Claims triage")
    made: list[tuple[str, str]] = []  # (id, status), oldest first; every second risk is closed after it is added
    for n in range(5):
        risk = await _add(signin, project["id"], title=f"Risk {n}")
        closing = n % 2 == 1
        if closing:
            closed = await signin.public.post(
                f"{PROJECTS}/{project['id']}/risks/{risk['id']}/close",
                json={"revision": risk["revision"]},
                headers=signin.admin,
            )
            assert closed.status_code == 200, closed.text
        made.append((risk["id"], "closed" if closing else "open"))
    want = [r for r in reversed(made) if r[1] == "open"] + [r for r in reversed(made) if r[1] == "closed"]
    # The sort the console sends for the register tab. Page 2 holds the last open risk and the first closed one.
    order = {"sortBy": "status", "sortOrder": "desc"}
    seen: list[tuple[str, str]] = []
    for page in range(1, 4):
        body = await _page(signin, project["id"], "risks", page, 2, order=order)
        assert body["pagination"]["total"] == len(want), body["pagination"]
        seen += [(row["id"], row["status"]) for row in body["data"]]
    assert seen == want, (seen, want)


async def test_a_paged_request_for_an_unknown_project_or_another_teams_is_404(rig: Rig, signin: SignInRig) -> None:
    mine = await _project(signin, "Claims triage")
    await _add(signin, mine["id"])
    unknown = f"{mine['id'].split('_', 1)[0]}_{new_id('x').split('_', 1)[1]}"
    other = await _own_team(signin, f"paging-other@{signin.zone}", "admin")
    seen = {
        tail: [
            (
                await signin.public.get(
                    f"{PROJECTS}/{project}/{tail}", params={"page": 1, "pageSize": 2}, headers=headers
                )
            ).status_code
            for project, headers in ((unknown, signin.admin), (mine["id"], other))
        ]
        for tail in LISTS
    }
    assert seen == {tail: [404, 404] for tail in LISTS}, seen


async def test_a_page_larger_than_the_install_maximum_is_answered_at_the_maximum(
    max_two: None, rig: Rig, signin: SignInRig
) -> None:
    project_id, expected = await _seeded(signin, 3)
    for tail in LISTS:
        body = await _page(signin, project_id, tail, 1, 1000)
        assert (len(body["data"]), body["pagination"]["pageSize"]) == (2, 2), (tail, body["pagination"])
        assert body["pagination"]["total"] == len(expected[tail]), (tail, body["pagination"])


async def test_a_member_without_audit_view_is_refused_the_activity_list(rig: Rig, signin: SignInRig) -> None:
    project = await _project(signin, "Claims triage")
    await _add(signin, project["id"])
    role = await signin.public.post(
        "/v1/roles",
        json={"name": "Risk only", "permissions": [{"area": "risk", "action": "manage", "scope": "all"}]},
        headers=signin.admin,
    )
    assert role.status_code == 201, role.text
    only = await _in_security_team(signin, f"paging-risk-only@{signin.zone}", "viewer", role.json()["data"]["id"])
    params = {"page": 1, "pageSize": 2}
    risks = await signin.public.get(f"{PROJECTS}/{project['id']}/risks", params=params, headers=only)
    assert risks.status_code == 200, risks.text
    r = await signin.public.get(f"{PROJECTS}/{project['id']}/activity", params=params, headers=only)
    assert (r.status_code, r.json()["error"]["code"]) == (403, "admin_required"), r.text
