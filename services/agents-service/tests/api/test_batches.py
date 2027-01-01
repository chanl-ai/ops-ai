"""Starting one run per row of a CSV, by failure mode: a dry run that starts runs, or maps a column to no input
without saying so; a file over 500 rows, or with a header naming none of the inputs, that starts runs with empty
inputs; a row started twice when two worker ticks race; Retry failed rows starting a row that succeeded; a batch that
keeps starting rows after the team's model budget ran out; results that cannot be taken away. Real routes on the app
with its own database; Files is faked at its routes and the worker's batch tick is called directly."""

from __future__ import annotations

import io
import json
from csv import DictReader
from typing import Any

import sqlalchemy as sa
from httpx import AsyncClient
from langgraph.checkpoint.memory import InMemorySaver

from ops_agents.api.batches import start_pending
from ops_agents.api.engine_runs import start_run
from ops_agents.store.batches import Batches, run_key
from ops_agents.store.engine import EngineTransactions
from ops_agents.store.tenancy import tenant_scope
from ops_engine.store import BATCH_PRIORITY, DefinitionStore, RunStore
from ops_engine.store.tables import engine_runs, engine_work
from ops_engine.worker import Worker
from ops_store import isolation
from tests.api.test_engine_transactions import checkouts
from tests.api.test_forms import flow, runs_of
from tests.api.test_team_default_agent import Stack, stack  # noqa: F401  # pyright: ignore[reportUnusedImport]
from tests.engine.test_chat_turns import Runs, queue_turn, turn_worker
from tests.engine.test_lifecycle_rights import ADMIN, BUILDER, TENANT, person
from tests.engine.test_run_starts import Files, files_client
from tests.engine.test_worker import CountingTools, worker

WID = "claim_follow_up"
INPUTS = {
    "type": "object",
    "required": ["claim_ref"],
    "properties": {
        "claim_ref": {"type": "string", "title": "Claim reference"},
        "policy": {"type": "string", "title": "Policy number"},
        "email": {"type": "string", "title": "Contact email"},
    },
}


def csv(rows: int, header: str = "claim_ref,Policy number,email,adjuster") -> bytes:
    lines = [header] + [f"HM-{23000 + i},P-{77000 + i},c{i}@example.com,K. Ito" for i in range(rows)]
    return ("\n".join(lines) + "\n").encode()


async def ready(c: AsyncClient, files: Files, body: bytes, name: str = "claims-oct.csv") -> str:
    """The workflow live, and the file in Files, scanned clean, in team_ops."""
    made = await c.post("/v1/workflows/definitions", json={"definition": flow(WID, INPUTS)}, headers=BUILDER)
    if made.status_code == 201:
        published = await c.post(f"/v1/workflows/definitions/{WID}/publish-requests", json={}, headers=BUILDER)
        assert published.status_code == 201, published.text
    fid = f"file_{len(files.stored) + 1}"
    files.stored[fid] = {
        "id": fid, "name": name, "mime": "text/csv", "size": len(body), "digest": "d", "purpose": "case_attachment",
        "team": "team_ops", "uploadedBy": "james@harborpine.example", "scan": {"status": "clean"}, "bytes": body,
    }  # fmt: skip
    return fid


def wired(c: AsyncClient) -> tuple[Any, Files]:
    rt: Any = c._transport.app.state.runtime  # type: ignore[attr-defined]  # pyright: ignore[reportAttributeAccessIssue, reportPrivateUsage, reportUnknownMemberType]
    files = Files()
    rt.start_files = files_client(files)
    return rt, files  # pyright: ignore[reportUnknownVariableType]


async def batch(c: AsyncClient, fid: str, *, dry: bool = False) -> Any:
    return await c.post(
        f"/v1/workflows/{WID}/batches", json={"fileId": fid, "mode": "live", "dryRun": dry}, headers=BUILDER
    )


async def tick(rt: Any) -> int:
    return await start_pending(rt.db, limit=50)


async def test_a_dry_run_maps_the_header_shows_the_first_rows_and_starts_nothing(stack: Stack) -> None:  # noqa: F811
    c, _ = stack
    _, files = wired(c)
    fid = await ready(c, files, csv(7))
    r = await batch(c, fid, dry=True)
    assert r.status_code == 200, r.text
    dry = r.json()["data"]
    assert dry["rows"] == 7 and dry["ignored"] == ["adjuster"], dry
    assert dry["mapping"] == {"claim_ref": "claim_ref", "Policy number": "policy", "email": "email"}, dry["mapping"]
    assert len(dry["sample"]) == 5 and dry["sample"][0] == {
        "claim_ref": "HM-23000",
        "policy": "P-77000",
        "email": "c0@example.com",
    }, dry["sample"]
    assert await runs_of(c, WID) == []


async def test_too_many_rows_or_a_header_naming_no_input_is_refused_before_any_run(stack: Stack) -> None:  # noqa: F811
    c, _ = stack
    rt, files = wired(c)
    big = await batch(c, await ready(c, files, csv(501)))
    stray = await batch(c, await ready(c, files, csv(3, header="ref,number,mail,who"), name="export.csv"))
    assert big.status_code == 422 and big.json()["error"]["code"] == "batch_too_many_rows", big.text
    assert "501" in big.json()["error"]["message"] and "500" in big.json()["error"]["message"], big.text
    assert stray.status_code == 422 and stray.json()["error"]["code"] == "batch_no_matching_columns", stray.text
    assert "Claim reference" in stray.json()["error"]["message"], "the refusal names the inputs the header could name"
    fid = await ready(c, files, csv(3))
    unknown = await c.post(f"/v1/workflows/{WID}/batches", json={"fileId": fid, "rows": 3}, headers=BUILDER)
    assert unknown.status_code == 400, unknown.text
    broken = await batch(c, await ready(c, files, b"not a workbook", name="claims.xlsx"))
    assert broken.status_code == 422 and broken.json()["error"]["code"] == "unreadable_file", broken.text
    assert "claims.xlsx" in broken.json()["error"]["message"], broken.text
    await tick(rt)
    assert await runs_of(c, WID) == []


async def test_a_row_another_worker_started_is_adopted_and_retry_starts_only_the_failed_rows(stack: Stack) -> None:  # noqa: F811
    """Two workers reaching one row cannot be raced on this test database (one shared connection), so the lost race
    is set up by hand: another worker started row 1's run under its key and stopped before recording it."""
    c, _ = stack
    rt, files = wired(c)
    started = await batch(c, await ready(c, files, csv(7)))
    assert started.status_code == 202, started.text
    bid = started.json()["data"]["id"]
    with tenant_scope(TENANT):
        stored = await DefinitionStore(EngineTransactions(rt.db)).row(WID, 1)
        assert stored is not None
        other, _ = await start_run(
            RunStore(EngineTransactions(rt.db)), stored, team_id="team_ops", mode="live",
            input={"claim_ref": "HM-23000"}, run_key=run_key(bid, 1, 1), created_by="james@harborpine.example",
            started_via="start:batch",
        )  # fmt: skip
    await tick(rt)
    await tick(rt)
    runs = await runs_of(c, WID)
    assert len(runs) == 7, "the row another worker started is adopted, and a second tick starts nothing again"
    rows = (await c.get(f"/v1/batches/{bid}", headers=BUILDER)).json()["data"]["rows"]
    assert next(r for r in rows if r["row"] == 1)["runId"] == other.id, rows
    one = (await c.get(f"/v1/runs/{runs[0].get('runId') or runs[0]['id']}", headers=BUILDER)).json()["data"]
    assert one["startedBy"]["via"] == {"kind": "start", "id": "batch", "name": "batch"}, one["startedBy"]
    failed_ids = [r.get("runId") or r["id"] for r in runs[:2]]
    async with rt.db.begin() as conn:
        await conn.execute(
            engine_runs.update()
            .where(engine_runs.c.id.in_(failed_ids))
            .values(status="failed", error="Policy not found")
        )
    page = (await c.get(f"/v1/batches/{bid}", headers=BUILDER)).json()["data"]
    assert (page["total"], page["failed"]) == (7, 2) and [r["status"] for r in page["rows"][:2]] == ["failed"] * 2, page
    retried = await c.post(f"/v1/batches/{bid}/retry", headers=BUILDER)
    assert retried.status_code == 202 and retried.json()["data"]["retried"] == 2, retried.text
    await tick(rt)
    assert len(await runs_of(c, WID)) == 9, "only the two failed rows run again"


async def test_a_model_budget_refusal_stops_the_batch_and_its_page_says_so(stack: Stack) -> None:  # noqa: F811
    c, _ = stack
    rt, files = wired(c)
    bid = (await batch(c, await ready(c, files, csv(60)))).json()["data"]["id"]
    assert await tick(rt) == 50
    [first] = (await runs_of(c, WID))[-1:]
    async with rt.db.begin() as conn:
        await conn.execute(
            engine_runs.update()
            .where(engine_runs.c.id == (first.get("runId") or first["id"]))
            .values(status="failed", error="budget_exhausted: the team's model budget for October is spent")
        )
    assert await tick(rt) == 0, "no row starts after the budget ran out"
    page = (await c.get(f"/v1/batches/{bid}", headers=BUILDER)).json()["data"]
    assert page["stopped"] and "budget" in page["stopped"]["reason"], page


async def test_the_results_download_lists_every_row_with_its_status(stack: Stack) -> None:  # noqa: F811
    c, _ = stack
    rt, files = wired(c)
    bid = (await batch(c, await ready(c, files, csv(3)))).json()["data"]["id"]
    await tick(rt)
    r = await c.get(f"/v1/batches/{bid}/results.csv", headers=BUILDER)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv"), r.text
    lines = r.text.strip().splitlines()
    assert lines[0].split(",")[:4] == ["row", "input", "status", "outcome"] and len(lines) == 4, lines
    # The Input column the page shows comes with every line, as the row's mapped input.
    shown = {x["row"]: x["input"] for x in (await c.get(f"/v1/batches/{bid}", headers=BUILDER)).json()["data"]["rows"]}
    for line in DictReader(io.StringIO(r.text)):
        assert json.loads(line["input"]) == shown[int(line["row"])] and shown[int(line["row"])], line
    async with rt.db.connect() as conn:
        n = await conn.scalar(
            sa.select(sa.func.count()).select_from(engine_runs).where(engine_runs.c.workflow_id == WID)
        )
    assert n == 3
    # The page and the download each read the batch and its rows on one connection.
    seen = await checkouts(c, [("get", f"/v1/batches/{bid}"), ("get", f"/v1/batches/{bid}/results.csv")], BUILDER)
    assert [(code, k) for _, code, k in seen] == [(200, 1), (200, 1)], seen


async def test_the_page_and_the_download_mask_personal_data_as_a_run_read_does(stack: Stack) -> None:  # noqa: F811
    """A row's input and output are a run's data: the run page masks them while the team masks personal data (the
    default), so the batch page and results.csv showed the emails the run page hides."""
    c, _ = stack
    rt, files = wired(c)
    bid = (await batch(c, await ready(c, files, csv(2)))).json()["data"]["id"]
    await tick(rt)
    page = (await c.get(f"/v1/batches/{bid}", headers=BUILDER)).text
    download = (await c.get(f"/v1/batches/{bid}/results.csv", headers=BUILDER)).text
    for shown in (page, download):
        assert "@example.com" not in shown and "[email]" in shown and "HM-23000" in shown, shown


async def test_a_workflows_batches_count_a_check_file_that_never_ran_and_a_waiting_run_apart(stack: Stack) -> None:  # noqa: F811
    """A check's removed or too-large file has no run: the page and the list must not call it pending, and a run
    paused on a person must not read as running."""
    from ops_agents.store.check_batches import CheckBatch, CheckRow, write_check  # noqa: PLC0415

    c, _ = stack
    rt, files = wired(c)
    upload = (await batch(c, await ready(c, files, csv(2)))).json()["data"]["id"]
    assert await tick(rt) == 2
    [paused, _] = await runs_of(c, WID)
    async with rt.db.begin() as conn:
        await conn.execute(
            engine_runs.update()
            .where(engine_runs.c.id == (paused.get("runId") or paused["id"]))
            .values(status="waiting")
        )
    with tenant_scope(TENANT):
        check = await write_check(
            rt.db, binding_id=f"files:{WID}", watch_id="wat_inv", expected=None, to="3",
            batch=CheckBatch(team_id="team_ops", workflow_id=WID, version=1, mode="live", watch_id="wat_inv",
                             label="Invoices, 2 Dec 09:00", checked_at="2026-12-02T09:00:00Z", created_by="trigger"),
            rows=[
                CheckRow("f1:1", {"claim_ref": "a.pdf"}, "pending"),
                CheckRow("f2:1", {"claim_ref": "b.pdf"}, "removed"),
                CheckRow("f3:1", {"claim_ref": "c.zip"}, "failed", "too_large", "Larger than 25 MB"),
            ],
        )  # fmt: skip
    assert check is not None
    listed = await c.get(f"/v1/workflows/{WID}/batches", headers=BUILDER)
    assert listed.status_code == 200, listed.text
    lines = {b["id"]: b for b in listed.json()["data"]["data"]}
    assert set(lines) == {upload, check.id}
    counts = ("finished", "waiting", "failed", "removed", "running", "pending")
    assert {k: lines[check.id][k] for k in counts} == dict.fromkeys(counts, 0) | {
        "failed": 1,
        "removed": 1,
        "pending": 1,
    }
    assert lines[check.id]["origin"] == "check" and lines[check.id]["label"] == "Invoices, 2 Dec 09:00"
    assert (lines[upload]["waiting"], lines[upload]["running"]) == (1, 1), lines[upload]
    page = (await c.get(f"/v1/batches/{check.id}", headers=BUILDER)).json()["data"]
    assert (page["pending"], page["removed"], page["failed"], page["retryable"], page["notRetryable"]) == (
        1,
        1,
        1,
        0,
        1,
    )
    too_large = next(r for r in page["rows"] if r["status"] == "failed")
    assert (too_large["failureCode"], too_large["reason"]) == ("too_large", "Larger than 25 MB"), page["rows"]
    first = (await c.get(f"/v1/batches/{upload}", headers=BUILDER)).json()["data"]
    assert (first["waiting"], first["running"]) == (1, 1), first
    oldest = await c.get(
        f"/v1/workflows/{WID}/batches", params={"sortBy": "createdAt", "sortOrder": "asc"}, headers=BUILDER
    )
    assert [x["id"] for x in oldest.json()["data"]["data"]] == [upload, check.id], oldest.text
    newest = await c.get(f"/v1/workflows/{WID}/batches", headers=BUILDER)
    assert [x["id"] for x in newest.json()["data"]["data"]] == [check.id, upload], newest.text
    unknown = await c.get("/v1/workflows/no_such_flow/batches", headers=BUILDER)
    assert unknown.status_code == 404, unknown.text


async def test_retry_asks_workflows_edit_and_says_how_many_files_it_cannot_run_again(stack: Stack) -> None:  # noqa: F811
    """A reviewer holds workflows.decide but not workflows.run, so a retry, which starts runs and their writes, is
    refused to them as editing the workflow is; a check's file that never ran (removed, too large) has no run to start
    again, so a retry leaves it and counts it."""
    reviewer = person("rhea", "team_ops", "approver")
    from ops_agents.store.check_batches import CheckBatch, CheckRow, write_check  # noqa: PLC0415

    c, _ = stack
    rt, files = wired(c)
    await ready(c, files, csv(1))
    with tenant_scope(TENANT):
        check = await write_check(
            rt.db, binding_id=f"files:{WID}", watch_id="wat_inv", expected=None, to="2",
            batch=CheckBatch(team_id="team_ops", workflow_id=WID, version=1, mode="live", watch_id="wat_inv",
                             label="Invoices", checked_at="2026-12-02T09:00:00Z", created_by="trigger"),
            rows=[CheckRow("f2:1", {"claim_ref": "b.pdf"}, "removed"),
                  CheckRow("f3:1", {"claim_ref": "c.zip"}, "failed", "too_large", "Larger than 25 MB")],
        )  # fmt: skip
    assert check is not None
    as_reviewer = (await c.get(f"/v1/batches/{check.id}", headers=reviewer)).json()["data"]
    as_admin = (await c.get(f"/v1/batches/{check.id}", headers=ADMIN)).json()["data"]
    assert (as_reviewer["mayRetry"], as_admin["mayRetry"]) == (False, True)
    refused = await c.post(f"/v1/batches/{check.id}/retry", headers=reviewer)
    assert refused.status_code == 403, refused.text
    retried = await c.post(f"/v1/batches/{check.id}/retry", headers=ADMIN)
    assert retried.status_code == 202, retried.text
    assert retried.json()["data"] == {"retried": 0, "notRetryable": 2}
    assert await tick(rt) == 0, "a file that never ran is not started by a retry"


async def test_a_check_csv_has_field_columns_failures_and_text_cells(stack: Stack) -> None:  # noqa: F811
    """A check's CSV names each file and puts each output field in its own column. A value a spreadsheet would run
    as a formula is written as text, and a list stays one cell."""
    from ops_agents.store.check_batches import CheckBatch, CheckRow, write_check  # noqa: PLC0415

    c, _ = stack
    rt, files = wired(c)
    await ready(c, files, csv(1))
    read: dict[str, Any] = {
        "claim_ref": "HM-1",
        "name": "a.pdf",
        "path": "/Invoices/a.pdf",
        "version": 2,
        "previousVersion": 1,
    }
    with tenant_scope(TENANT):
        check = await write_check(
            rt.db, binding_id=f"files:{WID}", watch_id="wat_inv", expected=None, to="3",
            batch=CheckBatch(team_id="team_ops", workflow_id=WID, version=1, mode="live", watch_id="wat_inv",
                             label="Invoices", checked_at="2026-12-02T09:00:00Z", created_by="trigger"),
            rows=[CheckRow("f1:2", read, "pending"),
                  CheckRow("f3:1", {"name": "c.zip", "path": "/Invoices/c.zip", "version": 1}, "failed", "too_large",
                           "Larger than 25 MB")],
        )  # fmt: skip
    assert check is not None
    assert await tick(rt) == 1
    output = {"total": "=1+1", "lines": [1, 2], "note": 'net, "30"\nday'}
    async with rt.db.begin() as conn:
        await conn.execute(engine_runs.update().where(engine_runs.c.workflow_id == WID).values(output=output))
    r = await c.get(f"/v1/batches/{check.id}/results.csv", headers=BUILDER)
    assert r.status_code == 200, r.text
    rows = list(DictReader(io.StringIO(r.text)))
    assert list(rows[0]) == ["file", "path", "version", "previousVersion", "status", "reason", "total", "lines", "note"]
    by_file = {x["file"]: x for x in rows}
    a, failed = by_file["a.pdf"], by_file["c.zip"]
    assert (a["path"], a["version"], a["previousVersion"]) == ("/Invoices/a.pdf", "2", "1")
    assert (a["total"], json.loads(a["lines"]), a["note"]) == ("'=1+1", [1, 2], 'net, "30"\nday'), a
    assert (failed["status"], failed["reason"], failed["total"]) == ("failed", "Larger than 25 MB", ""), failed


async def test_a_grouped_batch_is_named_by_its_group_and_a_waiting_group_is_listed_with_its_count(
    stack: Stack,  # noqa: F811
) -> None:
    """A batch made from a group must say which group and part it is, in the list, on its page and in its CSV, and a
    group that is not ready yet is listed with how many files it holds."""
    from ops_agents.store.batches import Batches  # noqa: PLC0415
    from ops_agents.store.waiting_files import WaitingFiles  # noqa: PLC0415

    c, _ = stack
    rt, files = wired(c)
    await ready(c, files, csv(1))
    with tenant_scope(TENANT):
        made = await Batches(rt.db).open_group(
            team_id="team_ops", workflow_id=WID, version=1, mode="live", watch_id="wat_inv",
            checked_at="2026-12-02T09:00:00Z", group_key="g1", group_name="Batch001",
            group_parts={"batch": "Batch001"}, created_by="trigger",
        )  # fmt: skip
        await Batches(rt.db).add_rows(made.id, [{"itemKey": "f1:1", "input": {"name": "a.pdf", "path": "Batch001"}}])
        await WaitingFiles(rt.db).hold(
            team_id="team_ops", workflow_id=WID, group_key="g2", group_name="Batch002",
            files=[{"itemKey": "f2:1", "input": {}}, {"itemKey": "f3:1", "input": {}}],
        )  # fmt: skip
    line = (await c.get(f"/v1/workflows/{WID}/batches", headers=BUILDER)).json()["data"]["data"][0]
    page = (await c.get(f"/v1/batches/{made.id}", headers=BUILDER)).json()["data"]
    table = (await c.get(f"/v1/batches/{made.id}/results.csv", headers=BUILDER)).text
    waiting = await c.get(f"/v1/workflows/{WID}/batches/waiting", headers=BUILDER)
    unknown = await c.get("/v1/workflows/no_such_flow/batches/waiting", headers=BUILDER)
    assert (line["groupName"], line["part"], line["total"]) == ("Batch001", 1, 1), line
    assert (page["groupName"], page["groupParts"], page["part"]) == ("Batch001", {"batch": "Batch001"}, 1), page
    assert next(DictReader(io.StringIO(table)))["group"] == "Batch001", table
    assert waiting.status_code == 200 and [(g["name"], g["held"]) for g in waiting.json()["data"]["data"]] == [
        ("Batch002", 2)
    ], waiting.text
    assert unknown.status_code == 404, unknown.text


async def queued_batch(c: AsyncClient) -> Any:
    """A 40-row batch of team_ops with every row started: 40 start rows wait in the work queue, none run."""
    rt, files = wired(c)
    assert (await batch(c, await ready(c, files, csv(40)))).status_code == 202
    assert await tick(rt) == 40
    return rt


async def first_taken(w: Worker) -> list[str]:
    """The runs of the rows a worker takes first: its places, each claimed before any of them ends."""
    taken = [await w.queue.claim() for _ in range(w.host.concurrency)]
    return [x.run_id for x in taken if x is not None]


async def test_another_teams_single_run_is_not_queued_behind_a_whole_batch(stack: Stack) -> None:  # noqa: F811
    """Every row is queued alike and a worker takes the oldest first, so a run another team starts after a batch waits
    for every row of it: it should be among the first rows a worker takes."""
    c, _ = stack
    rt = await queued_batch(c)
    with tenant_scope(TENANT):
        stored = await DefinitionStore(EngineTransactions(rt.db)).row(WID, 1)
        assert stored is not None
        single, _ = await start_run(
            RunStore(EngineTransactions(rt.db)), stored, team_id="team_cards", mode="live",
            input={"claim_ref": "HM-9"}, run_key=None, created_by="priya@harborpine.example",
        )  # fmt: skip
    first = await first_taken(worker(rt.db, CountingTools(), InMemorySaver()))
    assert single.id in first, f"the single run waits behind the batch: {len(first)} places went to {first}"


async def test_a_chat_reply_queued_behind_a_batch_is_taken_before_the_batchs_rows(stack: Stack) -> None:  # noqa: F811
    """A reply whose process died is a queued row like any other, so it waited for every row of a batch queued first."""
    c, _ = stack
    rt = await queued_batch(c)
    thread = await queue_turn(rt.db, TENANT, "team_cards")
    first = await first_taken(turn_worker(rt.db, Runs()))
    assert thread in first, f"the reply waits behind the batch: {len(first)} places went to {first}"


async def test_a_second_teams_batch_starts_beside_a_longer_one_made_first(stack: Stack) -> None:  # noqa: F811
    c, _ = stack
    rt, _ = wired(c)
    store = Batches(rt.db)
    for team, size in (("team_ops", 30), ("team_cards", 3)):
        with isolation.scope(TENANT, team):
            await store.create(
                team_id=team, workflow_id=WID, version=1, mode="live", file_id="file_1", file_name="claims.csv",
                created_by="james@harborpine.example", rows=[{"claim_ref": f"HM-{i}"} for i in range(size)],
            )  # fmt: skip
    first = await store.pending(6)
    assert sorted((r.team_id, r.row) for r in first) == [(t, n) for t in ("team_cards", "team_ops") for n in (1, 2, 3)]


async def test_the_start_rows_of_a_started_batch_queue_at_the_batch_priority(stack: Stack) -> None:  # noqa: F811
    c, _ = stack
    rt = await queued_batch(c)
    async with rt.db.connect() as conn:
        found = (
            await conn.execute(
                sa.select(engine_work.c.priority)
                .select_from(engine_work.join(engine_runs, engine_runs.c.id == engine_work.c.run_id))
                .where(engine_runs.c.workflow_id == WID, engine_work.c.kind == "start")
                .distinct()
            )
        ).scalars().all()  # fmt: skip
    assert list(found) == [BATCH_PRIORITY], found
