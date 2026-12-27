"""uc-1310 see a failed job and try it again from one page, api layer:
docs/usecases/knowledge/see-a-failed-job-and-try-it-again.md.

Own services, no real model: platform-service (sign-in and the joined /v1/jobs routes), agents-service with one
workflow worker, tools-service as the gateway and kb-service. Two teams, James in Operations and an invited builder in
Card Services, with the workspace admin over both. Operations has a website source (a help site this machine serves)
and a workflow, Refund, with one web request to a small https server this script starts, which answers as told: at
once, only when released, or with a 500. Every job is read through platform-service as the person.

A sync is listed only once it ends. The reading of a 40-page packet.pdf runs only while GET /v1/jobs names
documents-service in `sources`. Step 10, `opsai jobs list --state failed`, belongs to the cli layer."""

# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false

from __future__ import annotations

import json
import os
import signal
import subprocess
import time
from collections.abc import Generator
from contextlib import contextmanager
from typing import Any
from urllib.parse import urlsplit

import httpx
from jobs_stack import (
    B_TEAM,
    NOTICE,
    REFUND,
    REPLY_SECRET,
    Refunds,
    jobs_stack,
    need,
    publish_workflow,
    start,
)
from usecase_harness import KB_PORT, check, data, dev_user, finish, until


def packet(pages: int) -> bytes:
    """A PDF of `pages` pages, each with a line of text."""
    kids = " ".join(f"{4 + i * 2} 0 R" for i in range(pages))
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Count {pages} /Kids [{kids}] >>",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    for i in range(pages):
        text = f"BT /F1 12 Tf 72 720 Td (Packet page {i + 1}) Tj ET"
        objects.append(
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 3 0 R >> >> "
            f"/Contents {5 + i * 2} 0 R >>"
        )
        objects.append(f"<< /Length {len(text)} >>\nstream\n{text}\nendstream")
    body, offsets = "%PDF-1.4\n", []
    for i, o in enumerate(objects):
        offsets.append(len(body))
        body += f"{i + 1} 0 obj\n{o}\nendobj\n"
    table = "".join(f"{at:010d} 00000 n \n" for at in offsets)
    body += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n{table}"
    xref = body.index("xref\n0 ")
    body += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n"
    return body.encode("latin1")


class Platform:
    """platform-service's joined jobs routes, as whoever's headers are given."""

    def __init__(self, client: httpx.Client) -> None:
        self.client = client

    def listed(self, headers: dict[str, str], **params: Any) -> dict[str, Any]:
        return need(self.client.get("/v1/jobs", params={"pageSize": 100} | params, headers=headers), "the jobs list")

    def jobs(self, headers: dict[str, str], **params: Any) -> dict[str, dict[str, Any]]:
        return {j["id"]: j for j in self.listed(headers, **params)["data"]}

    def get(self, job_id: str, headers: dict[str, str]) -> httpx.Response:
        return self.client.get(f"/v1/jobs/{job_id}", headers=headers)

    def job(self, job_id: str, headers: dict[str, str]) -> dict[str, Any]:
        return data(self.get(job_id, headers)) or {}

    def becomes(self, job_id: str, headers: dict[str, str], state: str, timeout: float = 120) -> dict[str, Any]:
        """The job once it is in `state`, else as it last read."""
        until(lambda: self.job(job_id, headers).get("state") == state, timeout)
        return self.job(job_id, headers)

    def retry(self, job_id: str, headers: dict[str, str]) -> httpx.Response:
        return self.client.post(f"/v1/jobs/{job_id}/retry", headers=headers)

    def cancel(self, job_id: str, headers: dict[str, str]) -> httpx.Response:
        return self.client.post(f"/v1/jobs/{job_id}/cancel", headers=headers)

    def failed_count(self, headers: dict[str, str]) -> int:
        return int(need(self.client.get("/v1/jobs/counts", headers=headers), "the counts")["failed"])


def named(job: dict[str, Any], subject: str) -> bool:
    return (
        (job.get("subject") or {}).get("name") == subject
        and job.get("teamId") == "team_ops"
        and job.get("teamName") == "Operations"
        and (job.get("startedBy") or {}).get("name") == "James Richardson"
    )


def timed(job: dict[str, Any]) -> bool:
    """The finish time and both ends of the time taken are filled, in order."""
    began, ended = job.get("startedAt"), job.get("finishedAt")
    return bool(began and ended and ended >= began)


def listeners(port: int) -> list[int]:
    out = subprocess.run(["ss", "-ltnpH", f"sport = :{port}"], capture_output=True, text=True, check=True).stdout
    return sorted({int(part.split(",", 1)[0]) for part in out.split("pid=")[1:]})


@contextmanager
def silent(port: int) -> Generator[None]:
    """The service on `port` accepts connections and answers nothing until the block ends."""
    pids = listeners(port)
    if not pids:
        raise SystemExit(f"FAIL setup: nothing listens on port {port}")
    for pid in pids:
        os.kill(pid, signal.SIGSTOP)
    try:
        yield
    finally:
        for pid in pids:
            os.kill(pid, signal.SIGCONT)


def steps(
    jobs: Platform,
    api: httpx.Client,
    k: Any,
    refunds: Refunds,
    *,
    people: dict[str, dict[str, str]],
    source_id: str,
) -> None:
    james, other, admin = people["james"], people["other"], people["admin"]
    sources = jobs.listed(james)["sources"]
    readings = "documents" in sources
    if not readings:
        print("note: GET /v1/jobs does not list documents-service yet, so the reading of packet.pdf is not run.")

    # 1. A sync and a slow run, and a reading where documents-service owns jobs.
    refunds.hold()
    reading = ""
    if readings:
        files = dev_user("James Richardson", team="team_ops")
        body = packet(40)
        with httpx.Client(base_url=k.files_url, headers=files, timeout=60) as f:
            meta = {"name": "packet.pdf", "size": len(body), "mime": "application/pdf", "purpose": "case_attachment"}
            ticket = need(f.post("/v1/files/uploads", json=meta), "upload ticket")
            f.put(ticket["uploadUrl"], headers={"Content-Type": "application/pdf"}, content=body).raise_for_status()
            need(f.post(f"/v1/files/uploads/{ticket['fileId']}/complete"), "upload")
        with httpx.Client(base_url=k.documents_url, headers=james, timeout=60) as d:
            need(d.post("/v1/documents/readings", json={"fileId": ticket["fileId"], "ocr": "auto"}), "the reading")
        reading = next((i for i, j in jobs.jobs(james).items() if j["kind"] == "document_reading"), "")
    run = start(api, REFUND["id"], james)
    listed = jobs.jobs(james)
    check(
        "1a the slow run is listed waiting or running, with its name, team A and the member",
        run in listed and listed[run]["state"] in ("waiting", "running") and named(listed[run], "Refund"),
        listed.get(run, listed),
    )
    if readings:
        check(
            "1b the reading is listed with its name, team A and the member",
            reading in listed and named(listed[reading], "packet.pdf"),
            listed,
        )
    refunds.release.set()
    print("note: a sync is listed only once it has ended, so it is not seen waiting or running.")
    need(k.post(f"/v1/sources/{source_id}/sync", headers=james), "sync")
    # kb-service's own dev seed synced its sources too, so the source is named by its id.
    synced = [j for j in jobs.jobs(james, kind="knowledge_sync").values() if j["subject"]["id"] == source_id]
    sync = synced[0]["id"] if synced else "kb:none"
    check(
        "1c the sync is listed, with the source's name, team A and the member",
        len(synced) == 1 and named(synced[0], "Fees website"),
        synced,
    )

    # 2. They end.
    done = jobs.becomes(run, james, "done")
    check(
        "2a the run is done with its finish time and time taken",
        done.get("state") == "done" and timed(done) and done.get("error") is None,
        done,
    )
    ended = jobs.job(sync, james)
    check(
        "2b the sync is done with its finish time and time taken", ended.get("state") == "done" and timed(ended), ended
    )
    if readings:
        read = jobs.becomes(reading, james, "done", 120)
        progress = read.get("progress") or {}
        check(
            "2c the reading is done, 40 of 40 pages",
            read.get("state") == "done"
            and timed(read)
            and (progress.get("done"), progress.get("total"), progress.get("unit")) == (40, 40, "pages"),
            read,
        )

    # 3. The web request answers 500.
    before = jobs.failed_count(james)
    refunds.mode = "fail"
    failed = start(api, REFUND["id"], james)
    broke = jobs.becomes(failed, james, "failed")
    message = (broke.get("error") or {}).get("message") or ""
    check(
        "3a a run whose web request answers 500 is failed, with a sentence",
        broke.get("state") == "failed" and len(message.split()) >= 4 and message.endswith(".") and broke["canRetry"],
        broke,
    )
    shown = jobs.get(failed, james).text + json.dumps(jobs.listed(james))
    check(
        "3b neither the list nor the job holds text of the 500 reply",
        refunds.hits > 0 and failed in shown and REPLY_SECRET not in shown,
        {"leaked": REPLY_SECRET in shown, "hits": refunds.hits},
    )
    up = jobs.failed_count(james)

    # 4. The system answers again; try again.
    refunds.mode = "ok"
    runs_before = need(api.get(f"/v1/runs?workflowId={REFUND['id']}", headers=james), "runs")["pagination"]["total"]
    ids_before = set(jobs.jobs(james))
    hits_before = refunds.hits
    again = jobs.retry(failed, james)
    after = jobs.becomes(failed, james, "done")
    runs_after = need(api.get(f"/v1/runs?workflowId={REFUND['id']}", headers=james), "runs")["pagination"]["total"]
    detail = need(api.get(f"/v1/runs/{failed.removeprefix('agents:')}", headers=james), "the run")
    check(
        "4a try again sends the web request again and the same run is done",
        again.status_code == 200 and after.get("state") == "done" and refunds.hits == hits_before + 1,
        {
            "retry": again.status_code,
            "reply": again.text[:300],
            "job": after,
            "requests": refunds.hits - hits_before,
            "steps": [(s.get("nodeId"), s.get("status")) for s in detail.get("steps") or []],
        },
    )
    check(
        "4b no second run is made",
        runs_after == runs_before and set(jobs.jobs(james)) == ids_before,
        {"before": runs_before, "after": runs_after},
    )

    # 6. The count of failed jobs, read around steps 3 and 4.
    down = jobs.failed_count(james)
    check(
        "6 the failed count goes up by one with the failure and down by one once it is done",
        up == before + 1 and down == up - 1,
        {"before": before, "after the failure": up, "after try again": down},
    )

    # 5. A slow run, stopped.
    refunds.hold()
    hits_before = refunds.hits
    stopped = start(api, REFUND["id"], james)
    reached = until(lambda: refunds.hits > hits_before, 120)
    running = jobs.job(stopped, james)
    asked = jobs.cancel(stopped, james)
    refunds.release.set()
    cancelled = jobs.becomes(stopped, james, "cancelled")
    time.sleep(5)  # the held request is answered by now; the run must stay cancelled
    settled = jobs.job(stopped, james)
    check(
        "5 a running job is stopped: cancelled, and neither try again nor stop is offered",
        bool(reached)
        and running.get("state") == "running"
        and running.get("canCancel") is True
        and asked.status_code == 200
        and cancelled.get("state") == "cancelled"
        and settled.get("state") == "cancelled"
        and settled.get("canRetry") is False
        and settled.get("canCancel") is False,
        {"running": running, "cancel": (asked.status_code, asked.text[:300]), "settled": settled},
    )

    # 7. The other team. A job left failed, so a try again that got through would be seen to change it.
    refunds.mode = "fail"
    left = start(api, REFUND["id"], james)
    jobs.becomes(left, james, "failed")
    publish_workflow(api, NOTICE, other)
    theirs = start(api, NOTICE["id"], other)
    jobs.becomes(theirs, other, "done")
    refunds.mode = "ok"
    mine = [run, sync, failed, stopped, left] + ([reading] if reading else [])
    seen = jobs.jobs(other)
    check(
        "7a the member of B lists their own job and none of team A's",
        theirs in seen and not set(seen) & set(mine) and {j["teamId"] for j in seen.values()} == {B_TEAM},
        sorted(seen),
    )
    opened = {i: jobs.get(i, other).status_code for i in mine}
    check("7b opening any of team A's jobs answers 404", set(opened.values()) == {404}, opened)
    hits_before = refunds.hits
    tried = {i: jobs.retry(i, other).status_code for i in (left, sync)}
    tried_stop = jobs.cancel(left, other).status_code
    time.sleep(2)
    check(
        "7c try again and stop on them answer 404 and change nothing",
        set(tried.values()) == {404}
        and tried_stop == 404
        and jobs.job(left, james).get("state") == "failed"
        and refunds.hits == hits_before,
        {"retry": tried, "cancel": tried_stop, "job": jobs.job(left, james)},
    )

    # 8. The admin, every team.
    every = jobs.listed(admin, team="all")
    ordered = every["data"]
    ids = [j["id"] for j in ordered]
    check(
        "8a the admin with team All sees the jobs of A and B in one list, newest first",
        {*mine, theirs} <= set(ids)
        and ordered == sorted(ordered, key=lambda j: (j["queuedAt"], j["id"]), reverse=True)
        and {j["kind"] for j in ordered} >= {"workflow_run", "knowledge_sync"},
        [(j["queuedAt"], j["id"], j["teamId"]) for j in ordered],
    )
    size = 2
    pages = [
        [j["id"] for j in jobs.listed(admin, team="all", pageSize=size, page=n)["data"]]
        for n in range(1, (len(ids) + size - 1) // size + 1)
    ]
    walked = [i for page in pages for i in page]
    check(
        "8b page 2 repeats nothing from page 1, and the pages walked are the whole list",
        len(pages) > 2 and not set(pages[0]) & set(pages[1]) and walked == ids,
        {"pages": pages, "whole": ids},
    )
    refused = jobs.client.get("/v1/jobs", params={"team": "all"}, headers=james)
    check("8c team All is refused to a person without that right (403)", refused.status_code == 403, refused.text[:300])

    # 9. An owner goes silent.
    victim, port = ("documents", urlsplit(k.documents_url).port) if readings else ("kb", KB_PORT)
    lost = reading if readings else sync
    with silent(int(port)):
        began = time.monotonic()
        partial = jobs.listed(james)
        took = time.monotonic() - began
    shown_ids = {j["id"] for j in partial["data"]}
    check(
        f"9a with {victim}-service silent the other jobs are listed and unreachable names it",
        partial["unreachable"] == [victim] and {run, failed, stopped, left} <= shown_ids and lost not in shown_ids,
        {"unreachable": partial["unreachable"], "listed": sorted(shown_ids)},
    )
    check("9b the silent service holds the list up for no more than its time limit", took < 6, f"{took:.1f} s")
    whole = jobs.listed(james)
    check(
        "9c once it answers again its jobs are back",
        whole["unreachable"] == [] and lost in {j["id"] for j in whole["data"]},
        whole["unreachable"],
    )
    print("note: step 10, `opsai jobs list --state failed`, is run by the cli layer.")


def main() -> None:
    with jobs_stack() as s:
        steps(Platform(s.public), s.api, s.k, s.refunds, people=s.people, source_id=s.source_id)


main()
finish()
