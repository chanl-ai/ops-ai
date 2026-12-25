"""Workflow runs as jobs (`/v1/jobs`), by failure mode: try again on a failed run starts it over or is refused; an API
key scoped to one workflow lists another workflow's runs; a person of another team lists, opens or tries again this
team's run; a failed run's job shows the raw error text; a run that waits for a person reads as work in progress; a
member of one team lists every team's runs; a failed run's job shows what the failing system answered, kept beside the
run's code; a run failed with a code that has no sentence shows the stored code, which may be raw text."""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_contracts.errors import CODES
from ops_engine.store.tables import engine_runs, engine_steps, engine_work
from ops_service_kit.jobs import UNKNOWN_ERROR_MESSAGE
from tests.api.test_action_roles import OUTSIDER, live_run, stack  # noqa: F401  # pyright: ignore[reportUnusedImport]
from tests.api.test_background import account_admin
from tests.api.test_run_redrive import ended
from tests.engine.test_lifecycle_rights import BUILDER, TENANT, unowned_live

Stack = tuple[AsyncClient, AsyncEngine]

# The key platform-service introspects as scoped to the workflow `refunds` (the stack's `introspect`).
REFUNDS_KEY = {"X-API-Key": "ok_ops.wf", "X-Team-Id": "team_ops"}
# What a failing system answered, as the engine stores it on the run.
RAW = "ConnectionError: https://core.bank.test/refunds answered 500 <html>account 4471-9902 not found</html>"


def job(run_id: str) -> str:
    return f"agents:{run_id}"


async def listed(c: AsyncClient, who: dict[str, str]) -> dict[str, Any]:
    r = await c.get("/v1/jobs", headers=who)
    assert r.status_code == 200, r.text
    page: dict[str, Any] = r.json()["data"]
    return page


async def recorded(engine: AsyncEngine, run_id: str, node: str, port: str) -> None:
    """One finished attempt of `node` in the run's journal, as the worker records it."""
    async with engine.begin() as conn:
        await conn.execute(
            engine_steps.insert().values(
                run_id=run_id,
                node_id=node,
                iteration=0,
                attempt=1,
                tenant_id=TENANT,
                status="ok",
                effects="read",
                key=f"{run_id}:{node}:0:1",
                port=port,
                output={},
                started_at=f"2026-01-01T00:00:0{1 if port == 'error' else 0}Z",
                finished_at="2026-01-01T00:00:02Z",
            )
        )


async def test_a_failed_run_is_tried_again_from_its_failed_step(stack: Stack) -> None:  # noqa: F811
    # Try again on a Failed run is the engine's redrive: the engine's retry takes a Stuck run only and refuses this
    # one, and a new run would send again what the recorded steps already did.
    c, engine = stack
    await unowned_live(engine, "refunds", by="seed")
    run_id = await ended(c, engine, 1, "failed", "tool_failed")
    failure = {"kind": "upstream", "code": "tool_failed", "step": {"id": "fields"}}
    async with engine.begin() as conn:
        await conn.execute(engine_runs.update().where(engine_runs.c.id == run_id).values(failure=failure))
    await recorded(engine, run_id, "start", "payload")
    await recorded(engine, run_id, "fields", "error")
    r = await c.post(f"/v1/jobs/{job(run_id)}/retry", headers=BUILDER)
    assert r.status_code == 200, r.text
    again = r.json()["data"]
    assert (again["id"], again["error"], again["canRetry"]) == (job(run_id), None, False), again
    assert again["state"] in ("waiting", "running"), again
    async with engine.connect() as conn:
        runs = (await conn.execute(sa.select(engine_runs.c.id, engine_runs.c.status))).all()
        steps = (await conn.execute(sa.select(engine_steps.c.node_id, engine_steps.c.status))).all()
        work = (await conn.execute(sa.select(engine_work.c.kind).where(engine_work.c.status == "queued"))).scalars()
        queued = list(work)
    assert [(row.id, row.status) for row in runs] == [(run_id, "queued")], "a second run, or the run was not queued"
    # The step before the failure keeps its record and is not run again; the failed step is set aside to run again.
    assert {row.node_id: row.status for row in steps} == {"start": "ok", "fields": "redriven"}, steps
    assert queued == ["retry"], queued


async def test_a_scoped_key_lists_only_its_workflow(stack: Stack) -> None:  # noqa: F811
    c, engine = stack
    await unowned_live(engine, "refunds", by="seed")
    await unowned_live(engine, "payouts", by="seed")
    mine = (await c.post("/v1/runs", json=live_run(1), headers=BUILDER)).json()["data"]["runId"]
    other = (await c.post("/v1/runs", json=live_run(2) | {"workflowId": "payouts"}, headers=BUILDER)).json()["data"][
        "runId"
    ]
    everyone = await listed(c, BUILDER)
    assert {j["id"] for j in everyone["data"]} == {job(mine), job(other)}, everyone
    page = await listed(c, REFUNDS_KEY)
    assert [(j["id"], j["subject"]["id"]) for j in page["data"]] == [(job(mine), "refunds")], page
    # The totals count what the key reaches, or they tell it how much work another workflow has.
    assert (page["pagination"]["total"], page["counts"]["byKind"]) == (1, {"workflow_run": 1}), page
    opened = await c.get(f"/v1/jobs/{job(other)}", headers=REFUNDS_KEY)
    assert opened.status_code == 404, opened.text


async def test_another_teams_person_neither_lists_opens_nor_retries_the_run(stack: Stack) -> None:  # noqa: F811
    c, engine = stack
    await unowned_live(engine, "refunds", by="seed")
    run_id = await ended(c, engine, 1, "failed", "tool_failed")
    own = await listed(c, BUILDER)
    assert [(j["id"], j["teamId"]) for j in own["data"]] == [(job(run_id), "team_ops")], own
    theirs = await listed(c, OUTSIDER)
    assert (theirs["data"], theirs["pagination"]["total"], theirs["counts"]["byState"]) == ([], 0, {}), theirs
    opened = await c.get(f"/v1/jobs/{job(run_id)}", headers=OUTSIDER)
    retried = await c.post(f"/v1/jobs/{job(run_id)}/retry", headers=OUTSIDER)
    assert (opened.status_code, retried.status_code) == (404, 404), (opened.text, retried.text)
    async with engine.connect() as conn:
        status = (await conn.execute(sa.select(engine_runs.c.status).where(engine_runs.c.id == run_id))).scalar_one()
    assert status == "failed", "the other team's try again queued the run"


async def test_a_failed_run_shows_its_code_and_none_of_its_error_text(stack: Stack) -> None:  # noqa: F811
    c, engine = stack
    await unowned_live(engine, "refunds", by="seed")
    run_id = await ended(c, engine, 1, "failed", "tool_failed")
    async with engine.begin() as conn:
        await conn.execute(engine_runs.update().where(engine_runs.c.id == run_id).values(error=RAW))
    one = await c.get(f"/v1/jobs/{job(run_id)}", headers=BUILDER)
    assert one.status_code == 200, one.text
    found = one.json()["data"]
    assert (found["state"], found["error"]["code"]) == ("failed", "tool_failed"), found
    assert len(found["error"]["message"]) > 10, found
    many = await c.get("/v1/jobs", headers=BUILDER)
    for part in ("ConnectionError", "core.bank.test", "4471-9902", "<html>"):
        assert part not in one.text and part not in many.text, part


async def test_a_failed_run_shows_nothing_kept_beside_its_code(stack: Stack) -> None:  # noqa: F811
    # The run's failure record keeps what the failing system said for the builder, next to the code.
    c, engine = stack
    await unowned_live(engine, "refunds", by="seed")
    run_id = await ended(c, engine, 1, "failed", "tool_failed")
    failure = {
        "kind": "upstream",
        "code": "tool_failed",
        "message": RAW,
        "userMessage": "Traceback: psycopg.OperationalError at db-7.internal",
        "retryable": False,
        "step": {"id": "fields", "name": "POST https://ledger.bank.test/v2 as svc_refunds"},
        "traceId": "trace_9f31c2",
        "details": {"body": "<soap:Fault>IBAN GB29NWBK60161331926819</soap:Fault>"},
    }
    async with engine.begin() as conn:
        await conn.execute(engine_runs.update().where(engine_runs.c.id == run_id).values(error=RAW, failure=failure))
    one = await c.get(f"/v1/jobs/{job(run_id)}", headers=BUILDER)
    many = await c.get("/v1/jobs", headers=BUILDER)
    assert (one.status_code, many.status_code) == (200, 200), (one.text, many.text)
    fixed = {"code": "tool_failed", "message": CODES["tool_failed"].user_message}
    assert one.json()["data"]["error"] == fixed, one.text
    assert [j["error"] for j in many.json()["data"]["data"]] == [fixed], many.text
    kept = ("ConnectionError", "core.bank.test", "4471-9902", "<html>", "Traceback", "psycopg", "db-7.internal")
    for part in (*kept, "ledger.bank.test", "svc_refunds", "trace_9f31c2", "soap:Fault", "GB29NWBK60161331926819"):
        assert part not in one.text and part not in many.text, part


async def test_a_failure_code_with_no_sentence_reads_unknown_and_is_not_sent(stack: Stack) -> None:  # noqa: F811
    # A code written before the error model, or by a newer engine, may be an exception's own text.
    c, engine = stack
    await unowned_live(engine, "refunds", by="seed")
    made_up = await ended(c, engine, 1, "failed", "zz_new_failure")
    raw_text = await ended(c, engine, 2, "failed", "KeyError: 'iban' in row 4471-9902 of core.bank.test")
    many = await c.get("/v1/jobs", headers=BUILDER)
    assert many.status_code == 200, many.text
    unknown = {"code": "unknown", "message": UNKNOWN_ERROR_MESSAGE}
    assert {j["id"]: j["error"] for j in many.json()["data"]["data"]} == {
        job(made_up): unknown,
        job(raw_text): unknown,
    }, many.text
    replies = [many.text]
    for run_id in (made_up, raw_text):
        one = await c.get(f"/v1/jobs/{job(run_id)}", headers=BUILDER)
        assert (one.status_code, one.json()["data"]["error"]) == (200, unknown), one.text
        replies.append(one.text)
    for part in ("zz_new_failure", "KeyError", "iban", "4471-9902", "core.bank.test"):
        assert not any(part in reply for reply in replies), part


async def test_a_run_waiting_for_a_person_says_so(stack: Stack) -> None:  # noqa: F811
    # Without the reason, a run parked at a review reads like one a worker will pick up, and nobody decides it.
    c, engine = stack
    await unowned_live(engine, "refunds", by="seed")
    parked = (await c.post("/v1/runs", json=live_run(1), headers=BUILDER)).json()["data"]["runId"]
    fresh = (await c.post("/v1/runs", json=live_run(2), headers=BUILDER)).json()["data"]["runId"]
    waiting = {"node": "review", "iteration": 1, "interruptId": "i1", "payload": {"node": "review", "iteration": 1}}
    async with engine.begin() as conn:
        await conn.execute(
            engine_runs.update().where(engine_runs.c.id == parked).values(status="waiting", waiting=waiting)
        )
    at_review = await c.get(f"/v1/jobs/{job(parked)}", headers=BUILDER)
    not_started = await c.get(f"/v1/jobs/{job(fresh)}", headers=BUILDER)
    assert (at_review.status_code, not_started.status_code) == (200, 200), (at_review.text, not_started.text)
    assert (at_review.json()["data"]["state"], at_review.json()["data"]["stateReason"]) == ("waiting", "person")
    assert not_started.json()["data"]["stateReason"] != "person", not_started.text


async def test_every_teams_jobs_are_listed_only_by_who_reads_activity_in_every_team(stack: Stack) -> None:  # noqa: F811
    # A builder holds activity.view in their own team only; the workspace's admin holds it in every team.
    c, engine = stack
    await unowned_live(engine, "refunds", by="seed")
    ours = (await c.post("/v1/runs", json=live_run(1), headers=BUILDER)).json()["data"]["runId"]
    theirs = (await c.post("/v1/runs", json=live_run(2), headers=OUTSIDER)).json()["data"]["runId"]
    refused = await c.get("/v1/jobs", params={"team": "all"}, headers=BUILDER)
    assert refused.status_code == 403, refused.text
    assert refused.json()["error"]["code"] == "role_required", refused.text
    assert refused.json().get("data") is None and ours not in refused.text and theirs not in refused.text, refused.text
    every = await c.get("/v1/jobs", params={"team": "all"}, headers=account_admin())
    assert every.status_code == 200, every.text
    page = every.json()["data"]
    assert {(j["id"], j["teamId"]) for j in page["data"]} == {(job(ours), "team_ops"), (job(theirs), "team_fraud")}, (
        page
    )
    assert page["pagination"]["total"] == 2, page
