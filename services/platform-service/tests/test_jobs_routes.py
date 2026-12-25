"""The joined jobs routes (`/v1/jobs`), by failure mode: an owner service that does not answer in its time holding up
or emptying the whole list; every team's jobs listed to a person without the right in every team; a try again sent to
the owner a second time after it failed or went silent; a person of one team opening, trying again or listing another
team's job through the join; a job repeated or missed between two pages made of two owners; the sidebar's counts
missing an owner, or counting old failures; an owner that refuses the person its jobs read as one that is down; a
sign-in an owner no longer accepts read as that owner being down, so the person is never asked to sign in again. The
owner services are faked at the HTTP edge and answer as an owner does (their team's jobs only, newest first, the kit's
page shape); the platform app, its sign-in and its roles are real."""

from __future__ import annotations

import asyncio
import json
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
import sqlalchemy as sa

from ops_identity import ServiceClient, dev_service_signer
from ops_platform.store.tables import members
from ops_service_kit.settings import endpoint_env

from .conftest import DEMO_PASSWORD, SignInRig, seed_tx

JOBS = "/v1/jobs"
# The time each owner is given in these tests, and how long a slow owner takes to answer: far past it.
LIMIT_S = 0.3
SLOW_S = 3.0
OWNER_PAGE_MAX = 50


def _json(status: int, data: Any) -> httpx.Response:
    body = {"success": status < 400, **({"data": data} if status < 400 else {"error": data})}
    return httpx.Response(status, content=json.dumps(body).encode(), headers={"content-type": "application/json"})


def _ago(**passed: float) -> str:
    at = datetime.now(UTC) - timedelta(**passed)
    return at.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _job(job_id: str, team: str, *, state: str = "done", queued_hours_ago: float = 1.0, **more: Any) -> dict[str, Any]:
    """One job as its owner answers it. A done, failed or cancelled job finished half an hour after it was queued."""
    owner = job_id.split(":", 1)[0]
    finished = state in ("done", "failed", "cancelled")
    return {
        "id": job_id,
        "kind": "workflow_run" if owner == "agents" else "document_reading",
        "state": state,
        "stateReason": None,
        "subject": {"kind": "workflow" if owner == "agents" else "file", "id": f"sub_{job_id}", "name": job_id},
        "teamId": team,
        "teamName": team,
        "startedBy": None,
        "progress": None,
        "error": {"code": "step_failed", "message": "A step failed."} if state == "failed" else None,
        "queuedAt": _ago(hours=queued_hours_ago),
        "startedAt": _ago(hours=queued_hours_ago),
        "finishedAt": _ago(hours=queued_hours_ago - 0.5) if finished else None,
        "nextTryAt": None,
        "attempt": 1,
        "canRetry": state in ("failed", "stuck"),
        "canCancel": state in ("waiting", "running"),
        **more,
    }


@dataclass
class Call:
    method: str
    path: str
    params: dict[str, list[str]]
    authorization: str
    team: str | None


@dataclass
class FakeOwner:
    """One owner service's jobs routes, as the person: the list (the acting team's jobs, or every team's for
    `team=all`; `since` on finish times, unfinished jobs always; newest first by `queuedAt`, then `id`), one job, try
    again and stop, each 404 outside the job's team. `mode` makes it answer after `SLOW_S` (`slow`), 500 (`error`), 403
    (`forbidden`: the person may not read jobs there) or 401 (`signed_out`: it does not accept their sign-in)."""

    jobs: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])
    calls: list[Call] = field(default_factory=list[Call])
    mode: str = "up"

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        params = {k: request.url.params.get_list(k) for k in request.url.params}
        team = request.headers.get("x-team-id")
        self.calls.append(
            Call(request.method, request.url.path, params, request.headers.get("authorization", ""), team)
        )
        if self.mode == "slow":
            await asyncio.sleep(SLOW_S)
        if self.mode == "error":
            return _json(500, {"code": "internal_error", "message": "Something went wrong."})
        if self.mode == "forbidden":
            return _json(403, {"code": "role_required", "message": "You do not have access to this."})
        if self.mode == "signed_out":
            return _json(401, {"code": "unauthorized", "message": "Sign in again."})
        if request.url.path == JOBS:
            return _json(200, self._page(params, team))
        job_id = request.url.path.removeprefix(f"{JOBS}/").split("/")[0]
        found = next((j for j in self.jobs if j["id"] == job_id and j["teamId"] == team), None)
        if found is None:
            return _json(404, {"code": "not_found", "message": "Job not found."})
        return _json(200, found if request.method == "GET" else {**found, "state": "waiting"})

    def _page(self, params: dict[str, list[str]], acting: str | None) -> dict[str, Any]:
        def one(name: str) -> str | None:
            return params[name][0] if params.get(name) else None

        team, since, states, kinds = one("team") or acting, one("since"), params.get("state"), params.get("kind")
        rows = [
            j
            for j in self.jobs
            if (team == "all" or j["teamId"] == team)
            and (since is None or j["finishedAt"] is None or j["finishedAt"] >= since)
            and (not states or j["state"] in states)
            and (not kinds or j["kind"] in kinds)
        ]
        rows.sort(key=lambda j: (j["queuedAt"], j["id"]), reverse=True)
        page, size = int(one("page") or 1), min(int(one("pageSize") or 20), OWNER_PAGE_MAX)
        pages = max(1, -(-len(rows) // size))
        return {
            "data": rows[(page - 1) * size : page * size],
            "pagination": {
                "page": page,
                "pageSize": size,
                "total": len(rows),
                "totalPages": pages,
                "hasNext": page < pages,
                "hasPrev": page > 1,
            },
            "counts": {
                "byState": dict(Counter(j["state"] for j in rows)),
                "byKind": dict(Counter(j["kind"] for j in rows)),
            },
            "unreachable": [],
        }

    def sent(self, method: str) -> list[str]:
        return [c.path for c in self.calls if c.method == method]


@dataclass
class Owners:
    agents: FakeOwner
    documents: FakeOwner


@pytest.fixture
def two_owners(monkeypatch: pytest.MonkeyPatch) -> None:
    """Before `signin` builds the app, which reads its settings then: two owners, each given `LIMIT_S`."""
    monkeypatch.setenv("OPS_JOBS_OWNERS", '["agents", "documents"]')
    monkeypatch.setenv("OPS_JOBS_OWNER_TIMEOUT_S", str(LIMIT_S))
    monkeypatch.setenv(endpoint_env("documents"), "http://127.0.0.1:1")


@pytest.fixture
def owners(two_owners: None, signin: SignInRig) -> Owners:
    """The clients the jobs routes call each owner with, by owner name, replaced by fakes."""
    faked = Owners(FakeOwner(), FakeOwner())

    def client(audience: str, handler: FakeOwner) -> ServiceClient:
        http = httpx.AsyncClient(base_url=f"http://{audience}", transport=httpx.MockTransport(handler))
        return ServiceClient(http, dev_service_signer(), "platform", audience)

    signin.app.state.jobs_owner_clients = {
        "agents": client("agents", faked.agents),
        "documents": client("documents", faked.documents),
    }
    return faked


async def _one_team_admin(signin: SignInRig, email: str) -> tuple[dict[str, str], str]:
    """The headers of an admin of one new team who sends no team header, and that team's id."""
    user = await signin.person(email, role="admin")
    async with seed_tx(signin.engine, signin.tenant) as c:
        team = (await c.execute(sa.select(members.c.team_id).where(members.c.user_id == user))).scalar_one()
    r = await signin.public.post("/v1/auth/sign-in", json={"email": email, "password": DEMO_PASSWORD})
    return {"Authorization": f"Bearer {r.json()['data']['token']}"}, team


async def test_a_silent_service_is_named_and_the_rest_is_listed(owners: Owners, signin: SignInRig) -> None:
    owners.agents.jobs = [_job("agents:run_1", signin.security_team)]
    owners.documents.jobs = [_job("documents:reading:1", signin.security_team)]
    owners.documents.mode = "slow"
    r = await signin.public.get(JOBS, headers=signin.admin)
    assert r.status_code == 200, r.text
    page = r.json()["data"]
    assert owners.documents.sent("GET") == [JOBS], "the silent owner was asked"
    assert (page["unreachable"], page["sources"]) == (["documents"], ["agents", "documents"]), page
    assert [j["id"] for j in page["data"]] == ["agents:run_1"], page
    assert page["pagination"]["total"] == 1, page


async def test_all_teams_needs_the_right_in_every_team(owners: Owners, signin: SignInRig) -> None:
    owners.agents.jobs = [
        _job("agents:run_sec", signin.security_team),
        _job("agents:run_ops", signin.ops_team, queued_hours_ago=2),
    ]
    one_team, _ = await _one_team_admin(signin, f"jobs-one-team@{signin.zone}")
    refused = await signin.public.get(JOBS, params={"team": "all"}, headers=one_team)
    assert refused.status_code == 403, refused.text
    assert (owners.agents.calls, owners.documents.calls) == ([], []), "an owner was asked before the right was checked"
    # The rig's admin holds Admin in every team, so activity.view in every team.
    everywhere = await signin.public.get(JOBS, params={"team": "all"}, headers=signin.admin)
    assert everywhere.status_code == 200, everywhere.text
    assert [j["id"] for j in everywhere.json()["data"]["data"]] == ["agents:run_sec", "agents:run_ops"]
    assert [c.params.get("team") for c in owners.agents.calls + owners.documents.calls] == [["all"], ["all"]]


@pytest.mark.parametrize("mode", ["error", "slow"])
async def test_a_retry_is_sent_once(owners: Owners, signin: SignInRig, mode: str) -> None:
    owners.agents.jobs = [_job("agents:run_1", signin.security_team, state="failed")]
    owners.agents.mode = mode
    r = await signin.public.post(f"{JOBS}/agents:run_1/retry", headers=signin.admin)
    assert r.status_code == 503, r.text
    assert owners.agents.sent("POST") == [f"{JOBS}/agents:run_1/retry"], owners.agents.calls
    assert owners.documents.calls == [], "the retry went to an owner the id does not name"


async def test_another_teams_person_reaches_the_owner_as_themselves(owners: Owners, signin: SignInRig) -> None:
    owners.agents.jobs = [_job("agents:run_a", signin.security_team, state="failed")]
    mine = await signin.public.get(JOBS, headers=signin.admin)
    assert mine.status_code == 200, mine.text
    assert [j["id"] for j in mine.json()["data"]["data"]] == ["agents:run_a"], mine.text
    other, other_team = await _one_team_admin(signin, f"jobs-other-team@{signin.zone}")
    owners.agents.calls.clear()
    listed = await signin.public.get(JOBS, headers=other)
    opened = await signin.public.get(f"{JOBS}/agents:run_a", headers=other)
    retried = await signin.public.post(f"{JOBS}/agents:run_a/retry", headers=other)
    assert (listed.status_code, listed.json()["data"]["data"]) == (200, []), listed.text
    for refused in (opened, retried):
        assert (refused.status_code, refused.json()["error"]["code"]) == (404, "not_found"), refused.text
    # Each call reached the owner with that person's own sign-in and the team the platform resolved for them.
    assert [(c.method, c.authorization, c.team) for c in owners.agents.calls] == [
        ("GET", other["Authorization"], other_team),
        ("GET", other["Authorization"], other_team),
        ("POST", other["Authorization"], other_team),
    ], owners.agents.calls


async def test_two_owners_make_one_list_newest_first_with_no_repeat_between_pages(
    owners: Owners, signin: SignInRig
) -> None:
    team = signin.security_team
    # One time for every row, so only the queued times below order them; two rows share a time, which the id settles.
    tie = _ago(hours=3)
    owners.agents.jobs = [
        _job("agents:run_1", team, queued_hours_ago=1),
        _job("agents:run_2", team, queuedAt=tie),
        _job("agents:run_3", team, queued_hours_ago=5),
    ]
    owners.documents.jobs = [
        _job("documents:reading:1", team, queued_hours_ago=2),
        _job("documents:reading:2", team, queuedAt=tie),
    ]
    pages: list[dict[str, Any]] = []
    for number in (1, 2, 3):
        r = await signin.public.get(JOBS, params={"page": number, "pageSize": 2}, headers=signin.admin)
        assert r.status_code == 200, r.text
        pages.append(r.json()["data"])
    assert [[j["id"] for j in page["data"]] for page in pages] == [
        ["agents:run_1", "documents:reading:1"],
        ["documents:reading:2", "agents:run_2"],
        ["agents:run_3"],
    ]
    assert [(p["pagination"]["total"], p["pagination"]["hasNext"]) for p in pages] == [(5, True), (5, True), (5, False)]
    assert pages[0]["counts"]["byKind"] == {"workflow_run": 3, "document_reading": 2}, pages[0]["counts"]


async def test_counts_add_the_owners_recent_failures_and_name_a_silent_one(owners: Owners, signin: SignInRig) -> None:
    team = signin.security_team
    owners.agents.jobs = [
        _job("agents:run_running", team, state="running"),
        _job("agents:run_stuck", team, state="stuck", queued_hours_ago=96),
        _job("agents:run_failed", team, state="failed", queued_hours_ago=2),
        # Failed three days ago: not one of the last 24 hours' failures.
        _job("agents:run_old", team, state="failed", queued_hours_ago=72),
        _job("agents:run_done", team, state="done"),
    ]
    owners.documents.jobs = [
        _job("documents:reading:running", team, state="running"),
        _job("documents:reading:failed_1", team, state="failed", queued_hours_ago=3),
        _job("documents:reading:failed_2", team, state="failed", queued_hours_ago=4),
    ]
    both = await signin.public.get(f"{JOBS}/counts", headers=signin.admin)
    assert both.status_code == 200, both.text
    assert both.json()["data"] == {"running": 2, "failed": 3, "stuck": 1, "unreachable": []}
    owners.documents.mode = "slow"
    one = await signin.public.get(f"{JOBS}/counts", headers=signin.admin)
    assert one.status_code == 200, one.text
    assert one.json()["data"] == {"running": 1, "failed": 1, "stuck": 1, "unreachable": ["documents"]}


async def test_an_owner_that_refuses_the_person_adds_nothing_and_is_not_named_down(
    owners: Owners, signin: SignInRig
) -> None:
    owners.agents.jobs = [_job("agents:run_1", signin.security_team)]
    owners.documents.jobs = [_job("documents:reading:1", signin.security_team)]
    owners.documents.mode = "forbidden"
    r = await signin.public.get(JOBS, headers=signin.admin)
    assert r.status_code == 200, r.text
    page = r.json()["data"]
    assert owners.documents.sent("GET") == [JOBS], "the refusing owner was asked"
    assert (page["unreachable"], page["sources"]) == ([], ["agents", "documents"]), page
    assert [j["id"] for j in page["data"]] == ["agents:run_1"], page
    assert (page["pagination"]["total"], page["counts"]["byKind"]) == (1, {"workflow_run": 1}), page


async def test_a_sign_in_an_owner_does_not_accept_answers_401_not_a_service_that_is_down(
    owners: Owners, signin: SignInRig
) -> None:
    # Named unreachable, the page says the service could not be reached and the person is never sent to sign in.
    owners.agents.jobs = [_job("agents:run_1", signin.security_team, state="running")]
    owners.documents.jobs = [_job("documents:reading:1", signin.security_team)]
    owners.documents.mode = "signed_out"
    listed = await signin.public.get(JOBS, headers=signin.admin)
    counted = await signin.public.get(f"{JOBS}/counts", headers=signin.admin)
    assert owners.documents.sent("GET") == [JOBS, JOBS], "the owner was not asked for the list and the counts"
    assert (listed.status_code, counted.status_code) == (401, 401), (listed.text, counted.text)
    for refused in (listed, counted):
        assert refused.json().get("data") is None and "agents:run_1" not in refused.text, refused.text
