"""Background jobs in the client and in `opsai jobs`, by failure mode: a filter that never reaches the joined list or
a caller who cannot tell an incomplete list, a verb sent to the wrong route in either client, a listing that hides a
service that could not be reached or acts in a team named "all", and a refused retry that exits 0 or is sent twice."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest
from ops_ai import AsyncOpsAI, OpsAI
from ops_ai.cli import main

BASE = "https://ops.test"
RUN = {
    "id": "agents:run_1",
    "kind": "workflow_run",
    "state": "failed",
    "stateReason": None,
    "subject": {"kind": "workflow", "id": "wf_refund", "name": "Refund"},
    "teamId": "team_a",
    "teamName": "Claims",
    "startedBy": {"id": "usr_1", "name": "Dana"},
    "progress": None,
    "error": {"code": "tool_failed", "message": "A step could not reach an app."},
    "queuedAt": "2026-12-24T09:00:00Z",
    "startedAt": "2026-12-24T09:00:01Z",
    "finishedAt": "2026-12-24T09:00:09Z",
    "nextTryAt": None,
    "attempt": 1,
    "canRetry": True,
    "canCancel": False,
}
SYNC = {
    **RUN,
    "id": "kb:run_7",
    "kind": "knowledge_sync",
    "subject": {"kind": "source", "id": "src_1", "name": "Fees site"},
    "teamId": "team_b",
    "teamName": "Billing",
}
PAGE = {
    "data": [RUN, SYNC],
    "pagination": {"page": 2, "pageSize": 10, "total": 12, "hasNext": False},
    "counts": {"byState": {"failed": 12}, "byKind": {"workflow_run": 11, "knowledge_sync": 1}},
    "unreachable": ["documents"],
    "sources": ["agents", "kb"],
}
TOTALS = {"running": 2, "failed": 1, "stuck": 0, "unreachable": []}


def answering(seen: list[httpx.Request], status: int = 200, error: dict[str, Any] | None = None) -> Any:
    def handler(r: httpx.Request) -> httpx.Response:
        seen.append(r)
        if error:
            return httpx.Response(status, json={"success": False, "error": error})
        path = r.url.path.removeprefix("/api/platform")
        data = PAGE if path == "/v1/jobs" else TOTALS if path == "/v1/jobs/counts" else RUN
        return httpx.Response(status, json={"success": True, "data": data})

    return handler


def test_a_job_list_sends_its_filters_to_the_joined_list_and_keeps_what_could_not_be_reached() -> None:
    seen: list[httpx.Request] = []
    ops = OpsAI(
        api_key="ok", base_url=BASE, team="team_a", http=httpx.Client(transport=httpx.MockTransport(answering(seen)))
    )
    found = ops.jobs.list(
        state=["failed", "stuck"],
        kind=["workflow_run"],
        team="all",
        since="2026-12-01T00:00:00Z",
        search="refund",
        page=2,
        page_size=10,
    )
    asked = seen[0].url
    assert (len(seen), seen[0].method, asked.path) == (1, "GET", "/api/platform/v1/jobs")
    assert asked.params.get_list("state") == ["failed", "stuck"]
    assert asked.params.get_list("kind") == ["workflow_run"]
    assert {k: asked.params[k] for k in ("team", "since", "search", "page", "pageSize")} == {
        "team": "all",
        "since": "2026-12-01T00:00:00Z",
        "search": "refund",
        "page": "2",
        "pageSize": "10",
    }
    assert [(j["id"], j["state"], j["subject"]["name"]) for j in found["data"]] == [
        ("agents:run_1", "failed", "Refund"),
        ("kb:run_7", "failed", "Fees site"),
    ]
    assert found["unreachable"] == ["documents"]
    assert found["counts"]["byState"] == {"failed": 12}


def test_each_job_verb_reaches_its_own_route_in_both_clients() -> None:
    want = [
        ("GET", "/v1/jobs/agents:run_1"),
        ("POST", "/v1/jobs/agents:run_1/retry"),
        ("POST", "/v1/jobs/agents:run_1/cancel"),
        ("GET", "/v1/jobs/counts"),
    ]

    def routes(seen: list[httpx.Request]) -> list[tuple[str, str]]:
        return [(r.method, r.url.path.removeprefix("/api/platform")) for r in seen]

    seen: list[httpx.Request] = []
    ops = OpsAI(
        api_key="ok", base_url=BASE, team="team_a", http=httpx.Client(transport=httpx.MockTransport(answering(seen)))
    )
    answers = [ops.jobs.get("agents:run_1"), ops.jobs.retry("agents:run_1"), ops.jobs.cancel("agents:run_1")]
    assert [a["id"] for a in answers] == ["agents:run_1"] * 3
    assert ops.jobs.counts() == TOTALS
    assert routes(seen) == want

    seen_async: list[httpx.Request] = []

    async def run() -> Any:
        http = httpx.AsyncClient(transport=httpx.MockTransport(answering(seen_async)))
        async with AsyncOpsAI(api_key="ok", base_url=BASE, team="team_a", http=http) as aops:
            await aops.jobs.get("agents:run_1")
            await aops.jobs.retry("agents:run_1")
            await aops.jobs.cancel("agents:run_1")
            return await aops.jobs.counts()

    assert asyncio.run(run()) == TOTALS
    assert routes(seen_async) == want


def _cli(monkeypatch: pytest.MonkeyPatch, handler: Any) -> None:
    """`opsai` with a key and team from the environment, every call answered by `handler`."""

    class Answering(OpsAI):
        def _setup(self, config: Any, http: Any) -> None:
            super()._setup(config, http or httpx.Client(transport=httpx.MockTransport(handler)))

    monkeypatch.setattr("ops_ai._cli.common.OpsAI", Answering)
    monkeypatch.setenv("OPS_API_KEY", "ok_test")
    monkeypatch.setenv("OPS_BASE_URL", BASE)
    monkeypatch.setenv("OPS_TEAM", "team_a")


def test_jobs_list_prints_a_row_per_job_and_names_the_service_it_could_not_reach(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[httpx.Request] = []
    _cli(monkeypatch, answering(seen))
    assert main(["jobs", "list", "--state", "failed", "--kind", "workflow_run", "--team", "all"]) == 0
    asked = seen[0]
    assert asked.url.path == "/api/platform/v1/jobs"
    assert asked.url.params.get_list("state") == ["failed"]
    assert asked.url.params.get_list("kind") == ["workflow_run"]
    # `--team all` asks for every team's jobs; the person still acts in their own team, never in one named "all".
    assert (asked.url.params.get("team"), asked.headers["X-Team-Id"]) == ("all", "team_a")
    out = capsys.readouterr()
    rows = out.out.strip().splitlines()
    assert len(rows) == 2, out.out
    want = [
        ("agents:run_1", "failed", "workflow_run", "Refund", "Claims"),
        ("kb:run_7", "failed", "knowledge_sync", "Fees site", "Billing"),
    ]
    for row, words in zip(rows, want, strict=True):
        assert all(word in row for word in words), row
    # The list is incomplete: the line goes to stderr, so the rows on stdout stay what a script reads.
    assert "documents could not be reached" in out.err


def test_a_refused_job_retry_exits_3_with_the_servers_words_and_is_sent_once(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[httpx.Request] = []
    refused = {"code": "job_not_failed", "message": "Only a failed or stuck job is tried again.", "status": 409}
    _cli(monkeypatch, answering(seen, status=409, error=refused))
    assert main(["jobs", "retry", "agents:run_1"]) == 3
    assert capsys.readouterr().err.strip() == "job_not_failed: Only a failed or stuck job is tried again."
    assert [(r.method, r.url.path) for r in seen] == [("POST", "/api/platform/v1/jobs/agents:run_1/retry")]
